"""The kernel façade: per-run state, so a caller does not thread it through every call.

The semantics live in the module-level ops functions beside this one; the interpreter's operator
classes call those directly, because they already hold everything the façade would supply. This
class exists for the *other* caller — the programmatic one, embedding the kernel — and it holds
only run-scoped identity plus the one seam that identity needs:

- ``job_metadata`` — the **run-level** metadata. It is not what a step runs under: each call mints
  a per-step copy via :meth:`make_step_metadata`, mirroring the interpreter's pass-down-a-modified-copy
  pattern, so trace and usage attribution stay per-step.
- ``cogt_run_params`` — the execution-mode contract (``run_mode``, ``is_mock_usage``) every cogt
  leaf reads off the assignment it is handed.
- ``step_id_source`` — where a step's ``pipe_run_id`` comes from, defaulting to ``uuid4``. A caller
  hosting the kernel inside a replay-based executor injects a replay-safe source; see
  :meth:`make`. It is a seam, not state — the kernel never inspects what it returns.
- how many steps a dry run has made, which gives each step's mocks a place of their own.

What it deliberately does **not** hold is anything derived from config or the model deck — resolved
LLM settings, prompting style. Those are computed per call and never cached here, exactly as
``pipe_llm.py`` derives them per run today: cached derived state is hidden shared state, it makes a
later config or deck change invisible to a live kernel, and it breaks per-call variation.

**Who owns the usage/trace lifecycle for a kernel-driven run: the caller, not the kernel.** The
interpreter's run machinery opens a graph tracer, builds the event log, registers it on the report
delegate and closes all three in a ``finally`` — because it has a run boundary to hang that on. A
kernel call has no such boundary: it is one step, and a caller may make one or a thousand. So the
kernel takes a ``TraceContext`` as an argument and does exactly one thing with it — stamp it onto
every step's :class:`JobMetadata`, which is what the cogt leaf reads to decide whether and where to
emit a usage event. Opening the event log, registering it (``get_report_delegate().set_event_log``),
reading the events back and clearing the registration stay the caller's, and they are the whole of
what stands between a kernel run and the interpreter's cost reporting. ``pipelex/tracing/`` holds
both halves a caller needs (``make_event_log``, ``UsageAggregator``) and is kernel-layer, so none of
this costs the boot contract. See ``docs/under-the-hood/pipelex-kernel.md``.

**The log context splits the same way.** Each kernel function that takes a ``job_metadata`` binds
it for the length of its call, so a step's lines name the run and the step. The run-level binding,
which covers the lines a host emits between steps, is the caller's for the same reason as above:
the host wraps its run in :meth:`PipelexKernel.log_context`.
"""

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any, Self
from uuid import uuid4

from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.cogt.llm.llm_setting import LLMModelChoice
from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.pipes.declared_item_count import validate_requested_max_declared_item_count
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.kernel.exceptions import TraceContextRunModeError
from pipelex.kernel.llm_ops import (
    resolve_llm_setting_for_object,
    resolve_llm_setting_for_text,
    run_llm_object,
    run_llm_text,
)
from pipelex.kernel.llm_prompt_content import LlmPromptContent
from pipelex.kernel.llm_results import LlmObjectResult, LlmTextResult
from pipelex.kernel.templating_style_ops import resolve_templating_style
from pipelex.runtime_hub import resolve_effective_run_mode
from pipelex.system.invocation_path import step_segment
from pipelex.system.job_metadata import JobMetadata, RunMetadata, validate_pipeline_run_id
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.trace_context import TraceContext
from pipelex.tools.log.log_context import LogContext
from pipelex.tools.templating.templating_style import TemplatingStyle


def _mint_step_id() -> str:
    """The default per-step id source: a fresh uuid4, which is what every in-process run wants."""
    return str(uuid4())


