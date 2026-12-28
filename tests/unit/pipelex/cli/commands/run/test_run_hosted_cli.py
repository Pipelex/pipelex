"""Unit tests for `pipelex run method|pipe|bundle --hosted`: what each command sends, and what it saves.

`run_hosted` is mocked at the CLI seam, so no request leaves; the client is the real one, built from the flags and
the environment as a real run builds it.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import typer
from mthds.protocol.models import VersionInfo
from mthds.protocol.problem.models import Problem, ProblemItem
from pipelex_sdk.client import PipelexAPIClient
from pipelex_sdk.errors import ApiResponseError, ApiUnreachableError, MissingMainStuffError, RunFailedError, RunTimeoutError, run_failed_problem
from pipelex_sdk.problem_items import read_problem_items
from pipelex_sdk.runs import PipelexRunResultStart, RunResults, RunStatus
from pipelex_sdk.secret_guard import SecretFinding
from pydantic import ValidationError
from rich.console import Console
from typer.testing import CliRunner

from pipelex.cli._cli import app as pipelex_app
from pipelex.cli.commands.run.bundle_cmd import run_bundle_cmd
from pipelex.cli.commands.run.method_cmd import run_method_cmd
from pipelex.cli.commands.run.pipe_cmd import run_pipe_cmd
from pipelex.core.pipes.pipe_io_artifacts import render_pipe_io_artifact_files
from pipelex.errors.problem import UNKNOWN_CODE_ITEM_DETAIL
from pipelex.hosted.client_factory import PIPELEX_API_KEY_ENV_KEY, PIPELEX_BASE_URL_ENV_KEY
from pipelex.hosted.error_rendering import HOSTED_MISSING_KEY_NEXT_STEP, HOSTED_WORKSPACE_NOT_FOUND_NEXT_STEP, describe_hosted_error
from pipelex.hosted.exceptions import HostedMethodInvalidError, HostedRunPollingError
from pipelex.hosted.hosted_run import HostedRunOutcome, HostedRunRequest
from pipelex.hosted.run_config import RunExecution
from pipelex.system.configuration.config_loader import config_manager
from pipelex.system.environment import PIPELEX_HOME_ENV_KEY, PIPELEXPATH_ENV_KEY
from tests.helpers.pipe_io_artifacts import make_pipe_io_artifacts
from tests.unit.pipelex.cli.agent_cli.cases import PipeIoItems
from tests.unit.pipelex.hosted.cases import HostedRefusals, HostedStoredTexts, HostedVersions

if TYPE_CHECKING:
    from unittest.mock import AsyncMock

    from pytest_mock import MockerFixture

pytestmark = pytest.mark.usefixtures("every_folder_trusted")

RUN_HOSTED_MODULE = "pipelex.cli.commands.run._run_hosted"
RUN_CORE_MODULE = "pipelex.cli.commands.run._run_core"
BUNDLE_CMD_MODULE = "pipelex.cli.commands.run.bundle_cmd"
PIPE_CMD_MODULE = "pipelex.cli.commands.run.pipe_cmd"
EXECUTION_MODULE = "pipelex.hosted.execution"
ROOT_CLI_MODULE = "pipelex.cli._cli"
TEXT_STATS_REF = "github.com/Pipelex/methods/text_stats@v0.1.7"
#: The line the failure report gives the item of `HostedRefusals.INVALID_METHOD`: its code, its sentence and where.
INVALID_METHOD_ITEM_LINE = (
    "- model.unknown: The method names the llm model 'gpt-5.1', which no catalog knows. (pipe 'draft_pitch', field 'model', file 'bundle.mthds')"
)

BUNDLE = """domain = "probe"
main_pipe = "summarize"

[pipe.summarize]
type = "PipeLLM"
description = "Summarize"
inputs = { text = "Text" }
output = "Text"
prompt = "Summarize $text"
"""
WORKSPACE_ID = "ws_0a1b2c3d"
LIBRARY_BUNDLE = 'domain = "probe_lib"\n'
REPORT_TEXT = "# Report\n\nAll good."
HOSTED_RESULTS: dict[str, Any] = {
    "pipeline_run_id": "run_42",
    "main_stuff": {"text": REPORT_TEXT},
    "graph_spec": {"graph_id": "run_42", "nodes": [], "edges": []},
    "working_memory": {
        "root": {"main_stuff": {"concept": "native.Text", "content": {"text": REPORT_TEXT}, "stuff_code": "abc", "stuff_name": "main_stuff"}},
        "aliases": {},
    },
}


def _results_body_drift() -> ValidationError:
    """The pydantic error a results body that drifted from the SDK's model raises when it is read."""
    try:
        RunResults.model_validate({"main_stuff": 1})
    except ValidationError as drift:
        return drift
    msg = "the drifted body validated"
    raise AssertionError(msg)


def _refused_start(*, status: int, body: str, headers: dict[str, str] | None = None) -> ApiResponseError:
    """The error pipelex-sdk raises when the hosted API answers `POST /v1/start` with this status, body and headers."""
    return ApiResponseError(
        f"API POST /v1/start failed ({status})",
        api_url="https://api.pipelex.com",
        status=status,
        status_text="Refused",
        response_body=body,
        headers={"content-type": "application/json", **(headers or {})},
        may_start_run=True,
    )


