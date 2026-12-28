"""`/validate` hands the runtime the caller its validation sweep is done for.

A validation is not a run, but its dry runs and its `pipe_dry_run` event are still telemetry, and
the runtime attributes them to the `CallerIdentity` it is handed. Every failure on this path is
SILENT by construction: a keyword left out of `ApiRunner(...)` or `validate_bundle(...)` still
answers 200, and the only symptom is that the sweep lands in PostHog under the deployment's
constant id instead of the caller. So these tests read the caller off the call the runtime
actually received — a recording validator for the dispatched `/validate`, the real in-process
entry point (wrapped, not replaced) for the direct path.

The user comes from `request.state.user`, which the auth layer sets; a tiny middleware stands in
for it here. The groups come from the body and are refused at the wire exactly as on a run.
"""

import base64
from collections.abc import Awaitable, Callable, Generator, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI, Request, Response
from fastapi.testclient import TestClient
from mthds.protocol.problem.registry import CoreCode
from pipelex.base_exceptions import ValidationErrorCategory, ValidationErrorItem
from pipelex.errors.bundle_validation_failure import BundleValidationFailure
from pipelex.errors.problem import ProblemView, make_problem
from pipelex.pipeline.validate_in_process import validate_bundles_in_process
from pipelex.plugins.bundle_validator_registry import BundleValidatorRegistry
from pipelex.system.caller_identity import CallerIdentity
from pipelex.system.storage_scope import SINGLE_TENANT_USER_ID
from pipelex.system.work_policy import WorkMeasure, WorkPlace, WorkRefusal, WorkRequest, work_policy_slot
from pytest_mock import MockerFixture

from pipelex_api.api_config import ApiConfig
from pipelex_api.exception_handlers import register_exception_handlers
from pipelex_api.routes import router as api_router
from pipelex_api.security import RequestUser
from tests.unit._constants import STUB_METHOD_ADDRESS, STUB_METHOD_MANIFEST, VALID_MTHDS
from tests.unit._problems import assert_problem, problem_items_fields

_PIPELINE_NS = "pipelex_api.routes.pipelex.pipeline"
_DIRECT_VALIDATOR_NS = "pipelex.pipeline.direct_bundle_validator"
_MODE = "temporal"
_USER_ID = "user_42"
_GROUPS = {"organization": "org_acme", "workspace": "ws-42"}
_METHOD_REF = f"{STUB_METHOD_ADDRESS}@v0.1.0"

# Names the base of structure classes without declaring one, so the check of a method's Python parses it and accepts it.
_NOTES_MODULE = '"""Notes about StructuredContent."""\n'
_NOTES_BASE64 = base64.b64encode(_NOTES_MODULE.encode()).decode("ascii")

_DEPENDENCY_WITH_PYTHON: dict[str, Any] = {
    "files": {"main.mthds": VALID_MTHDS},
    "dependencies": {
        STUB_METHOD_ADDRESS: {
            "METHODS.toml": STUB_METHOD_MANIFEST,
            "lib.mthds": VALID_MTHDS.replace('"smoke"', '"library"'),
            "notes.py": _NOTES_MODULE,
        }
    },
}

# A manifest whose `main_pipe` no bundle declares, so close names are looked for when the entry pipe is selected.
_FILES_WITH_NO_ENTRY = {
    "METHODS.toml": STUB_METHOD_MANIFEST.replace('"echo"', '"ecko"'),
    "main.mthds": VALID_MTHDS,
}

_BAD_GROUPS = [
    pytest.param({"Organization": "org_acme"}, id="type-not-snake-case"),
    pytest.param({"organization": "org acme"}, id="key-with-space"),
    pytest.param({"organization": ""}, id="empty-key"),
    pytest.param({f"group_{idx}": "org_acme" for idx in range(6)}, id="over-the-entry-cap"),
    pytest.param({"organization": 42}, id="non-string-key"),
    pytest.param(["organization"], id="not-a-mapping"),
]