class PipelexKernel:
    """Façade over the module-level kernel ops; holds per-run state."""

    def __init__(
        self,
        *,
        job_metadata: JobMetadata,
        cogt_run_params: CogtRunParams,
        step_id_source: Callable[[], str] | None = None,
    ) -> None:
        self.job_metadata = job_metadata
        self.cogt_run_params = cogt_run_params
        self.step_id_source = step_id_source or _mint_step_id
        self._nb_dry_steps = 0

    @classmethod
    def make(
        cls,
        *,
        run_mode: PipeRunMode = PipeRunMode.LIVE,
        user_id: str,
        storage_scope: str,
        read_scope: str | None,
        request_id: str | None = None,
        pipeline_run_id: str | None = None,
        extras: dict[str, str] | None = None,
        is_mock_usage: bool = False,
        trace_context: TraceContext | None = None,
        step_id_source: Callable[[], str] | None = None,
        max_declared_item_count: int | None = None,
    ) -> Self:
        """Mint a kernel for one run: a run id, the execution-mode contract, and optional tracing.

        This is a run-params factory, so it owes the same keyless-boot contract as the pipe tier's:
        a process booted with ``needs_inference=False`` forces every run it initiates to DRY, and a
        kernel that skipped that would spend real money on the exact boot this package documents as
        its target. Applied through the shared ``resolve_effective_run_mode`` — a second copy of the
        rule at a second factory is how the two would drift. And, like the pipe tier's factory, the
        REQUESTED mode is validated before that coercion: ``is_mock_usage`` is a DRY-only sub-flag,
        so an illegal LIVE request must fail loud on every boot rather than be silently legalised by
        a keyless process forcing it to DRY.

        A ``trace_context`` must state the mode the run takes, the coerced one on a keyless boot: every
        usage event a step writes states the context's ``run_mode``, so a context saying live for a run
        whose steps run dry would stamp the whole run live. The caller opened that trace and may share it
        with writers the kernel never sees, so the kernel refuses a context stating another mode with
        ``TraceContextRunModeError``, before any step runs, rather than correct its own copy and leave
        the others disagreeing.

        ``request_id`` is the inbound request this run serves, the identifier a hosted deployment
        filters its logs on. It rides the run metadata beside ``user_id``, reaches every step's
        metadata and the log context each step binds, and is validated by ``RunMetadata`` exactly as
        on the pipeline entry points.

        ``trace_context`` is what makes cost/usage reporting reach parity with an interpreter run:
        the cogt leaf emits a usage event only when the metadata it is handed carries one. Passing it
        adopts its ``graph_id`` as this run's ``pipeline_run_id`` rather than minting a fresh id —
        the two are one identity, and letting them diverge would scatter a single run's usage events
        across two ids (the registered-context emit path stamps the event log's id, the scoped
        event log and the runner fallback stamp the metadata's), so the read-back would silently
        miss half of them.

        ``pipeline_run_id`` names the run when no trace context does. The run id is a trace
        context's ``graph_id`` when one is given, else this value, else a fresh ``uuid4``. A trace
        context and a ``pipeline_run_id`` that disagree raise ``ValueError``, since neither could
        win without splitting the run's identity; equal ones are accepted. A ``pipeline_run_id``
        or a trace context's ``graph_id`` outside the one rule of a run id
        (``validate_pipeline_run_id``: one to 128 ASCII letters, digits, ``_`` or ``-``, never
        ``untitled`` or ``dry_run_untitled``) raises ``RunParameterError``, a ``ValueError``, and
        an empty one with it, rather than silently minting an id a replaying host did not ask for.
        **A host inside a
        replay-based executor must pass one of the two**: the ``uuid4`` default takes a different
        value every time the host re-executes the code, so a replayed run would name itself
        differently from the run it replays. Such a host mints the id from its own replay-safe
        source and passes the value; unlike a step id, it is minted once per run, so a value is
        enough where ``step_id_source`` needs a callable.

        ``read_scope`` bounds what the run may read, beside ``storage_scope``, which must lie under
        it: every storage key a step reads lies under it, and no step reads the local disk. It is
        required, for the storage scope's reason — this tier is the direct programmatic entry point a
        multi-tenant host embeds, and a default here would open every key to a host that forgot it —
        and ``None`` is the explicit statement that the run is unscoped. See
        :mod:`pipelex.tools.uri.uri_read_scope`.

        ``extras`` is the opaque, host-supplied mapping of labels about this run, carried beside
        ``user_id`` and ``storage_scope``. This tier is the direct programmatic entry
        point, so a multi-tenant host embedding the kernel needs the same seam the pipeline entry
        points have — without it a kernel-minted run is permanently unlabelled and its host has no
        supported way to say otherwise. Omitting it leaves the telemetry group facet empty, which
        misattributes nothing. See :mod:`pipelex.system.run_extras`.

        ``max_declared_item_count`` is the most items one slot of the run may hold, such as the list a dry
        ``llm_object`` step builds, as the host states it for this run, the way ``pipeline_run_setup`` takes it. It is
        validated as there: a whole number from one to the deployment's
        ``[interpreter.method_limits] max_declared_item_count_ceiling``, else ``RunParameterError``. It rides the run
        metadata, where every dry leaf a step reaches reads it, in this process or a worker's activity. ``None`` keeps
        the deployment's ``max_declared_item_count``.

        ``step_id_source`` overrides where each step's ``pipe_run_id`` comes from; it defaults to a
        fresh ``uuid4``, which is what every in-process run wants. It exists for a kernel hosted
        inside a **replay-based** executor, where identifiers minted from a non-replay-safe source
        take different values each time the host re-executes the code. Such a host injects its own
        replay-safe source here; the kernel stays ignorant of it, which is the point of this tier —
        nothing about a durable backend reaches the runtime or the code it runs.
        """
        effective_run_mode = resolve_effective_run_mode(requested=run_mode, is_mock_usage=is_mock_usage)
        if trace_context is not None and trace_context.run_mode != effective_run_mode:
            msg = (
                f"PipelexKernel.make was given a trace context stating a {trace_context.run_mode} run for a run that "
                f"runs {effective_run_mode}: every event of the run would state a mode its steps do not run in. Open "
                f"the trace with run_mode={effective_run_mode}, the mode resolve_effective_run_mode gives this request "
                "on this boot; a boot without inference runs every run dry."
            )
            raise TraceContextRunModeError(msg)
        if max_declared_item_count is not None:
            max_declared_item_count = validate_requested_max_declared_item_count(value=max_declared_item_count)
        return cls(
            job_metadata=JobMetadata(
                run_metadata=RunMetadata(
                    user_id=user_id,
                    storage_scope=storage_scope,
                    read_scope=read_scope,
                    pipeline_run_id=cls._resolve_pipeline_run_id(trace_context=trace_context, pipeline_run_id=pipeline_run_id),
                    request_id=request_id,
                    extras=extras or {},
                    max_declared_item_count=max_declared_item_count,
                ),
                trace_context=trace_context,
            ),
            cogt_run_params=CogtRunParams(run_mode=effective_run_mode, is_mock_usage=is_mock_usage),
            step_id_source=step_id_source,
        )

    @classmethod
    def _resolve_pipeline_run_id(cls, *, trace_context: TraceContext | None, pipeline_run_id: str | None) -> str:
        """The run's id: the trace context's ``graph_id``, else the caller's ``pipeline_run_id``, else a fresh ``uuid4``.

        A supplied id, whether passed as ``pipeline_run_id`` or carried as a trace context's ``graph_id``, is held to the
        one rule of a run id (``validate_pipeline_run_id``), the one ``execute`` applies, so the two host seams refuse
        the same values with the same error. An empty id is refused rather than replaced by a minted one, which would
        hide the caller's bug from a replaying host.
        """
        if pipeline_run_id is not None:
            validate_pipeline_run_id(value=pipeline_run_id)
        if trace_context is None:
            return pipeline_run_id if pipeline_run_id is not None else str(uuid4())
        if pipeline_run_id is not None and pipeline_run_id != trace_context.graph_id:
            msg = (
                f"PipelexKernel.make was given a trace context for run '{trace_context.graph_id}' and a pipeline_run_id "
                f"'{pipeline_run_id}': they name one run, so they must agree. Pass one of them, or the same id twice."
            )
            raise ValueError(msg)
        return validate_pipeline_run_id(value=trace_context.graph_id)

    def log_context(self) -> AbstractContextManager[LogContext]:
        """Bind this run's ``request_id`` and ``pipeline_run_id`` onto every record emitted inside the block.

        **The host wraps its run in it**, because the kernel has no run boundary of its own to hang a
        binding on — the same reason it leaves the usage and trace lifecycle to the caller. It binds
        the run and no step: the run-level metadata carries no ``pipe_run_id``, and each kernel step
        function binds its own step's over this one for the length of the call, so a line emitted
        between two calls names the run and a line emitted during one names the step as well.
        """
        return self.job_metadata.log_context()

    def make_step_metadata(self, *, pipe_code: str | None = None) -> JobMetadata:
        """A per-step copy of the run-level metadata, carrying its own ``pipe_run_id``.

        ``otel_context`` is passed explicitly as ``None`` rather than left to inherit, which is the
        contract ``copy_with_update`` states: the field is computed fresh per step by whoever opens
        the span, and a kernel call opens none. ``trace_context`` is left to inherit, which is the
        same method's other contract and the reason usage events from every step of a kernel run
        attribute to the one context the caller supplied.

        ``pipe_code`` names the pipe this step is running, mirroring what the interpreter stamps in
        ``pipe_abstract``'s run paths. Anything that attributes work by it — log correlation, usage
        accounting, the per-step labelling a distributed backend derives from the metadata — sees an
        anonymous step without it.

        ⚠ It is **omitted from the update rather than passed as ``None``** when the caller supplies
        none. ``copy_with_update`` applies whatever it is handed, so an unconditional pass would
        overwrite a run-level ``pipe_code`` with ``None`` — turning an optional enrichment into a
        silent erasure for every caller that never asked for it.

        In a dry run the copy also names the step's place, its number among the steps of this kernel, so each step's
        mocks differ (``JobMetadata.dry_run_place``). A host that replays its calls in the same order through a new
        kernel gets the same mocks.

        **The façade's own callers below stay anonymous, and that is the honest answer rather than
        an oversight**: ``llm_text`` and ``llm_object`` are the direct-call form, where there is no
        pipe because the caller did not run one. Do not "finish the job" by inventing a name there.
        """
        updates: dict[str, Any] = {"pipe_run_id": self.step_id_source()}
        if pipe_code is not None:
            updates["pipe_code"] = pipe_code
        if self.cogt_run_params.run_mode.is_dry:
            self._nb_dry_steps += 1
            updates["dry_run_place"] = (*self.job_metadata.dry_run_place, step_segment(step_number=self._nb_dry_steps))
        return self.job_metadata.copy_with_update(otel_context=None, **updates)

    async def llm_text(
        self,
        *,
        memory: WorkingMemory,
        model: LLMModelChoice | None = None,
        user: str,
        system: str | None = None,
        concept: Concept | None = None,
        output_class: type[StuffContent] | None = None,
        templating_style: TemplatingStyle | None = None,
        result: str,
    ) -> LlmTextResult:
        """The semantics of an LLM step with a Text output.

        `user` and `system` are Jinja2 templates rendered against `memory`; the result carries the
        returned memory plus the rendered prompts and the resolved setting. Images and documents
        enter a prompt through references, which this convenience form has none of — build an
        `LlmPromptContent` and call `run_llm_text` directly for those.

        `concept`, `output_class` and `model` are optional and default to what this method used to
        hardcode — native `Text`, `TextContent`, and the deck's own choice. They are parameters
        because the op beneath takes them and the interpreter passes all three: a caller producing a
        concept that *refines* native `Text` must be able to store the declared concept and its
        generated class, or the memory it hands back differs from an interpreted run's for the same
        step and anything reading the result back raises `StuffContentTypeError`. Omitting `model`
        is the ordinary authored case, not an edge one — it defers to the deck exactly as a `$preset`
        does. `llm_object` below has taken all three from the start; this is the same convenience.

        `templating_style` is the same authoring decision a `PipeLLM` declares; omitting it takes the
        runtime default, exactly as an authored pipe that declares nothing does.
        """
        llm_setting = resolve_llm_setting_for_text(llm_choice=model)
        return await run_llm_text(
            memory=memory,
            prompt_content=LlmPromptContent.make_from_text(user=user, system=system),
            llm_setting=llm_setting,
            concept=concept or ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.TEXT),
            output_class=output_class or TextContent,
            job_metadata=self.make_step_metadata(),
            cogt_run_params=self.cogt_run_params,
            templating_style=resolve_templating_style(authored=templating_style),
            result_name=result,
        )

    async def llm_object(
        self,
        *,
        memory: WorkingMemory,
        output_class: type[StuffContent],
        concept: Concept,
        model: LLMModelChoice,
        user: str,
        system: str | None = None,
        structure_prompt: str | None = None,
        templating_style: TemplatingStyle | None = None,
        result: str,
        is_multiple_output: bool = False,
        fixed_nb_output: int | None = None,
    ) -> LlmObjectResult:
        """The semantics of an LLM step with a structured output.

        The concrete pydantic class is handed over directly — no registry lookup, and no runtime
        schema-to-class reconstruction, because the class exists. The structure prompt is derived
        from `output_class` by default; pass `structure_prompt` to override it. As with `llm_text`,
        prompts carrying image or document references go through `run_llm_object` directly.

        `templating_style` is the same authoring decision a `PipeLLM` declares; omitting it takes the
        runtime default, exactly as an authored pipe that declares nothing does.
        """
        llm_setting = resolve_llm_setting_for_object(llm_choice=model)
        return await run_llm_object(
            memory=memory,
            prompt_content=LlmPromptContent.make_from_text(user=user, system=system),
            llm_setting=llm_setting,
            concept=concept,
            output_class=output_class,
            job_metadata=self.make_step_metadata(),
            cogt_run_params=self.cogt_run_params,
            structure_prompt=structure_prompt,
            is_multiple_output=is_multiple_output,
            fixed_nb_output=fixed_nb_output,
            templating_style=resolve_templating_style(authored=templating_style),
            result_name=result,
        )