def _row(*, label: str, value: str) -> str:
    """The pattern of a row of the failure report: its label, padded to the rows' common width, then its value."""
    return rf"{re.escape(label)}:\s+{re.escape(value)}"


def _hosted_request(*, run_hosted: AsyncMock) -> HostedRunRequest:
    assert run_hosted.await_args is not None
    request = run_hosted.await_args.kwargs["request"]
    assert isinstance(request, HostedRunRequest)
    return request


def _hosted_api_answering(mocker: MockerFixture, *, results: dict[str, Any]) -> None:
    """The real client, `run_hosted` included, over a hosted API that acknowledges the start and answers these results."""
    mocker.patch.object(PipelexAPIClient, "version", new=mocker.AsyncMock(return_value=VersionInfo.model_validate_json(HostedVersions.HOSTED)))
    started = PipelexRunResultStart(pipeline_run_id=HostedStoredTexts.RUN_ID)
    mocker.patch.object(PipelexAPIClient, "start", new=mocker.AsyncMock(return_value=started))
    mocker.patch.object(PipelexAPIClient, "wait_for_result", new=mocker.AsyncMock(return_value=RunResults.model_validate(results)))


class TestRunHostedCli:
    @pytest.fixture(autouse=True)
    def no_hosted_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv(PIPELEX_BASE_URL_ENV_KEY, raising=False)
        monkeypatch.setenv(PIPELEX_API_KEY_ENV_KEY, "plx_sk_test_not_a_secret")

    @pytest.fixture
    def run_hosted(self, mocker: MockerFixture) -> AsyncMock:
        outcome = HostedRunOutcome(results=RunResults.model_validate(HOSTED_RESULTS))
        mocked: AsyncMock = mocker.patch(f"{RUN_HOSTED_MODULE}.run_hosted", new=mocker.AsyncMock(return_value=outcome))
        return mocked

    @pytest.fixture
    def bundle_dir(self, tmp_path: Path) -> Path:
        """A pipeline directory with its bundle and a second library file beside it."""
        pipeline_dir = tmp_path / "pipeline"
        pipeline_dir.mkdir()
        (pipeline_dir / "bundle.mthds").write_text(BUNDLE, encoding="utf-8")
        (pipeline_dir / "lib.mthds").write_text(LIBRARY_BUNDLE, encoding="utf-8")
        return pipeline_dir

    def test_a_folder_run_sends_its_tree_and_saves_the_outputs(self, run_hosted: AsyncMock, bundle_dir: Path, tmp_path: Path) -> None:
        output_dir = tmp_path / "results"

        run_bundle_cmd(path=str(bundle_dir), hosted=True, output_dir=str(output_dir), no_pretty_print=True)

        request = _hosted_request(run_hosted=run_hosted)
        assert request.pipe_code == "probe.summarize"
        assert request.contents == {"bundle.mthds": BUNDLE.encode(), "lib.mthds": LIBRARY_BUNDLE.encode()}
        assert request.method_ref is None
        assert request.method_id is None
        saved_dir = output_dir / "summarize_output_01"
        assert json.loads((saved_dir / "main_stuff.json").read_text(encoding="utf-8")) == {"text": REPORT_TEXT}
        assert (saved_dir / "main_stuff.md").read_text(encoding="utf-8") == REPORT_TEXT
        assert json.loads((saved_dir / "working_memory.json").read_text(encoding="utf-8"))["root"]["main_stuff"]["concept"] == "native.Text"
        assert json.loads((saved_dir / "graphspec.json").read_text(encoding="utf-8"))["graph_id"] == "run_42"

    def test_the_graph_is_saved_with_the_files_describing_it(self, run_hosted: AsyncMock, bundle_dir: Path, tmp_path: Path) -> None:
        """`pipelex graph render` reads them beside the graphspec, under the names and bytes a local run gives them."""
        artifacts = make_pipe_io_artifacts(pipe_ref="probe.summarize")
        results = RunResults.model_validate({**HOSTED_RESULTS, **artifacts.model_dump(mode="json")})
        run_hosted.return_value = HostedRunOutcome(results=results)

        run_bundle_cmd(path=str(bundle_dir), hosted=True, output_dir=str(tmp_path / "results"), no_pretty_print=True)

        saved_dir = tmp_path / "results" / "summarize_output_01"
        for file_name, text in render_pipe_io_artifact_files(artifacts).items():
            assert (saved_dir / file_name).read_text(encoding="utf-8") == text

    def test_no_graph_saves_no_graphspec(self, run_hosted: AsyncMock, bundle_dir: Path, tmp_path: Path) -> None:
        run_bundle_cmd(path=str(bundle_dir), hosted=True, output_dir=str(tmp_path / "results"), graph=False, no_pretty_print=True)

        run_hosted.assert_awaited_once()
        assert not (tmp_path / "results" / "summarize_output_01" / "graphspec.json").exists()

    @pytest.mark.parametrize(
        ("name", "expected_method_ref", "expected_method_id"),
        [
            ("github.com/Pipelex/methods/text_stats@v0.1.7", "github.com/Pipelex/methods/text_stats@v0.1.7", None),
            ("https://github.com/Pipelex/methods/tree/main/text_stats", "github.com/Pipelex/methods/text_stats", None),
            ("mt_abc123", None, "mt_abc123"),
        ],
    )
    def test_method_named_remotely_is_resolved_by_the_hosted_api(
        self,
        mocker: MockerFixture,
        run_hosted: AsyncMock,
        tmp_path: Path,
        name: str,
        expected_method_ref: str | None,
        expected_method_id: str | None,
    ) -> None:
        """An address and a catalog id are sent as names: nothing is fetched or read on this machine."""
        fetch = mocker.patch("pipelex.cli.method_resolver.fetch_method_package", side_effect=AssertionError("fetched"))

        run_method_cmd(name=name, hosted=True, inputs='{"text": "Hello"}', output_dir=str(tmp_path), no_pretty_print=True)

        request = _hosted_request(run_hosted=run_hosted)
        assert request.method_ref == expected_method_ref
        assert request.method_id == expected_method_id
        assert request.contents is None
        assert request.pipe_code is None
        assert request.inputs == {"text": "Hello"}
        fetch.assert_not_called()

    def test_an_inputs_file_anchors_its_relative_paths_to_its_directory(self, run_hosted: AsyncMock, tmp_path: Path) -> None:
        inputs_dir = tmp_path / "inputs"
        inputs_dir.mkdir()
        (inputs_dir / "inputs.json").write_text('{"document": "invoice.pdf"}', encoding="utf-8")

        run_method_cmd(
            name="github.com/Pipelex/methods/documents@v0.1.7",
            pipe="extract_document_text",
            hosted=True,
            inputs=str(inputs_dir / "inputs.json"),
            output_dir=str(tmp_path),
            no_pretty_print=True,
        )

        request = _hosted_request(run_hosted=run_hosted)
        assert request.pipe_code == "extract_document_text"
        assert request.inputs_base_dir == inputs_dir.resolve()

    def test_the_configured_default_runs_hosted_and_local_overrides_it(
        self, mocker: MockerFixture, run_hosted: AsyncMock, bundle_dir: Path, tmp_path: Path
    ) -> None:
        """`[run] execution = "hosted"` sends a run with no flag; `--local` keeps the run on this machine."""
        mocker.patch(f"{EXECUTION_MODULE}.configured_run_execution", return_value=RunExecution.HOSTED)
        local_run = mocker.patch(f"{BUNDLE_CMD_MODULE}.execute_run")

        run_bundle_cmd(path=str(bundle_dir), output_dir=str(tmp_path), no_pretty_print=True)
        run_hosted.assert_awaited_once()
        local_run.assert_not_called()

        run_bundle_cmd(path=str(bundle_dir), hosted=False, output_dir=str(tmp_path), no_pretty_print=True)
        local_run.assert_called_once()
        run_hosted.assert_awaited_once()

    @pytest.mark.parametrize(
        "flags",
        [
            {"hosted": True, "dry_run": True},
            {"hosted": True, "orchestrator": "temporal"},
            {"hosted": True, "save_csv": "out.csv"},
            {"hosted": True, "costs": False},
            {"hosted": True, "graph_full_data": True},
            {"hosted": False, "base_url": "https://api.pipelex.com"},
            {"hosted": False, "workspace": WORKSPACE_ID},
            {"hosted": True, "workspace": ""},
            {"hosted": True, "base_url": "https://api.pipelex.com/v1"},
        ],
    )
    def test_local_only_flags_and_a_misplaced_base_url_or_workspace_are_refused(
        self, mocker: MockerFixture, run_hosted: AsyncMock, bundle_dir: Path, flags: dict[str, Any]
    ) -> None:
        local_run = mocker.patch(f"{BUNDLE_CMD_MODULE}.execute_run")

        with pytest.raises(typer.Exit) as exc_info:
            run_bundle_cmd(path=str(bundle_dir), **flags)

        assert exc_info.value.exit_code == 1
        run_hosted.assert_not_awaited()
        local_run.assert_not_called()

    @pytest.mark.parametrize("workspace", [WORKSPACE_ID, None], ids=["named", "not_named"])
    @pytest.mark.parametrize("command", ["bundle", "pipe", "method"])
    def test_the_workspace_flag_names_the_run_s_workspace(
        self, mocker: MockerFixture, run_hosted: AsyncMock, bundle_dir: Path, tmp_path: Path, command: str, workspace: str | None
    ) -> None:
        mocker.patch(f"{PIPE_CMD_MODULE}.resolve_pipe_from_exports", return_value=None)
        output_dir = str(tmp_path / "results")

        match command:
            case "bundle":
                run_bundle_cmd(path=str(bundle_dir), hosted=True, workspace=workspace, output_dir=output_dir, no_pretty_print=True)
            case "pipe":
                library_dir = [str(bundle_dir)]
                run_pipe_cmd(
                    pipe_code="summarize", hosted=True, workspace=workspace, library_dir=library_dir, output_dir=output_dir, no_pretty_print=True
                )
            case _:
                run_method_cmd(name="mt_abc123", hosted=True, workspace=workspace, output_dir=output_dir, no_pretty_print=True)

        assert _hosted_request(run_hosted=run_hosted).workspace_id == workspace

    def test_a_refused_workspace_is_named_in_the_report(self, mocker: MockerFixture, bundle_dir: Path) -> None:
        """The hosted API words a workspace you are not in as a member that does not exist: the report names the workspace."""
        failure_output = io.StringIO()
        mocker.patch(f"{RUN_HOSTED_MODULE}.get_console", return_value=Console(file=io.StringIO(), width=250))
        # Wide enough for the next step's whole line.
        mocker.patch(f"{RUN_HOSTED_MODULE}.get_error_console", return_value=Console(file=failure_output, width=1000))
        refusal = _refused_start(status=404, body=HostedRefusals.WORKSPACE_NOT_FOUND)
        mocker.patch(f"{RUN_HOSTED_MODULE}.run_hosted", new=mocker.AsyncMock(side_effect=refusal))

        with pytest.raises(typer.Exit):
            run_bundle_cmd(path=str(bundle_dir), hosted=True, workspace=WORKSPACE_ID)

        printed = failure_output.getvalue()
        assert f"The workspace {WORKSPACE_ID} does not exist, or you are not in it." in printed
        assert re.search(_row(label="Next step", value=HOSTED_WORKSPACE_NOT_FOUND_NEXT_STEP), printed)

    def test_a_pipe_run_with_no_library_is_refused(self, mocker: MockerFixture, run_hosted: AsyncMock, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("PIPELEXPATH", raising=False)
        mocker.patch(f"{PIPE_CMD_MODULE}.resolve_pipe_from_exports", return_value=None)

        with pytest.raises(typer.Exit) as exc_info:
            run_pipe_cmd(pipe_code="summarize", hosted=True)

        assert exc_info.value.exit_code == 1
        run_hosted.assert_not_awaited()

    def test_a_pipe_run_sends_its_library(self, mocker: MockerFixture, run_hosted: AsyncMock, bundle_dir: Path, tmp_path: Path) -> None:
        mocker.patch(f"{PIPE_CMD_MODULE}.resolve_pipe_from_exports", return_value=None)

        run_pipe_cmd(pipe_code="summarize", hosted=True, library_dir=[str(bundle_dir)], output_dir=str(tmp_path), no_pretty_print=True)

        request = _hosted_request(run_hosted=run_hosted)
        assert request.pipe_code == "summarize"
        assert request.contents == {"bundle.mthds": BUNDLE.encode(), "lib.mthds": LIBRARY_BUNDLE.encode()}

    def test_a_hosted_failure_exits_with_its_next_step(self, mocker: MockerFixture, bundle_dir: Path) -> None:
        unreachable = ApiUnreachableError("Could not reach Pipelex API at https://api.pipelex.com (ConnectError)", api_url="https://api.pipelex.com")
        mocker.patch(f"{RUN_HOSTED_MODULE}.run_hosted", new=mocker.AsyncMock(side_effect=unreachable))
        print_failure = mocker.patch(f"{RUN_HOSTED_MODULE}._print_hosted_failure")

        with pytest.raises(typer.Exit) as exc_info:
            run_bundle_cmd(path=str(bundle_dir), hosted=True)

        assert exc_info.value.exit_code == 1
        print_failure.assert_called_once_with(error=unreachable, credential_sent=True, workspace_id=None)

    def test_a_bundle_file_without_a_library_sends_pipelexpath(
        self, monkeypatch: pytest.MonkeyPatch, run_hosted: AsyncMock, bundle_dir: Path, tmp_path: Path
    ) -> None:
        """A local run of a bundle file loads PIPELEXPATH when no -L is given; a hosted one sends it, beside the bundle's own tree."""
        shared_dir = tmp_path / "shared"
        shared_dir.mkdir()
        (shared_dir / "shared.mthds").write_text(LIBRARY_BUNDLE, encoding="utf-8")
        monkeypatch.setenv(PIPELEXPATH_ENV_KEY, str(shared_dir))

        run_bundle_cmd(path=str(bundle_dir / "bundle.mthds"), hosted=True, output_dir=str(tmp_path / "results"), no_pretty_print=True)

        request = _hosted_request(run_hosted=run_hosted)
        assert list(request.contents or {}) == ["bundle.mthds", "shared/shared.mthds"]

    def test_a_folder_run_names_its_main_pipe_by_its_domain_when_two_domains_share_its_code(self, run_hosted: AsyncMock, tmp_path: Path) -> None:
        """The hosted API starts at the pipe the local run would, never at a same-coded pipe of another domain sent with it."""
        method_dir = tmp_path / "method"
        method_dir.mkdir()
        (method_dir / "a_first.mthds").write_text(
            BUNDLE.replace('domain = "probe"\nmain_pipe = "summarize"', 'domain = "probe_other"'), encoding="utf-8"
        )
        (method_dir / "z_entry.mthds").write_text(BUNDLE.replace('domain = "probe"', 'domain = "probe_entry"'), encoding="utf-8")
        output_dir = tmp_path / "results"

        run_bundle_cmd(path=str(method_dir), hosted=True, output_dir=str(output_dir), no_pretty_print=True)

        request = _hosted_request(run_hosted=run_hosted)
        assert request.pipe_code == "probe_entry.summarize"
        assert (output_dir / "summarize_output_01" / "main_stuff.json").is_file()

    def test_a_named_text_output_is_saved_as_markdown_too(self, mocker: MockerFixture, bundle_dir: Path, tmp_path: Path) -> None:
        """The working memory names the main output through its `main_stuff` alias when a step named it."""
        named = RunResults.model_validate(
            {
                "pipeline_run_id": "run_6",
                "main_stuff": {"text": REPORT_TEXT},
                "working_memory": {
                    "root": {"summary": {"concept": "native.Text", "content": {"text": REPORT_TEXT}}},
                    "aliases": {"main_stuff": "summary"},
                },
            }
        )
        mocker.patch(f"{RUN_HOSTED_MODULE}.run_hosted", new=mocker.AsyncMock(return_value=HostedRunOutcome(results=named)))
        output_dir = tmp_path / "results"

        run_bundle_cmd(path=str(bundle_dir), hosted=True, output_dir=str(output_dir), no_pretty_print=True)

        assert (output_dir / "summarize_output_01" / "main_stuff.md").read_text(encoding="utf-8") == REPORT_TEXT

    def test_an_absent_output_prints_its_reason_and_a_file_left_home_is_named(self, mocker: MockerFixture, bundle_dir: Path, tmp_path: Path) -> None:
        """The run completed without a value: the reason of the absence it all comes from is what a person reads."""
        absent = {
            "_absent": True,
            "variable_name": "summary",
            "kind": "skipped",
            "reason": "skipped because input 'draft' is absent",
            "upstream": {"variable_name": "draft", "kind": "not_provided", "reason": "the caller left out 'draft'"},
        }
        outcome = HostedRunOutcome(
            results=RunResults(pipeline_run_id="run_8", main_stuff=absent), withheld_files=(SecretFinding(path=".env", reason="it is a key file"),)
        )
        mocker.patch(f"{RUN_HOSTED_MODULE}.run_hosted", new=mocker.AsyncMock(return_value=outcome))
        output = io.StringIO()
        mocker.patch(f"{RUN_HOSTED_MODULE}.get_console", return_value=Console(file=output, width=250))

        run_bundle_cmd(path=str(bundle_dir), hosted=True, output_dir=str(tmp_path / "results"))

        printed = output.getvalue()
        assert "resolved absent: the caller left out 'draft'" in printed
        assert ".env: it is a key file" in printed
        assert "Hosted run completed successfully" in printed

    def test_a_stored_long_text_output_is_shown_and_saved_as_its_text(self, mocker: MockerFixture, bundle_dir: Path, tmp_path: Path) -> None:
        """A long Text output the hosted API answers as a stored text's reference is saved as its text, never as the reference."""
        _hosted_api_answering(mocker, results=HostedStoredTexts.LOADABLE_RESULTS)
        output = io.StringIO()
        mocker.patch(f"{RUN_HOSTED_MODULE}.get_console", return_value=Console(file=output, width=250))
        output_dir = tmp_path / "results"

        run_bundle_cmd(path=str(bundle_dir), hosted=True, output_dir=str(output_dir), no_pretty_print=True)

        run_folder = output_dir / "summarize_output_01"
        assert (run_folder / "main_stuff.md").read_text(encoding="utf-8") == HostedStoredTexts.LONG_TEXT
        assert json.loads((run_folder / "main_stuff.json").read_text(encoding="utf-8")) == {"text": HostedStoredTexts.LONG_TEXT}
        assert "Hosted run completed successfully" in output.getvalue()

    def test_a_stored_text_that_cannot_be_loaded_is_saved_as_its_reference_and_reported(
        self, mocker: MockerFixture, bundle_dir: Path, tmp_path: Path
    ) -> None:
        """The run completed: its output is saved as the reference the hosted API answered, and stderr says which text did not load and why."""
        _hosted_api_answering(mocker, results=HostedStoredTexts.FOREIGN_RESULTS)
        output = io.StringIO()
        failure_output = io.StringIO()
        mocker.patch(f"{RUN_HOSTED_MODULE}.get_console", return_value=Console(file=output, width=250))
        mocker.patch(f"{RUN_HOSTED_MODULE}.get_error_console", return_value=Console(file=failure_output, width=250))
        output_dir = tmp_path / "results"

        run_bundle_cmd(path=str(bundle_dir), hosted=True, output_dir=str(output_dir), no_pretty_print=True)

        run_folder = output_dir / "summarize_output_01"
        assert json.loads((run_folder / "main_stuff.json").read_text(encoding="utf-8")) == HostedStoredTexts.FOREIGN_REFERENCE
        assert not (run_folder / "main_stuff.md").exists()
        reported = failure_output.getvalue()
        assert "A stored text of the run's output could not be loaded" in reported
        assert "unsupported_url" in reported
        assert HostedStoredTexts.FOREIGN_URL in reported
        printed = output.getvalue()
        assert "Hosted run completed, but a stored text of its output was not loaded" in printed
        assert "Hosted run completed successfully" not in printed

    def test_an_unexpected_failure_exits_with_a_failure_line(self, mocker: MockerFixture, bundle_dir: Path) -> None:
        """A failure no hosted arm names, such as a results body that drifted, is a failure line and exit 1, not a traceback."""
        output = io.StringIO()
        mocker.patch(f"{RUN_HOSTED_MODULE}.get_console", return_value=Console(file=output, width=250))
        mocker.patch(f"{RUN_HOSTED_MODULE}.run_hosted", new=mocker.AsyncMock(side_effect=_results_body_drift()))

        with pytest.raises(typer.Exit) as exc_info:
            run_bundle_cmd(path=str(bundle_dir), hosted=True)

        assert exc_info.value.exit_code == 1
        printed = output.getvalue()
        assert "Failed to run on the hosted API" in printed
        assert "ValidationError" in printed
        assert "Traceback" not in printed

    @pytest.mark.parametrize(
        ("error", "expected_lines"),
        [
            (
                _refused_start(status=422, body=HostedRefusals.INVALID_METHOD),
                [
                    _row(label="Problem", value="The method does not validate"),
                    _row(label="Next step", value=HostedRefusals.INVALID_METHOD_NEXT_STEP),
                    _row(label="Code", value="method.invalid (domain method, retry no)"),
                    _row(label="Request id", value="01M55PINVALIDMETHOD000000"),
                    re.escape(INVALID_METHOD_ITEM_LINE),
                ],
            ),
            (
                _refused_start(status=429, body=HostedRefusals.RATE_LIMITED, headers={"retry-after": "30"}),
                [
                    _row(label="Detail", value="Too many runs started in the last minute."),
                    _row(label="Code", value="account.rate_limited (domain account, retry yes, after 30 seconds)"),
                ],
            ),
            (
                _refused_start(status=401, body=HostedRefusals.BARE_UNAUTHORIZED),
                [_row(label="Code", value="auth.invalid_credential (domain account, retry no)"), re.escape(PIPELEX_API_KEY_ENV_KEY)],
            ),
            (
                RunFailedError(
                    "Run finished with status FAILED: The method does not validate.",
                    run_id="run_9",
                    status=RunStatus.FAILED,
                    problem=run_failed_problem(
                        run_id="run_9", status=RunStatus.FAILED, run_error=Problem.model_validate_json(HostedRefusals.INVALID_METHOD)
                    ),
                ),
                [
                    _row(label="Code", value="run.failed (domain runtime, retry no)"),
                    _row(label="Run", value="run_9"),
                    re.escape("The run's own problem"),
                    _row(label="Code", value="method.invalid (domain method, retry no)"),
                    re.escape(INVALID_METHOD_ITEM_LINE),
                ],
            ),
            (
                HostedMethodInvalidError(
                    "The hosted API cannot load the method: Bundle does not load",
                    errors=[ProblemItem.model_validate(item) for item in HostedRefusals.INVALID_METHOD_ITEMS],
                ),
                [
                    re.escape("The hosted API cannot load the method: Bundle does not load"),
                    _row(label="Code", value="method.invalid (domain method, retry no)"),
                    re.escape(INVALID_METHOD_ITEM_LINE),
                    re.escape("Tip: Fix the method as each of its errors says, then run it again"),
                ],
            ),
            (
                HostedRunPollingError("The run run_7 started on the hosted API, but following it failed", pipeline_run_id="run_7"),
                [_row(label="Run", value="run_7"), re.escape("may still be running")],
            ),
            (
                RunTimeoutError("Run 'run_7' did not finish within 1200s", run_id="run_7", timeout_seconds=1200.0),
                [_row(label="Run", value="run_7"), _row(label="Code", value="client.follow_failed (domain runtime, retry outcome_unknown)")],
            ),
            (MissingMainStuffError("Completed run 'run_7' returned no main stuff", run_id="run_7"), [_row(label="Run", value="run_7")]),
        ],
        ids=["method_invalid", "rate_limited", "bare_unauthorized", "run_failed", "pipe_io_invalid", "polling", "timeout", "no_main_stuff"],
    )
    def test_a_hosted_failure_prints_its_problem_its_items_and_its_run(
        self, mocker: MockerFixture, bundle_dir: Path, error: Exception, expected_lines: list[str]
    ) -> None:
        """The report is the problem the agent CLI reports, its code with its domain and retry verdict, its next step, its
        request, its run and its items, and the failed run's own problem; it goes to stderr, the run's output stream holding none of it.
        """
        output = io.StringIO()
        failure_output = io.StringIO()
        mocker.patch(f"{RUN_HOSTED_MODULE}.get_console", return_value=Console(file=output, width=250))
        mocker.patch(f"{RUN_HOSTED_MODULE}.get_error_console", return_value=Console(file=failure_output, width=250))
        mocker.patch(f"{RUN_HOSTED_MODULE}.run_hosted", new=mocker.AsyncMock(side_effect=error))

        with pytest.raises(typer.Exit):
            run_bundle_cmd(path=str(bundle_dir), hosted=True)

        printed = failure_output.getvalue()
        for expected_line in expected_lines:
            assert re.search(expected_line, printed), expected_line
            assert not re.search(expected_line, output.getvalue())

    def test_an_item_of_a_code_newer_than_this_client_keeps_the_runner_s_sentence(self, mocker: MockerFixture, bundle_dir: Path) -> None:
        """An item of pipe-io's verdict under a code this client's registry does not hold is printed as the runner wrote
        it, never as the generic sentence, and the problem both CLIs share keeps its parameters.
        """
        refused = HostedMethodInvalidError(
            "The hosted API cannot load the method: Bundle does not load", errors=read_problem_items([PipeIoItems.NEWER_CODE])
        )
        failure_output = io.StringIO()
        mocker.patch(f"{RUN_HOSTED_MODULE}.get_console", return_value=Console(file=io.StringIO(), width=250))
        mocker.patch(f"{RUN_HOSTED_MODULE}.get_error_console", return_value=Console(file=failure_output, width=1000))
        mocker.patch(f"{RUN_HOSTED_MODULE}.run_hosted", new=mocker.AsyncMock(side_effect=refused))

        with pytest.raises(typer.Exit):
            run_bundle_cmd(path=str(bundle_dir), hosted=True)

        printed = failure_output.getvalue()
        assert f"- method.construct_unsupported_here: {PipeIoItems.NEWER_CODE['detail']} (pipe 'summarize', file 'main.mthds')" in printed
        assert UNKNOWN_CODE_ITEM_DETAIL not in printed
        shared = describe_hosted_error(error=refused, credential_sent=True).problem
        assert [item.as_wire() for item in shared.errors or []] == [PipeIoItems.NEWER_CODE]

    def test_a_refused_request_that_carried_no_key_is_a_missing_credential(
        self, mocker: MockerFixture, bundle_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """With no key sent, the edge's bare refusal is a missing credential, and the next step says how to get a key."""
        monkeypatch.setenv(PIPELEX_API_KEY_ENV_KEY, "")
        failure_output = io.StringIO()
        mocker.patch(f"{RUN_HOSTED_MODULE}.get_console", return_value=Console(file=io.StringIO(), width=250))
        # Wide enough for the next step's whole line.
        mocker.patch(f"{RUN_HOSTED_MODULE}.get_error_console", return_value=Console(file=failure_output, width=1000))
        refusal = _refused_start(status=403, body=HostedRefusals.BARE_FORBIDDEN)
        mocker.patch(f"{RUN_HOSTED_MODULE}.run_hosted", new=mocker.AsyncMock(side_effect=refusal))

        with pytest.raises(typer.Exit):
            run_bundle_cmd(path=str(bundle_dir), hosted=True)

        printed = failure_output.getvalue()
        assert re.search(_row(label="Code", value="auth.missing_credential (domain account, retry no)"), printed)
        assert re.search(_row(label="Next step", value=HOSTED_MISSING_KEY_NEXT_STEP), printed)

    def test_an_acknowledged_start_is_announced_with_its_run_id(self, mocker: MockerFixture, bundle_dir: Path, tmp_path: Path) -> None:
        output = io.StringIO()
        mocker.patch(f"{RUN_HOSTED_MODULE}.get_console", return_value=Console(file=output, width=250))
        outcome = HostedRunOutcome(results=RunResults.model_validate(HOSTED_RESULTS))

        def _started(**kwargs: Any) -> HostedRunOutcome:
            kwargs["on_started"](pipeline_run_id="run_42")
            return outcome

        mocker.patch(f"{RUN_HOSTED_MODULE}.run_hosted", new=mocker.AsyncMock(side_effect=_started))

        run_bundle_cmd(path=str(bundle_dir), hosted=True, output_dir=str(tmp_path / "results"), no_pretty_print=True)

        assert "Run run_42 started on the hosted API" in output.getvalue()

    @pytest.mark.parametrize("interruption", [KeyboardInterrupt(), asyncio.CancelledError()])
    def test_an_interrupted_run_names_the_run_that_keeps_going_and_exits_130(
        self, mocker: MockerFixture, bundle_dir: Path, interruption: BaseException
    ) -> None:
        """Ctrl-C stops the wait, not the run: the run id is what finds it again."""
        output = io.StringIO()
        failure_output = io.StringIO()
        mocker.patch(f"{RUN_HOSTED_MODULE}.get_console", return_value=Console(file=output, width=250))
        mocker.patch(f"{RUN_HOSTED_MODULE}.get_error_console", return_value=Console(file=failure_output, width=250))

        def _started_then_interrupted(**kwargs: Any) -> HostedRunOutcome:
            kwargs["on_started"](pipeline_run_id="run_77")
            raise interruption

        mocker.patch(f"{RUN_HOSTED_MODULE}.run_hosted", new=mocker.AsyncMock(side_effect=_started_then_interrupted))

        with pytest.raises(typer.Exit) as exc_info:
            run_bundle_cmd(path=str(bundle_dir), hosted=True)

        assert exc_info.value.exit_code == 130
        assert "Run run_77 started on the hosted API" in output.getvalue()
        printed = failure_output.getvalue()
        assert re.search(_row(label="Run", value="run_77"), printed)
        assert "keeps going on the hosted API" in printed
        assert "Traceback" not in printed

    def test_an_interruption_before_the_acknowledgement_points_at_the_run_history(self, mocker: MockerFixture, bundle_dir: Path) -> None:
        failure_output = io.StringIO()
        mocker.patch(f"{RUN_HOSTED_MODULE}.get_console", return_value=Console(file=io.StringIO(), width=250))
        mocker.patch(f"{RUN_HOSTED_MODULE}.get_error_console", return_value=Console(file=failure_output, width=250))
        mocker.patch(f"{RUN_HOSTED_MODULE}.run_hosted", new=mocker.AsyncMock(side_effect=KeyboardInterrupt()))

        with pytest.raises(typer.Exit) as exc_info:
            run_bundle_cmd(path=str(bundle_dir), hosted=True)

        assert exc_info.value.exit_code == 130
        printed = failure_output.getvalue()
        assert "run history" in printed
        assert not re.search(r"Run:\s", printed)

    def test_a_stale_project_configuration_is_reported_once_with_its_remedy_and_the_run_goes_on(
        self,
        mocker: MockerFixture,
        monkeypatch: pytest.MonkeyPatch,
        run_hosted: AsyncMock,
        bundle_dir: Path,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A hosted run never boots, so nothing else emits the warning the loader parks when it carries a stale file forward.

        The project file still sets the graph renderings a release retired, so every unbooted read of the configuration refuses it
        before the ledger carries it forward: the run reads it more than once, and none of those refusals may print a traceback.
        """
        monkeypatch.delenv(PIPELEX_HOME_ENV_KEY, raising=False)
        fake_home = tmp_path / "home"
        fake_home.mkdir()
        project_root = tmp_path / "project"
        (project_root / ".git").mkdir(parents=True)
        stale_file = project_root / ".pipelex" / "pipelex.toml"
        stale_file.parent.mkdir()
        stale_file.write_text(
            '[run]\nexecution = "hosted"\n\n'
            "[interpreter.pipeline_execution.graph.data_inclusion]\nstuff_text_content = true\nstuff_html_content = true\n",
            encoding="utf-8",
        )
        mocker.patch.object(Path, "home", return_value=fake_home)
        mocker.patch.object(Path, "cwd", return_value=project_root)
        mocker.patch(f"{EXECUTION_MODULE}.get_optional_config", return_value=None)
        config_manager.take_stale_configuration_warning()
        failure_output = io.StringIO()
        mocker.patch(f"{RUN_HOSTED_MODULE}.get_error_console", return_value=Console(file=failure_output, width=250))

        with caplog.at_level(logging.DEBUG):
            run_bundle_cmd(path=str(bundle_dir), output_dir=str(tmp_path / "results"), no_pretty_print=True)

        run_hosted.assert_awaited_once()
        reported = failure_output.getvalue()
        assert reported.count(str(stale_file)) == 1, reported
        assert "out of date and was migrated in memory only" in reported
        assert "Run pipelex migrate to update it" in reported
        assert [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING or record.exc_info] == []
        assert config_manager.take_stale_configuration_warning() is None, "the run took the warning it printed"

    def test_a_hosted_run_prints_no_deck_notice_and_a_local_run_does(self, mocker: MockerFixture, run_hosted: AsyncMock, tmp_path: Path) -> None:
        """The deck notice is about this machine's inference, which a hosted run never boots."""
        mocker.patch(f"{ROOT_CLI_MODULE}.check_readiness")
        root_notice = mocker.patch(f"{ROOT_CLI_MODULE}.warn_if_deck_stale")
        run_notice = mocker.patch(f"{RUN_CORE_MODULE}.warn_if_deck_stale")
        mocker.patch(f"{RUN_CORE_MODULE}.make_pipelex_for_cli", side_effect=typer.Exit(3))

        hosted = CliRunner().invoke(
            pipelex_app,
            ["--no-logo", "run", "method", TEXT_STATS_REF, "--hosted", "--inputs", '{"text": "x"}', "-o", str(tmp_path), "--no-pretty-print"],
        )
        assert hosted.exit_code == 0, hosted.output
        run_hosted.assert_awaited_once()
        root_notice.assert_not_called()
        run_notice.assert_not_called()

        local = CliRunner().invoke(pipelex_app, ["--no-logo", "run", "pipe", "summarize", "--local", "-L", str(tmp_path)])
        assert local.exit_code == 3, local.output
        run_notice.assert_called_once()
        root_notice.assert_not_called()

    def test_every_other_command_still_prints_the_deck_notice(self, mocker: MockerFixture) -> None:
        mocker.patch(f"{ROOT_CLI_MODULE}.check_readiness")
        root_notice = mocker.patch(f"{ROOT_CLI_MODULE}.warn_if_deck_stale")

        CliRunner().invoke(pipelex_app, ["--no-logo", "validate", "--help"])

        root_notice.assert_called_once()