class _RecordingBundleValidator:
    """Records the caller of every validation dispatched to it, then answers an invalid verdict."""

    def __init__(self) -> None:
        self.caller_identities: list[CallerIdentity | None] = []

    async def validate_bundles(
        self,
        *,
        mthds_contents: list[str] | None,  # noqa: ARG002
        mthds_sources: list[str] | None,  # noqa: ARG002
        allow_signatures: bool,  # noqa: ARG002
        library_dirs: Sequence[Path] | None,  # noqa: ARG002
        caller_identity: CallerIdentity | None,
        graph_pipe_code: str | None,  # noqa: ARG002
        submitted_files: Mapping[str, bytes] | None,  # noqa: ARG002
        method_dir: Path | None,  # noqa: ARG002
        methods_dirs: Sequence[Path] | None,  # noqa: ARG002
        read_scope: str | None,  # noqa: ARG002
        request_id: str | None,  # noqa: ARG002
        max_declared_item_count: int | None,  # noqa: ARG002
    ) -> BundleValidationFailure:
        self.caller_identities.append(caller_identity)
        return BundleValidationFailure(
            problem=make_problem(code=CoreCode.METHOD_INVALID, view=ProblemView.OPERATOR),
            validation_errors=[ValidationErrorItem(category=ValidationErrorCategory.BLUEPRINT_VALIDATION, message="bad ref")],
        )


