from pathlib import Path
from typing import Any

import pytest
from pytest_mock import MockerFixture

from pipelex.config import get_config
from pipelex.interpreter_hub import get_current_library_id_or_none, get_pipeline_manager
from pipelex.pipeline import ordered_run_setup as ordered_run_setup_module
from pipelex.pipeline.exceptions import MethodEntryError, PipelineManagerAlreadyExistsError, ValidateBundleError
from pipelex.pipeline.ordered_run_setup import ordered_run_setup, running_runtime_version
from pipelex.pipeline.pipe_run_order import OrderedMethod, PipeRunOrder
from pipelex.pipeline.pipeline_run_setup import make_pipe_run_order
from pipelex.system.caller_identity import CallerIdentity, get_current_caller_identity
from pipelex.system.exceptions import RunParameterError
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.storage_scope import LOCAL_STORAGE_SCOPE

_DOMAIN = "ordered_run"
_MTHDS = f"""
domain = "{_DOMAIN}"
description = "Minimal bundle for ordered run setups"
main_pipe = "echo_topic"

[concept.Topic]
description = "A topic"

[concept.Topic.structure]
name = {{ type = "text", description = "Topic name" }}

[pipe.echo_topic]
type = "PipeLLM"
description = "Pipe the ordered run starts at"
inputs = {{ subject = "Text" }}
output = "Topic"
prompt = "Echo the $subject as a topic"
"""
_BROKEN_MTHDS = 'domain = "broken"\n\n[pipe.oops\ntype = "PipeCompose"\n'
_NO_ENTRY_MTHDS = _MTHDS.replace('main_pipe = "echo_topic"\n', "")


def _order(
    *,
    run_id: str,
    pipe_code: str | None,
    validated_runtime_version: str | None,
    max_declared_item_count: int | None = None,
    max_loop_turns: int | None = None,
) -> PipeRunOrder:
    return make_pipe_run_order(
        pipeline_run_id=run_id,
        pipe_code=pipe_code,
        inputs={"subject": "ordered runs"},
        output_name=None,
        output_multiplicity=None,
        dynamic_output_concept_ref=None,
        pipe_run_mode=PipeRunMode.DRY,
        user_id="ordered-user",
        storage_scope="ordered-scope",
        read_scope=None,
        extras={"org_id": "org_ordered"},
        method_id=None,
        method_address=None,
        capture_pipe_codes=None,
        max_declared_item_count=max_declared_item_count,
        template_bindings=None,
        request_id="req-ordered-1",
        validated_runtime_version=validated_runtime_version,
        max_loop_turns=max_loop_turns,
    )


def _written_method(*, directory: Path, mthds: str, extra_files: dict[str, str] | None = None) -> OrderedMethod:
    directory.mkdir()
    (directory / "method.mthds").write_text(mthds)
    for name, text in (extra_files or {}).items():
        (directory / name).write_text(text)
    return OrderedMethod(method_dir=directory)


def _refusal_text(error: Exception) -> str:
    """Everything a refusal tells its caller: its message and its validation items."""
    if isinstance(error, ValidateBundleError):
        return f"{error} {error.validation_error_items()}"
    return str(error)


