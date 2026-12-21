from pathlib import Path

import pytest
from pytest_mock import MockerFixture

from pipelex.interpreter_hub import get_current_library_id_or_none, get_pipeline_manager
from pipelex.pipeline import ordered_run_setup as ordered_run_setup_module
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.ordered_run_setup import ordered_run_setup, running_runtime_version
from pipelex.pipeline.pipe_run_order import OrderedMethod, PipeRunOrder
from pipelex.pipeline.pipeline_run_setup import make_pipe_run_order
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


def _order(*, run_id: str, pipe_code: str | None, validated_runtime_version: str | None, max_declared_item_count: int | None = None) -> PipeRunOrder:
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
    )


def _written_method(*, directory: Path, mthds: str) -> OrderedMethod:
    directory.mkdir()
    (directory / "method.mthds").write_text(mthds)
    return OrderedMethod(method_dir=directory)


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

    async def test_content_strings_are_set_up_at_their_main_pipe(self, mocker: MockerFixture) -> None:
        """Bundles sent as content strings load as sent, the run starting at the main_pipe they declare."""
        validate_spy = mocker.spy(ordered_run_setup_module, "validate_bundles_in_process")
        order = _order(run_id="ordered-contents", pipe_code=None, validated_runtime_version="0.0.0-another-runtime")

        async with ordered_run_setup(order=order, method=OrderedMethod(mthds_contents=[_MTHDS])) as pipe_job:
            assert pipe_job.pipe.code == "echo_topic"

        # A stamp written by another runtime vouches for nothing here: the method was validated first.
        assert validate_spy.call_count == 1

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