def _build_client(*, user_id: str | None) -> TestClient:
    app = FastAPI()

    if user_id is not None:
        authenticated_user = RequestUser(user_id=user_id)

        async def authenticate(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
            request.state.user = authenticated_user
            return await call_next(request)

        app.middleware("http")(authenticate)

    app.include_router(api_router, prefix="/v1")
    register_exception_handlers(app)
    return TestClient(app)


def _register_recording_validator(mocker: MockerFixture) -> _RecordingBundleValidator:
    config = ApiConfig(orchestration_mode=_MODE, allow_request_orchestration_mode_override=False)
    mocker.patch(f"{_PIPELINE_NS}.get_api_config", return_value=config)
    validator = _RecordingBundleValidator()
    mocker.patch(f"{_PIPELINE_NS}.get_bundle_validator_registry", return_value=BundleValidatorRegistry({_MODE: validator}))
    return validator


def _caller_of(mock_call: Any) -> CallerIdentity | None:
    caller_identity: CallerIdentity | None = mock_call.kwargs["caller_identity"]
    return caller_identity


class TestValidationCallerIdentity:
    def test_validate_hands_the_dispatched_validator_the_user_and_groups(self, mocker: MockerFixture) -> None:
        validator = _register_recording_validator(mocker)
        client = _build_client(user_id=_USER_ID)

        response = client.post("/v1/validate", json={"mthds_contents": [VALID_MTHDS], "analytics_groups": _GROUPS})

        assert response.status_code == 200, response.text
        assert validator.caller_identities == [CallerIdentity(user_id=_USER_ID, extras=_GROUPS)]

    @pytest.mark.parametrize(
        "extras",
        [
            pytest.param({}, id="absent"),
            pytest.param({"analytics_groups": None}, id="null"),
            pytest.param({"analytics_groups": {}}, id="empty"),
        ],
    )
    def test_validate_without_groups_or_user_states_the_single_tenant_caller(self, mocker: MockerFixture, extras: dict[str, Any]) -> None:
        # No user on the request is a deployment with no user model, so the caller is the
        # single-tenant placeholder (which telemetry never attributes to a person), and no groups
        # means an empty mapping — nothing is invented.
        validator = _register_recording_validator(mocker)
        client = _build_client(user_id=None)

        response = client.post("/v1/validate", json={"mthds_contents": [VALID_MTHDS], **extras})

        assert response.status_code == 200, response.text
        assert validator.caller_identities == [CallerIdentity(user_id=SINGLE_TENANT_USER_ID, extras={})]

    def test_validate_by_method_ref_hands_the_validator_the_caller(self, mocker: MockerFixture, install_method_package: Callable[..., Path]) -> None:
        install_method_package(files={"documents.mthds": VALID_MTHDS})
        validator = _register_recording_validator(mocker)
        client = _build_client(user_id=_USER_ID)

        response = client.post("/v1/validate", json={"method_ref": _METHOD_REF, "analytics_groups": _GROUPS})

        assert response.status_code == 200, response.text
        assert validator.caller_identities == [CallerIdentity(user_id=_USER_ID, extras=_GROUPS)]

    def test_direct_validate_reaches_the_in_process_sweep_with_the_caller(self, mocker: MockerFixture) -> None:
        # The deployment default (`direct`) through the real in-process validator: the caller must
        # arrive at `validate_bundles_in_process`, which opens the caller scope for the whole sweep.
        sweep = mocker.patch(f"{_DIRECT_VALIDATOR_NS}.validate_bundles_in_process", wraps=validate_bundles_in_process)
        client = _build_client(user_id=_USER_ID)

        response = client.post("/v1/validate", json={"mthds_contents": [VALID_MTHDS], "analytics_groups": _GROUPS})

        assert response.status_code == 200, response.text
        assert response.json()["is_valid"] is True
        assert sweep.call_count == 1
        assert _caller_of(sweep.call_args) == CallerIdentity(user_id=_USER_ID, extras=_GROUPS)

    @pytest.mark.parametrize("bad_groups", _BAD_GROUPS)
    def test_validate_refuses_malformed_groups_with_a_422_naming_the_field(self, mocker: MockerFixture, bad_groups: Any) -> None:
        validator = _register_recording_validator(mocker)
        client = _build_client(user_id=_USER_ID)

        response = client.post("/v1/validate", json={"mthds_contents": [VALID_MTHDS], "analytics_groups": bad_groups})

        body = assert_problem(response, status=422, code="request.invalid")
        # The refused field, or a key inside it, which the path names from the field down.
        # A single refused field is the problem itself, with no list restating it.
        assert "errors" not in body, body
        assert validator.caller_identities == []

    def test_validate_failing_on_two_fields_names_both(self, mocker: MockerFixture) -> None:
        # Naming one field would send the caller to fix that one and leave the other for the next
        # request, so the refusal carries one item per refused field.
        validator = _register_recording_validator(mocker)
        client = _build_client(user_id=_USER_ID)

        response = client.post(
            "/v1/validate",
            json={"mthds_contents": [VALID_MTHDS], "allow_signatures": "not-a-bool", "analytics_groups": {"Organization": "org_acme"}},
        )

        body = assert_problem(response, status=422, code="request.invalid")
        assert sorted(field.split(".")[0] for field in problem_items_fields(body)) == ["allow_signatures", "analytics_groups"]
        assert validator.caller_identities == []


class TestWorkPolicyCaller:
    """The work policy is told whose request it is wherever a route loads a method, before a run or a validation states it."""

    @pytest.fixture(name="requests")
    def requests_fixture(self, mocker: MockerFixture) -> Generator[list[WorkRequest], None, None]:
        """Record what a policy is asked, on a deployment accepting Python in a method."""
        mocker.patch("pipelex_api.method_tree_request.is_pipe_func_sandbox_hosted", return_value=True)
        requests: list[WorkRequest] = []

        def record(request: WorkRequest, /) -> WorkRefusal | None:
            requests.append(request)
            return None

        previous = work_policy_slot.current()
        work_policy_slot.install(policy=record)
        yield requests
        work_policy_slot.reset()
        if previous is not None:
            work_policy_slot.install(policy=previous)

    @pytest.mark.parametrize(
        ("path", "body"),
        [
            pytest.param("/v1/validate", {"files": {"main.mthds": VALID_MTHDS, "notes.py": _NOTES_MODULE}}, id="validate-a-tree"),
            pytest.param("/v1/validate", {"mthds_contents": [VALID_MTHDS], "resources": {"notes.py": _NOTES_BASE64}}, id="validate-contents"),
            pytest.param("/v1/validate", _DEPENDENCY_WITH_PYTHON, id="validate-a-dependency"),
            pytest.param("/v1/execute", _DEPENDENCY_WITH_PYTHON, id="execute-a-dependency"),
            pytest.param("/v1/resolve", {"files": {"main.mthds": VALID_MTHDS, "notes.py": _NOTES_MODULE}}, id="resolve"),
        ],
    )
    def test_the_python_of_a_method_is_stated_for_the_requests_caller(self, requests: list[WorkRequest], path: str, body: dict[str, Any]) -> None:
        # Whatever the answer: the contents arm then refuses a file no step names.
        _build_client(user_id=_USER_ID).post(path, json={**body, "analytics_groups": _GROUPS})
        assert any(request.place == WorkPlace.PYTHON_PARSE for request in requests)
        assert all(request.caller_identity == CallerIdentity(user_id=_USER_ID, extras=_GROUPS) for request in requests)

    def test_the_python_of_the_dependencies_a_request_sends_is_counted_together(self, requests: list[WorkRequest]) -> None:
        second_address = STUB_METHOD_ADDRESS.replace("documents", "archives")
        second_manifest = STUB_METHOD_MANIFEST.replace("documents", "archives")
        first = _DEPENDENCY_WITH_PYTHON["dependencies"][STUB_METHOD_ADDRESS]
        dependencies = {STUB_METHOD_ADDRESS: first, second_address: {**first, "METHODS.toml": second_manifest}}
        response = _build_client(user_id=_USER_ID).post("/v1/validate", json={**_DEPENDENCY_WITH_PYTHON, "dependencies": dependencies})
        assert response.status_code == 200, response.text
        parsed_files = [request.amounts[WorkMeasure.ITEMS] for request in requests if request.place == WorkPlace.PYTHON_PARSE]
        assert parsed_files[:2] == [1, 2]

    @pytest.mark.parametrize("path", ["/v1/validate", "/v1/execute"])
    def test_the_names_close_to_an_entry_pipe_are_looked_for_as_the_requests_caller(self, requests: list[WorkRequest], path: str) -> None:
        _build_client(user_id=_USER_ID).post(path, json={"files": _FILES_WITH_NO_ENTRY, "analytics_groups": _GROUPS})
        assert any(request.place == WorkPlace.CLOSE_NAMES for request in requests)
        assert all(request.caller_identity == CallerIdentity(user_id=_USER_ID, extras=_GROUPS) for request in requests)


class TestWorkPolicyRefusal:
    """What a route answers when the work policy refuses one place, whatever the amount."""

    @pytest.fixture(name="refuse")
    def refuse_fixture(self) -> Generator[Callable[[WorkPlace], None], None, None]:
        previous = work_policy_slot.current()

        def install(place: WorkPlace) -> None:
            def judge(request: WorkRequest, /) -> WorkRefusal | None:
                return WorkRefusal(reason="Too much here.", advice="Send less.") if request.place == place else None

            work_policy_slot.install(policy=judge)

        yield install
        work_policy_slot.reset()
        if previous is not None:
            work_policy_slot.install(policy=previous)

    @pytest.mark.parametrize("place", [WorkPlace.CONCEPT_CLASSES, WorkPlace.CRATE_NORMALIZATION, WorkPlace.PIPE_IO_CONTRACTS])
    def test_a_refused_method_is_an_invalid_verdict_wherever_it_is_refused(self, refuse: Callable[[WorkPlace], None], place: WorkPlace) -> None:
        refining = VALID_MTHDS + '\n[concept.Note]\ndescription = "A note"\nstructure = { body = "What it says" }\n'
        refining += '\n[concept.Memo]\ndescription = "A memo"\nrefines = "Note"\n'
        refuse(place)
        response = _build_client(user_id=_USER_ID).post("/v1/pipe-io", json={"files": {"main.mthds": refining}})
        assert response.status_code == 200, response.text
        assert response.json()["is_valid"] is False
        assert "Too much here." in response.text

    @pytest.mark.parametrize(
        ("path", "body"),
        [pytest.param("/v1/validate", {}, id="validate"), pytest.param("/v1/pipe-io", {"pipe_ref": "smoke.echo"}, id="pipe-io-naming-its-pipe")],
    )
    def test_an_entry_the_request_does_not_need_is_left_unstated(self, refuse: Callable[[WorkPlace], None], path: str, body: dict[str, Any]) -> None:
        refuse(WorkPlace.CLOSE_NAMES)
        response = _build_client(user_id=_USER_ID).post(path, json={"files": _FILES_WITH_NO_ENTRY, **body})
        assert response.status_code == 200, response.text
        assert response.json()["is_valid"] is True
        assert response.json().get("default_pipe_ref") is None