@pytest.mark.asyncio(loop_scope="class")
class TestOrderedRunSetup:
    @pytest.mark.parametrize(
        ("topic", "is_stamped", "pipe_code"),
        [
            ("stamped, entry pipe selected", True, None),
            ("unstamped, pipe named", False, "echo_topic"),
        ],
    )
    async def test_a_written_tree_is_set_up_on_the_worker(
        self, mocker: MockerFixture, tmp_path: Path, topic: str, is_stamped: bool, pipe_code: str | None
    ) -> None:
        """The worker loads the method, selects its entry pipe when none is named, and validates it only when no stamp vouches for it."""
        validate_spy = mocker.spy(ordered_run_setup_module, "validate_bundles_in_process")
        run_id = f"ordered-tree-{is_stamped}"
        order = _order(run_id=run_id, pipe_code=pipe_code, validated_runtime_version=running_runtime_version() if is_stamped else None)

        async with ordered_run_setup(order=order, method=_written_method(directory=tmp_path / "method", mthds=_MTHDS)) as pipe_job:
            assert pipe_job.pipe.code == "echo_topic", topic
            assert pipe_job.pipe.domain_code == _DOMAIN
            run_metadata = pipe_job.job_metadata.run_metadata
            assert run_metadata.pipeline_run_id == run_id
            assert run_metadata.user_id == "ordered-user"
            assert run_metadata.storage_scope == "ordered-scope"
            assert run_metadata.request_id == "req-ordered-1"
            assert run_metadata.extras == {"org_id": "org_ordered"}
            assert pipe_job.pipe_run_params.run_mode.is_dry
            assert pipe_job.library_crate is not None
            assert get_pipeline_manager().get_optional_pipeline(user_id="ordered-user", pipeline_run_id=run_id) is not None

        assert validate_spy.call_count == (0 if is_stamped else 1)
        # The setup is released with the body: the run id is free and no library is left current.
        assert get_pipeline_manager().get_optional_pipeline(user_id="ordered-user", pipeline_run_id=run_id) is None
        assert get_current_library_id_or_none() is None

    async def test_the_steps_before_the_load_work_for_the_run_s_caller(self, mocker: MockerFixture, tmp_path: Path) -> None:
        """The requirements check and the entry pipe's selection read the order's caller as the ambient one, and the body reads none."""
        callers: list[CallerIdentity | None] = []

        def record_caller(*_args: Any, **_kwargs: Any) -> Any:
            callers.append(get_current_caller_identity())
            return mocker.DEFAULT

        for function_name in ("ensure_served_method_requirements_met", "_select_tree_entry_pipe"):
            original = getattr(ordered_run_setup_module, function_name)
            mocker.patch.object(ordered_run_setup_module, function_name, wraps=original, side_effect=record_caller)
        order = _order(run_id="ordered-caller", pipe_code=None, validated_runtime_version=running_runtime_version())

        async with ordered_run_setup(order=order, method=_written_method(directory=tmp_path / "method", mthds=_MTHDS)):
            assert get_current_caller_identity() is None

        order_caller = CallerIdentity(user_id="ordered-user", extras={"org_id": "org_ordered"})
        assert callers == [order_caller, order_caller]

    async def test_content_strings_are_set_up_at_their_main_pipe(self, mocker: MockerFixture) -> None:
        """Bundles sent as content strings load as sent, the run starting at the main_pipe they declare."""
        validate_spy = mocker.spy(ordered_run_setup_module, "validate_bundles_in_process")
        order = _order(run_id="ordered-contents", pipe_code=None, validated_runtime_version="0.0.0-another-runtime")

        async with ordered_run_setup(order=order, method=OrderedMethod(mthds_contents=[_MTHDS])) as pipe_job:
            assert pipe_job.pipe.code == "echo_topic"

        # A stamp written by another runtime vouches for nothing here: the method was validated first.
        assert validate_spy.call_count == 1

    async def test_the_run_s_own_loop_turn_limit_reaches_its_pipe_runs(self) -> None:
        """A limit on a loop's turns the host states for a run travels on the order to the run's parameters; none keeps the deployment's."""
        order = _order(run_id="ordered-loop-turns", pipe_code=None, validated_runtime_version=None, max_loop_turns=4)
        assert order.max_loop_turns == 4
        async with ordered_run_setup(order=order, method=OrderedMethod(mthds_contents=[_MTHDS])) as pipe_job:
            assert pipe_job.pipe_run_params.max_loop_turns == 4

        default_order = _order(run_id="ordered-default-loop-turns", pipe_code=None, validated_runtime_version=None)
        async with ordered_run_setup(order=default_order, method=OrderedMethod(mthds_contents=[_MTHDS])) as pipe_job:
            assert pipe_job.pipe_run_params.max_loop_turns == get_config().interpreter.pipe_run.max_loop_turns

        with pytest.raises(RunParameterError, match="loop's turns"):
            _order(run_id="ordered-zero-loop-turns", pipe_code=None, validated_runtime_version=None, max_loop_turns=0)

    async def test_the_validation_is_held_to_the_run_s_own_limits(self, mocker: MockerFixture, tmp_path: Path) -> None:
        """An unstamped method is validated as `/validate` judges it, under the run's own maximum declared item count and request id."""
        validate_spy = mocker.spy(ordered_run_setup_module, "validate_bundles_in_process")
        order = _order(run_id="ordered-limits", pipe_code="echo_topic", validated_runtime_version=None, max_declared_item_count=7)

        async with ordered_run_setup(order=order, method=_written_method(directory=tmp_path / "method", mthds=_MTHDS)) as pipe_job:
            assert pipe_job.job_metadata.run_metadata.max_declared_item_count == 7

        assert validate_spy.call_count == 1
        assert validate_spy.call_args.kwargs["max_declared_item_count"] == 7
        assert validate_spy.call_args.kwargs["request_id"] == "req-ordered-1"

    @pytest.mark.parametrize(
        ("topic", "is_stamped"),
        [
            ("refused by its validation", False),
            ("refused by its load", True),
        ],
    )
    async def test_a_method_that_does_not_load_fails_with_the_invalid_verdict(self, tmp_path: Path, topic: str, is_stamped: bool) -> None:
        """A broken method fails the run with the typed verdict the start answered while it loaded the method, and leaves nothing behind."""
        run_id = f"ordered-broken-{is_stamped}"
        order = _order(run_id=run_id, pipe_code="oops", validated_runtime_version=running_runtime_version() if is_stamped else None)

        with pytest.raises(ValidateBundleError) as exc_info:
            async with ordered_run_setup(order=order, method=_written_method(directory=tmp_path / "broken", mthds=_BROKEN_MTHDS)):
                pytest.fail("a broken method yields no job")

        assert exc_info.value.validation_error_items(), topic
        assert get_pipeline_manager().get_optional_pipeline(user_id="ordered-user", pipeline_run_id=run_id) is None
        assert get_current_library_id_or_none() is None

    async def test_the_order_refuses_what_the_setup_refuses_before_anything_loads(self) -> None:
        """A start refuses a malformed run id, or a read scope beside the local sentinel, with the setup's own error."""
        with pytest.raises(RunParameterError):
            _order(run_id="not a valid id", pipe_code=None, validated_runtime_version=None)
        with pytest.raises(RunParameterError):
            make_pipe_run_order(
                pipeline_run_id=None,
                pipe_code=None,
                inputs=None,
                output_name=None,
                output_multiplicity=None,
                dynamic_output_concept_ref=None,
                pipe_run_mode=None,
                user_id="ordered-user",
                storage_scope=LOCAL_STORAGE_SCOPE,
                read_scope="org_ordered",
                extras=None,
                method_id=None,
                method_address=None,
                capture_pipe_codes=None,
                max_declared_item_count=None,
                template_bindings=None,
                request_id=None,
                validated_runtime_version=None,
            )
        with pytest.raises(ValueError, match="exactly one of them"):
            OrderedMethod()
        with pytest.raises(ValueError, match="at least one bundle"):
            OrderedMethod(mthds_contents=[])

    async def test_the_order_refuses_a_run_id_in_flight_here(self) -> None:
        """A run id the same caller's run in flight in this process holds is refused as the setup refuses it."""
        get_pipeline_manager().add_new_pipeline(pipe_code=None, user_id="ordered-user", pipeline_run_id="ordered-in-flight")
        try:
            with pytest.raises(PipelineManagerAlreadyExistsError):
                _order(run_id="ordered-in-flight", pipe_code=None, validated_runtime_version=None)
        finally:
            get_pipeline_manager().remove_pipeline(user_id="ordered-user", pipeline_run_id="ordered-in-flight")

    @pytest.mark.parametrize(
        ("topic", "mthds", "is_stamped", "error_type"),
        [
            ("a method with no entry pipe", _NO_ENTRY_MTHDS, False, MethodEntryError),
            ("a stamped bundle that does not parse", _BROKEN_MTHDS, True, ValidateBundleError),
        ],
    )
    async def test_the_entry_s_refusal_names_no_path_on_the_worker(
        self, tmp_path: Path, topic: str, mthds: str, is_stamped: bool, error_type: type[Exception]
    ) -> None:
        """The worker selects the entry of a caller's method naming it as the request did, never by its folder on the worker."""
        order = _order(run_id="ordered-no-entry", pipe_code=None, validated_runtime_version=running_runtime_version() if is_stamped else None)

        with pytest.raises(error_type) as exc_info:
            async with ordered_run_setup(order=order, method=_written_method(directory=tmp_path / "method", mthds=mthds)):
                pytest.fail("a method with no entry yields no job")

        assert str(tmp_path) not in _refusal_text(exc_info.value), topic
        assert get_current_library_id_or_none() is None

    async def test_a_requirements_refusal_names_no_path_on_the_worker(self, tmp_path: Path) -> None:
        """A written tree whose requirements.txt holds a line the standard refuses is refused before it loads, naming no path on the worker."""
        order = _order(run_id="ordered-requirements", pipe_code="echo_topic", validated_runtime_version=None)
        method = _written_method(
            directory=tmp_path / "method",
            mthds=_MTHDS,
            extra_files={"helper.py": "VALUE = 1\n", "requirements.txt": "pipelex-no-such-package-anywhere==9.9.9\n"},
        )

        with pytest.raises(ValidateBundleError) as exc_info:
            async with ordered_run_setup(order=order, method=method):
                pytest.fail("a method whose requirements are not met yields no job")

        assert str(tmp_path) not in _refusal_text(exc_info.value)
        assert get_pipeline_manager().get_optional_pipeline(user_id="ordered-user", pipeline_run_id="ordered-requirements") is None
