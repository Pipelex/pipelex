"""The run-scoped state `PipelexKernel` holds, and what each step inherits from it.

`test_usage_parity.py` measures the end of this chain — that a kernel run's usage records match an
interpreter run's. These pin the links, because a parity failure there says "no events" without
saying which link dropped: the run-level metadata, the per-step copy, or the run mode.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

import pytest
from pydantic import ValidationError

from pipelex.cogt.llm.llm_generation import LLMTextGeneration
from pipelex.cogt.llm.llm_prompt_trace import LLMPromptTrace
from pipelex.cogt.llm.llm_setting import LLMSetting
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.exceptions import StuffContentTypeError
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.kernel.exceptions import TraceContextRunModeError
from pipelex.kernel.memory_ops import (
    extract_main_content,
    extract_main_content_as_list,
    extract_named_content,
    extract_named_content_as_list,
    store_result,
)
from pipelex.kernel.pipelex_kernel import PipelexKernel
from pipelex.system.data_inclusion_config import DataInclusionConfig
from pipelex.system.exceptions import RunParameterError
from pipelex.system.execution_chain import make_direct_chain
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.trace_context import TraceContext
from pipelex.tools.log.log_context import LogContext, get_log_context

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

_GRAPH_ID = "kernel-run-state"


def _trace_context(*, run_mode: PipeRunMode = PipeRunMode.DRY) -> TraceContext:
    return TraceContext(
        graph_id=_GRAPH_ID,
        data_inclusion=DataInclusionConfig(
            stuff_json_content=False,
            error_stack_traces=False,
            pipe_and_concept_registry=False,
        ),
        emit_graph_events=False,
        emit_usage_events=True,
        run_mode=run_mode,
        chain=make_direct_chain(),
    )


class TestPipelexKernelRunState:
    def test_a_supplied_trace_context_becomes_the_runs_identity(self) -> None:
        """Passing a context adopts its graph_id as the run id — the two are one identity.

        Letting them diverge would scatter a single run's usage events across two ids: the
        registered-context emit path stamps the event log's, the runner fallback stamps the
        metadata's, so a read-back keyed on either would silently miss the other's.
        """
        trace_context = _trace_context()

        kernel = PipelexKernel.make(
            storage_scope="test/scope", read_scope=None, run_mode=PipeRunMode.DRY, user_id="test-user", trace_context=trace_context
        )

        assert kernel.job_metadata.run_metadata.pipeline_run_id == _GRAPH_ID
        assert kernel.job_metadata.trace_context == trace_context

    def test_without_a_trace_context_the_run_mints_its_own_id_and_traces_nothing(self) -> None:
        """The default stays what it was: a fresh run id, and no context for the leaf to emit against."""
        first = PipelexKernel.make(storage_scope="test/scope", read_scope=None, run_mode=PipeRunMode.DRY, user_id="test-user")
        second = PipelexKernel.make(storage_scope="test/scope", read_scope=None, run_mode=PipeRunMode.DRY, user_id="test-user")

        assert first.job_metadata.trace_context is None
        assert first.job_metadata.run_metadata.pipeline_run_id != second.job_metadata.run_metadata.pipeline_run_id

    def test_a_request_id_rides_the_run_metadata(self) -> None:
        """The field a hosted deployment filters its logs on, carried like `user_id` and `storage_scope`."""
        kernel = PipelexKernel.make(
            storage_scope="test/scope", read_scope=None, run_mode=PipeRunMode.DRY, user_id="test-user", request_id="req-kernel"
        )

        assert kernel.job_metadata.run_metadata.request_id == "req-kernel"
        assert kernel.make_step_metadata().run_metadata.request_id == "req-kernel"

    def test_a_malformed_request_id_is_refused_by_the_run_metadata(self) -> None:
        """The validation is `RunMetadata`'s own, so `make` refuses exactly what the pipeline entry points refuse."""
        with pytest.raises(ValidationError):
            PipelexKernel.make(storage_scope="test/scope", read_scope=None, run_mode=PipeRunMode.DRY, user_id="test-user", request_id="forged\nline")

    def test_a_supplied_pipeline_run_id_becomes_the_runs_identity(self) -> None:
        """A host inside a replay-based executor mints the id from its own replay-safe source and hands it over."""
        kernel = PipelexKernel.make(
            storage_scope="test/scope", read_scope=None, run_mode=PipeRunMode.DRY, user_id="test-user", pipeline_run_id="plr-host"
        )

        assert kernel.job_metadata.run_metadata.pipeline_run_id == "plr-host"
        assert kernel.job_metadata.trace_context is None

    def test_a_trace_context_and_an_equal_pipeline_run_id_are_one_identity(self) -> None:
        kernel = PipelexKernel.make(
            storage_scope="test/scope",
            read_scope=None,
            run_mode=PipeRunMode.DRY,
            user_id="test-user",
            trace_context=_trace_context(),
            pipeline_run_id=_GRAPH_ID,
        )

        assert kernel.job_metadata.run_metadata.pipeline_run_id == _GRAPH_ID

    def test_a_trace_context_and_a_different_pipeline_run_id_are_refused(self) -> None:
        """Neither silently wins: letting the two diverge would scatter the run's usage events across two ids."""
        with pytest.raises(ValueError, match="plr-elsewhere"):
            PipelexKernel.make(
                storage_scope="test/scope",
                read_scope=None,
                run_mode=PipeRunMode.DRY,
                user_id="test-user",
                trace_context=_trace_context(),
                pipeline_run_id="plr-elsewhere",
            )

    @pytest.mark.parametrize(
        ("is_dry_run_forced", "requested_run_mode", "context_run_mode"),
        [
            (True, PipeRunMode.LIVE, PipeRunMode.LIVE),
            (False, PipeRunMode.DRY, PipeRunMode.LIVE),
            (False, PipeRunMode.LIVE, PipeRunMode.DRY),
        ],
        ids=["keyless_boot_forces_the_live_request_dry", "dry_request_live_context", "live_request_dry_context"],
    )
    def test_a_trace_context_stating_another_mode_than_the_run_takes_is_refused(
        self, mocker: MockerFixture, is_dry_run_forced: bool, requested_run_mode: PipeRunMode, context_run_mode: PipeRunMode
    ) -> None:
        """Every usage event states the context's mode, so a context saying live for a run whose steps run dry is refused.

        The keyless arm is the one a caller cannot see in its own arguments: it requests a live run and opens a live
        trace, and the boot runs the steps dry.
        """
        mocker.patch("pipelex.runtime_hub.is_dry_run_forced", return_value=is_dry_run_forced)

        with pytest.raises(TraceContextRunModeError, match="trace context stating a"):
            PipelexKernel.make(
                storage_scope="test/scope",
                read_scope=None,
                run_mode=requested_run_mode,
                user_id="test-user",
                trace_context=_trace_context(run_mode=context_run_mode),
            )

    def test_on_a_keyless_boot_a_dry_trace_context_carries_a_live_request(self, mocker: MockerFixture) -> None:
        """A caller that opens its trace with the mode the boot gives the run gets a dry run whose every step states dry."""
        mocker.patch("pipelex.runtime_hub.is_dry_run_forced", return_value=True)

        kernel = PipelexKernel.make(
            storage_scope="test/scope",
            read_scope=None,
            run_mode=PipeRunMode.LIVE,
            user_id="test-user",
            trace_context=_trace_context(run_mode=PipeRunMode.DRY),
        )

        assert kernel.cogt_run_params.run_mode.is_dry
        step_trace_context = kernel.make_step_metadata().trace_context
        assert step_trace_context is not None
        assert step_trace_context.run_mode.is_dry

    @pytest.mark.parametrize("bad_run_id", ["", "run/7", "run.7", "run 7", "x" * 129, "untitled", "dry_run_untitled"])
    def test_a_pipeline_run_id_outside_the_rule_is_refused(self, bad_run_id: str) -> None:
        """The kernel refuses what `execute` refuses, through the one validator; an empty id is a caller's bug, and
        minting one in its place would hide it from a replaying host.
        """
        with pytest.raises(RunParameterError, match="Invalid pipeline_run_id"):
            PipelexKernel.make(storage_scope="test/scope", read_scope=None, run_mode=PipeRunMode.DRY, user_id="test-user", pipeline_run_id=bad_run_id)

    @pytest.mark.parametrize("bad_graph_id", ["", "wf:run/1.x", "x" * 129, "untitled", "dry_run_untitled"])
    def test_a_trace_context_graph_id_outside_the_rule_is_refused(self, bad_graph_id: str) -> None:
        """The graph id becomes the run id, so it is held to the same rule and refused with the same error."""
        trace_context = _trace_context().model_copy(update={"graph_id": bad_graph_id})
        with pytest.raises(RunParameterError, match="Invalid pipeline_run_id"):
            PipelexKernel.make(
                storage_scope="test/scope", read_scope=None, run_mode=PipeRunMode.DRY, user_id="test-user", trace_context=trace_context
            )

    def test_with_neither_the_run_id_is_a_fresh_uuid4(self) -> None:
        kernel = PipelexKernel.make(storage_scope="test/scope", read_scope=None, run_mode=PipeRunMode.DRY, user_id="test-user")

        assert UUID(kernel.job_metadata.run_metadata.pipeline_run_id).version == 4

    def test_the_run_level_log_context_binds_the_run_and_no_step(self) -> None:
        """The host's binding: the run's two identifiers, and no `pipe_run_id`, which each step binds for itself."""
        kernel = PipelexKernel.make(
            storage_scope="test/scope",
            read_scope=None,
            run_mode=PipeRunMode.DRY,
            user_id="test-user",
            request_id="req-kernel",
            pipeline_run_id="plr-kernel",
        )

        assert get_log_context() is None
        with kernel.log_context() as bound:
            assert bound == LogContext(request_id="req-kernel", pipeline_run_id="plr-kernel")
            assert get_log_context() == bound
        assert get_log_context() is None

    @pytest.mark.asyncio
    async def test_a_facade_call_inside_the_run_level_binding_binds_its_step_over_it(self, mocker: MockerFixture) -> None:
        """The two layers together, as a host uses them: the run bound by the host, the step by the kernel."""
        seen: list[LogContext | None] = []

        async def make_llm_text(**kwargs: object) -> LLMTextGeneration:  # ruff: ignore[unused-function-argument, unused-async]
            seen.append(get_log_context())
            return LLMTextGeneration(
                text_content=TextContent(text="generated text"), rendered_prompt=LLMPromptTrace(user_text="rendered by the leaf")
            )

        content_generator = mocker.MagicMock()
        content_generator.make_llm_text = make_llm_text
        mocker.patch("pipelex.kernel.llm_ops.get_content_generator", return_value=content_generator)
        step_ids = iter(["step-0"])
        kernel = PipelexKernel.make(
            storage_scope="test/scope",
            read_scope=None,
            run_mode=PipeRunMode.DRY,
            user_id="test-user",
            request_id="req-kernel",
            pipeline_run_id="plr-kernel",
            step_id_source=lambda: next(step_ids),
        )

        with kernel.log_context():
            await kernel.llm_text(
                memory=WorkingMemoryFactory.make_empty(),
                model=LLMSetting(model="kernel-run-state-model", temperature=0.5),
                user="Say something.",
                result="reply",
            )
            assert get_log_context() == LogContext(request_id="req-kernel", pipeline_run_id="plr-kernel")

        assert seen == [LogContext(request_id="req-kernel", pipeline_run_id="plr-kernel", pipe_run_id="step-0")]

    def test_each_step_inherits_the_trace_context_and_carries_its_own_run_id(self) -> None:
        """The per-step copy: same trace context (so every step attributes to it), distinct pipe_run_id."""
        kernel = PipelexKernel.make(
            storage_scope="test/scope", read_scope=None, run_mode=PipeRunMode.DRY, user_id="test-user", trace_context=_trace_context()
        )

        first_step = kernel.make_step_metadata()
        second_step = kernel.make_step_metadata()

        assert first_step.trace_context == kernel.job_metadata.trace_context
        assert second_step.trace_context == kernel.job_metadata.trace_context
        assert first_step.run_metadata.pipeline_run_id == second_step.run_metadata.pipeline_run_id == _GRAPH_ID
        assert first_step.pipe_run_id != second_step.pipe_run_id
        # Computed fresh per step by whoever opens the span, and a kernel call opens none.
        assert first_step.otel_context is None

    def test_each_step_of_a_dry_run_has_a_place_of_its_own_the_same_on_a_replay(self) -> None:
        """Two steps giving the same class get different mocks, and a host replaying its calls gets the same ones."""

        def places(*, run_mode: PipeRunMode) -> list[tuple[str, ...]]:
            kernel = PipelexKernel.make(storage_scope="test/scope", read_scope=None, run_mode=run_mode, user_id="test-user")
            return [kernel.make_step_metadata().dry_run_place for _ in range(3)]

        assert len(set(places(run_mode=PipeRunMode.DRY))) == 3
        assert places(run_mode=PipeRunMode.DRY) == places(run_mode=PipeRunMode.DRY)

    def test_a_step_names_the_pipe_it_is_running_when_told_which(self) -> None:
        """The kernel tier's half of what the interpreter already does in `pipe_abstract`.

        Anything that attributes work by `pipe_code` — log correlation, usage accounting, the
        per-step labelling a distributed backend derives — sees an anonymous step without this.
        """
        kernel = PipelexKernel.make(storage_scope="test/scope", read_scope=None, run_mode=PipeRunMode.DRY, user_id="test-user")

        assert kernel.make_step_metadata(pipe_code="answer_question").pipe_code == "answer_question"

    def test_an_unnamed_step_does_not_erase_the_runs_own_pipe_code(self) -> None:
        """The erasure trap: `copy_with_update` applies whatever it is handed, `None` included.

        Passing `pipe_code=None` through unconditionally would turn an optional enrichment into a
        silent wipe of the run-level value for every caller that never asked for the feature. The
        key must be omitted, not passed as None — so this constructs a run that HAS a run-level
        `pipe_code`, which no caller in the tree does today.
        """
        kernel = PipelexKernel.make(storage_scope="test/scope", read_scope=None, run_mode=PipeRunMode.DRY, user_id="test-user")
        kernel.job_metadata.pipe_code = "set_at_run_level"

        assert kernel.make_step_metadata().pipe_code == "set_at_run_level"

    def test_the_step_id_source_is_injectable_and_defaults_to_uuid(self) -> None:
        """A workflow-hosted kernel must be able to supply a replay-safe id source.

        The kernel cannot import `temporalio` — that is the whole point of the tier — so the
        replay-safe source arrives from outside. ⚠ Measured 2026-08-07: `uuid4()` in workflow code
        does NOT currently raise on replay (see `kernel-step-identity-plan.md`), so this closes a
        latent trap rather than a live defect; Phase 3's usage wiring is the consumer that would
        first observe the drift.
        """
        minted: list[str] = []

        def _source() -> str:
            minted.append(f"step-{len(minted)}")
            return minted[-1]

        kernel = PipelexKernel.make(
            storage_scope="test/scope", read_scope=None, run_mode=PipeRunMode.DRY, user_id="test-user", step_id_source=_source
        )

        assert kernel.make_step_metadata().pipe_run_id == "step-0"
        assert kernel.make_step_metadata().pipe_run_id == "step-1"

        default_kernel = PipelexKernel.make(storage_scope="test/scope", read_scope=None, run_mode=PipeRunMode.DRY, user_id="test-user")
        first_default = default_kernel.make_step_metadata().pipe_run_id
        assert first_default is not None
        assert UUID(first_default).version == 4
        assert first_default != default_kernel.make_step_metadata().pipe_run_id

    def test_mock_usage_rides_the_execution_mode_contract(self) -> None:
        """The DRY sub-flag lands on the carrier every cogt leaf reads off its assignment."""
        kernel = PipelexKernel.make(storage_scope="test/scope", read_scope=None, run_mode=PipeRunMode.DRY, user_id="test-user", is_mock_usage=True)

        assert kernel.cogt_run_params.run_mode.is_dry
        assert kernel.cogt_run_params.is_mock_usage

    def test_the_memory_boundary_reads_back_what_was_written(self) -> None:
        """`store_result` writes the main stuff; both extraction helpers read it typed."""
        concept = ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.TEXT)
        memory = store_result(
            memory=WorkingMemoryFactory.make_empty(),
            concept=concept,
            content=TextContent(text="written by the kernel"),
            result_name="written",
        )

        assert extract_main_content(memory=memory, content_type=TextContent).text == "written by the kernel"
        assert extract_named_content(memory=memory, name="written", content_type=TextContent).text == "written by the kernel"

    def test_the_memory_boundary_reads_back_a_multiple_output_result_typed(self) -> None:
        """The list reads narrow a `ListContent` down to its items, which the single-content reads cannot.

        That is the whole reason they exist: a multiple-output kernel call stores one `ListContent`, and
        asking for the bare item class raises rather than unwrapping it.
        """
        concept = ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.TEXT)
        memory = store_result(
            memory=WorkingMemoryFactory.make_empty(),
            concept=concept,
            content=ListContent(items=[TextContent(text="first"), TextContent(text="second")]),
            result_name="written",
        )

        for extracted in (
            extract_main_content_as_list(memory=memory, item_type=TextContent),
            extract_named_content_as_list(memory=memory, name="written", item_type=TextContent),
        ):
            assert [item.text for item in extracted.items] == ["first", "second"]

        with pytest.raises(StuffContentTypeError):
            extract_main_content(memory=memory, content_type=TextContent)
