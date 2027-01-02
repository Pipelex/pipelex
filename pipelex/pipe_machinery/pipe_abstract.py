import asyncio
import traceback
from abc import ABC, abstractmethod
from collections.abc import Mapping
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, NamedTuple, Self, cast, final

import shortuuid
from mthds.protocol.problem.registry import CoreCode
from opentelemetry import trace
from opentelemetry.trace import NonRecordingSpan, Span, SpanContext, SpanKind, Status, StatusCode, TraceFlags
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator
from typing_extensions import override

from pipelex import log
from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.concepts.published_shape import PublishedJsonSchema
from pipelex.core.concepts.refused_search import refused_search_item
from pipelex.core.memory.absence import AbsenceKind, AbsenceRecord
from pipelex.core.memory.working_memory import MAIN_STUFF_NAME, WorkingMemory
from pipelex.core.method_trees.tree_file_reads import TreeFileRead
from pipelex.core.pipes.declared_item_count_scope import scoped_dry_run_mock_budget, scoped_max_declared_item_count
from pipelex.core.pipes.exceptions import PipeValidationError
from pipelex.core.pipes.inputs.exceptions import OptionalValueAbsentError, PipeRunInputsError
from pipelex.core.pipes.inputs.input_contract_check import InputContractBreak, check_input_contracts_with_texts, make_input_contract_check
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs, NamedStuffSpec
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.core.pipes.stuff_spec.stuff_spec import STUFF_SPEC_GRAPH_CONTEXT, StuffSpec
from pipelex.core.pipes.variable_multiplicity import AuthoredPresence
from pipelex.core.stuffs.held_values import count_written_characters
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.repeated_values import ensure_repeats_within_limits
from pipelex.core.stuffs.stuff import Stuff
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.errors.problem import PipelexProblem
from pipelex.graph.graph_tracer_manager import GraphTracerManager, IOSpec, NodeKind
from pipelex.graph.node_problem import make_node_problem
from pipelex.graph.stuff_io_spec import GraphValuesMeter, make_stuff_io_spec
from pipelex.language.contract_facts import PATTERN_INPUT_SEARCH_BUDGET_SECONDS, PatternSearchBudget
from pipelex.libraries.library_crate import LibraryCrate
from pipelex.pipe_machinery.memory_writes import MemoryWrite, SlotTaint
from pipelex.pipe_machinery.pipe_blueprint import PipeCategory, PipeType, valid_pipe_type_tags
from pipelex.pipe_machinery.pipe_run_watch import get_pipe_run_watcher
from pipelex.pipe_machinery.received_file_formats import checking_fetched_files, make_fetched_input_constraints
from pipelex.pipe_run.missing_item_failure import leave_gaps_out
from pipelex.pipe_run.pipe_run_budget import scoped_pipe_run_budget, spend_pipe_run
from pipelex.pipe_run.pipe_run_params import PipeRunParams, output_multiplicity_to_apply
from pipelex.pipe_run.tolerable_failure import declares_tolerance, forbid_tolerance, is_tolerable_failure
from pipelex.pipe_signature.exceptions import PipeSignatureNotExecutableError
from pipelex.pipeline.pipeline_factory import PipelineFactory
from pipelex.system.caller_identity import CallerIdentity, scoped_caller_identity
from pipelex.system.fetched_file_constraints import joined_constraints
from pipelex.system.job_metadata import JobMetadata, OtelContext, RunMetadata
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.registries.class_registry_access import get_class_registry
from pipelex.system.run_memory_tally import scoped_run_memory_tally
from pipelex.system.telemetry.current_span import pipelex_span_active
from pipelex.system.telemetry.otel_constants import (
    LangfuseSpanAttr,
    OTelConstants,
    PipelexSpanAttr,
    SpanCategory,
    SpanOutcome,
)
from pipelex.system.telemetry.otel_factory import OtelFactory
from pipelex.system.telemetry.pipe_identity import make_pipe_id_for_run, make_run_method_span_attributes
from pipelex.system.telemetry.replay_safe_spans import opening_pipe_span, pipe_span_start_time_ns, resolve_pipe_span_end
from pipelex.system.telemetry.span_content import SpanContentCapture, make_span_content, scoped_span_content_tally
from pipelex.system.telemetry.telemetry_identity import make_run_identity_span_attributes
from pipelex.system.telemetry.telemetry_manager_abstract import TelemetryManagerAbstract
from pipelex.tools.jinja2.jinja2_parsing import are_authored_templates_trusted
from pipelex.tools.log.console_layouts import LogLayout
from pipelex.tools.log.log_fields import USER_ACTION_FIELD
from pipelex.tools.log.summary_event import SummaryEvent
from pipelex.tools.misc.package_utils import get_package_version
from pipelex.tools.misc.string_utils import get_root_from_dotted_path, is_snake_case
from pipelex.tools.typing.json_schema_cache import json_schema_of
from pipelex.validation_error_types import PipeValidationErrorType

if TYPE_CHECKING:
    from pipelex.system.trace_context import TraceContext

PipeAbstractType = type["PipeAbstract"]

#: The message every live pipe run announces itself with; the pipe is in the fields, and the console draws it as the pipe tree.
PIPE_RUN_STARTS_MESSAGE = "Pipe run starts"

#: The message every live pipe run ends with, whichever way it ends; the pipe, its duration and its outcome are in the fields.
PIPE_RUN_ENDS_MESSAGE = "Pipe run ends"


class PipeRunEnd(SummaryEvent):
    """Times a live pipe run and logs the event it ends with, once, when it ends, however it ends.

    The pair of the run's announcement: entered with it, under the run's `pipe_run_id`, and left once the run returns
    or raises, so every announced run ends with one event and a dry run, which announces nothing, with none. The run
    enters `ends_here` around the block its span is active in, so the event is logged as the pipe's own span closes,
    just after the block has ended it, while it is still the active Pipelex span, and carries that span's ids; a
    failure before that block still ends the run with its event. The event carries the announcement's fields, then
    `duration_ms`, `outcome`, `error.type` on failure, and `cancelled` for a run stopped from outside. It never handles
    the exception it reads the outcome from, which goes on as it came.

    Args:
        pipe_fields: The announcement's fields, the same mapping the announcement was logged with.
    """

    def __init__(self, *, pipe_fields: dict[str, Any]) -> None:
        super().__init__(message=PIPE_RUN_ENDS_MESSAGE)
        self._pipe_fields = pipe_fields

    @override
    def _work_fields(self) -> dict[str, Any]:
        return self._pipe_fields

    @override
    def _log_event(self, *, fields: dict[str, Any]) -> None:
        log.info(PIPE_RUN_ENDS_MESSAGE, fields=fields, layout=LogLayout.PIPE_RUN_END)


class AbsentInput(NamedTuple):
    """One needed input that is absent from working memory, with its ledger record when one exists."""

    named_stuff_spec: NamedStuffSpec
    absence_record: AbsenceRecord


class CompanionSlot(NamedTuple):
    """One extra slot a pipe would have written into working memory besides its main output
    (e.g. an `add_each_output` parallel's branch result slots). When the pipe is lifted, each
    companion slot must be resolved too — a recorded absence for a singular slot, an empty
    list for a plural one (D4) — or downstream consumers would hit a hard neither-value-nor-record miss.
    """

    slot_name: str
    # The concept of the empty list a plural slot resolves to; `None` for a slot whose spec is unknown, which is never plural.
    concept: Concept | None
    is_plural: bool
    producing_pipe_code: str


class PipeTraceNode(NamedTuple):
    """A running pipe's own node in the run's trace, with the tracer manager that records what happens on it."""

    tracer_manager: GraphTracerManager
    lookup_key: str
    node_id: str


class PipeSpanStart(NamedTuple):
    """A pipe span just started, with what its end needs to know about how it started."""

    span: Span | None
    """The started span, or None when no tracer records one."""
    is_root_span: bool
    """Whether the span is the root of its trace in Pipelex's own streams."""
    is_opened_in_workflow_code: bool
    """Whether the span started on an orchestrator's workflow clock, so its end follows the replay-safe rules."""


class InputPresenceScan(NamedTuple):
    """The runtime trichotomy (D3) applied to a pipe's needed inputs against working memory.

    - ``missing_names``: absent with NO absence record and not optional — never produced, a hard error.
    - ``forced_absent``: `!` inputs fed a recorded absence — typed failure with provenance.
    - ``liftable``: plain inputs fed a recorded absence — the pipe is lifted (skipped).

    Absent optional (`?`) inputs appear nowhere: the pipe runs and handles absence itself.
    """

    missing_names: list[str]
    forced_absent: list[AbsentInput]
    liftable: list[AbsentInput]


class PipeAbstract(ABC, BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    pipe_category: Any  # Any so that subclasses can put a Literal
    type: Any  # Any so that subclasses can put a Literal
    code: str
    domain_code: str
    description: str
    # What the pipe is doing, for a person watching a run (spec: mthds-format.md, "What a Run Shows"); a run view shows it
    # in place of `description`. Plain text, never a template.
    activity: str | None = None
    # The pipe's task in the imperative, for a person reading the method (spec: mthds-format.md, "What a Step Does"); a
    # drawing of the method titles the step with it. Plain text, never derived from `activity`, nor `activity` from it.
    action: str | None = None
    # The pipe's own intent hints, its `stage`, `task`, `focus` and `stakes`, as the method writes them. Non-normative:
    # nothing on the execution path reads them; they ride the pipe so the run's graph states them in its pipe registry.
    hints: dict[str, str] | None = None
    # The Jinja2 template naming each file the pipe produces (spec: "Naming Produced Files"), set on an operator whose
    # output is file-valued; `PipeOperator` renders it with the pipe's inputs once the output is produced.
    output_filename: str | None = None
    # The manifest's `result_line` template, set by the library load on the pipe its manifest names as `main_pipe`
    # (spec: manifest-format.md, "Result Line"); a run starting at this pipe renders it against its output.
    result_line: str | None = None
    inputs: InputStuffSpecs = Field(default_factory=InputStuffSpecs)
    output: StuffSpec
    # The alias of the dependency package the pipe was loaded from, set by the dependency load; None for the consumer's own
    # pipe. Runtime identity only: no member of the pipe as the graph or any payload writes it.
    package_alias: str | None = Field(default=None, exclude=True)
    # Whether `validate_pipe` checked this pipe as it stands.
    _is_checked: bool = PrivateAttr(default=False)

    @property
    def pipe_ref(self) -> str:
        """Domain-qualified pipe reference, e.g. 'scoring.compute_score'."""
        return f"{self.domain_code}.{self.code}"

    @property
    def library_key(self) -> str:
        """The key the consumer's library holds this pipe under: `alias->domain.code` for a dependency's pipe, `pipe_ref` otherwise.

        Unlike `pipe_ref`, it tells a consumer's pipe from a dependency package's pipe of the same `domain.code`, and unlike
        `visit_key` it is the same in every process, so a run's stack can carry it from a worker to another.
        """
        if self.package_alias is None:
            return self.pipe_ref
        return f"{self.package_alias}->{self.pipe_ref}"

    @property
    def visit_key(self) -> str:
        """This pipe's entry in a recursion guard's visited set, unique to this pipe object.

        Not `pipe_ref`: a consumer and a dependency package, or two dependency packages, may each declare a pipe
        of the same `domain.code`, and a guard keyed by it would take one for the other and cut a walk short.
        A library holds one object per pipe, so a cycle returns to the same object.
        """
        return f"{self.pipe_ref}@{id(self):x}"

    @property
    def pipe_type(self) -> str:
        return self.__class__.__name__

    @property
    def is_controller(self) -> bool:
        return PipeCategory.is_controller_by_str(self.pipe_category)

    @property
    def is_signature(self) -> bool:
        # Identity by class, not by enum field: the base is never a signature; `PipeSignature`
        # overrides this to True. (`pipe_category` no longer encodes signature-ness.)
        return False

    def traced_step_count(self) -> int | None:
        """The number of steps a sequence's author wrote, which the trace records on the pipe's start.

        None for every pipe that runs no steps; `PipeSequence` overrides it.
        """
        return None

    def traced_branch_count(self) -> int | None:
        """The number of branches a parallel runs, which the trace records on the pipe's start.

        None for every pipe that runs no branches; `PipeParallel` overrides it.
        """
        return None

    def chosen_outcomes(self) -> set[str] | None:
        """Each outcome the pipe may choose to run, one of them on each run, for a pipe that chooses; None for one that runs all it calls.

        An outcome is a pipe reference or a special outcome such as `continue`. A loop of pipes calling each other is left
        only where a pipe chooses (`pipelex.libraries.pipe_loops`), so this is what tells where a loop may end. Every pipe
        but a `PipeCondition` runs every pipe it calls, so the default is None.
        """
        return None

    def pipe_dependencies(self) -> set[str]:
        """Return the set of pipe codes that this pipe depends on.

        Operators and signatures have no sub-pipe dependencies by default. Controllers
        override this to return the codes of pipes they orchestrate.
        """
        return set()

    def tree_files_read(self) -> list[TreeFileRead]:
        """The files of its method tree this pipe reads itself, each by its tree path, as its building and validation resolved them.

        None by default: a controller reads no file, its steps do. A `PipeDocGen` reads its template and the files its
        HTML template names, and a `PipeFunc` the module of its function, when it lies in the step's tree.
        """
        return []

    @property
    def concept_dependencies(self) -> list[Concept]:
        """Return all unique concept dependencies (output + inputs) without duplicates."""
        seen_concept_refs: set[str] = set()
        unique_concepts: list[Concept] = []

        # Add output concept first
        unique_concepts.append(self.output.concept)
        seen_concept_refs.add(self.output.concept.concept_ref)

        # Add input concepts (avoiding duplicates)
        for concept in self.inputs.concepts:
            if concept.concept_ref not in seen_concept_refs:
                unique_concepts.append(concept)
                seen_concept_refs.add(concept.concept_ref)

        return unique_concepts

    def _trace_node(self, *, job_metadata: JobMetadata) -> PipeTraceNode | None:
        """This running pipe's own node in the run's trace, or None when nothing traces the run.

        The pipe's start hands it the trace context its children run under, whose `parent_node_id` is the pipe's own
        node: whatever the pipe records about itself while it runs is recorded on that node.
        """
        trace_context = job_metadata.trace_context
        if trace_context is None or trace_context.parent_node_id is None:
            return None
        tracer_manager = GraphTracerManager.get_instance()
        if tracer_manager is None:
            return None
        return PipeTraceNode(tracer_manager=tracer_manager, lookup_key=trace_context.lookup_key, node_id=trace_context.parent_node_id)

    def _register_execution_data(self, *, job_metadata: JobMetadata, execution_data: dict[str, Any]) -> None:
        """Register execution metadata with the graph tracer.

        Called by pipe subclasses during execution to capture runtime-resolved data
        (rendered prompts, resolved models, etc.) for the GraphSpec.
        """
        trace_node = self._trace_node(job_metadata=job_metadata)
        if trace_node is None:
            return
        trace_node.tracer_manager.register_execution_data(
            lookup_key=trace_node.lookup_key,
            node_id=trace_node.node_id,
            execution_data=execution_data,
        )

    def _make_pipe_data_for_registry(self, *, library_crate: LibraryCrate | None) -> dict[str, Any]:
        """Serialize this pipe for the graph registry, including declaration source when known."""
        # The file fields a site carries for the checks are no member of the graph, whose concept registry states each
        # field's formats: they are left out before anything is written (`STUFF_SPEC_GRAPH_CONTEXT`), since their subtrees
        # are shared in memory and written out whole would repeat at every path reaching them.
        pipe_data = self.model_dump(mode="json", serialize_as_any=True, context=STUFF_SPEC_GRAPH_CONTEXT)
        # The pipe's `action` and `hints` are members of its entry only when the method states them, so a method stating
        # neither keeps the entry it had before they were carried.
        for key in ("action", "hints"):
            if pipe_data.get(key) is None:
                pipe_data.pop(key, None)
        if library_crate is not None:
            source = library_crate.source_map.get(self.pipe_ref)
            if source:
                pipe_data["source"] = source
        return pipe_data

    def _make_single_concept_data_for_registry(self, concept: Concept, *, library_crate: LibraryCrate | None) -> dict[str, Any]:
        """Serialize a single concept for the graph registry, including its JSON Schema."""
        concept_dict = concept.model_dump(mode="json", serialize_as_any=True)
        if library_crate is not None:
            source = library_crate.source_map.get(concept.concept_ref)
            if source:
                concept_dict["source"] = source
        # Reads the active class registry directly rather than asking a concept provider. Importing
        # either hub here is a pyright `reportImportCycles` failure via runtime_hub ->
        # orchestrator_registry -> pipe_job -> here; those edges are TYPE_CHECKING-only, so there is no
        # runtime cycle, but pyright counts them and reports at `interpreter_hub.py`, out of reach of a
        # line-level ignore. Deferring the import does not help either. `class_registry_access` sits
        # below both hubs for exactly this. The lenient `get_class` (no StuffContent bound) is
        # deliberate: the schema is optional decoration on a graph-registry entry, so an unresolvable
        # class yields `None` rather than failing the run.
        structure_class = get_class_registry().get_class(name=concept.structure_class_name)
        try:
            concept_dict["json_schema"] = (
                json_schema_of(model_class=structure_class, schema_generator=PublishedJsonSchema) if structure_class is not None else None
            )
        except (TypeError, ValueError):
            concept_dict["json_schema"] = None
        # The meaning facts the concept states, resolved when its library loaded: only those it states become members.
        if concept.meaning_facts is not None:
            concept_dict.update(concept.meaning_facts.registry_members())
        return concept_dict

    def _make_concept_data_for_registry(self, *, library_crate: LibraryCrate | None) -> list[dict[str, Any]]:
        """Serialize all unique concepts from this pipe for the graph registry."""
        return [self._make_single_concept_data_for_registry(concept, library_crate=library_crate) for concept in self.concept_dependencies]

    @field_validator("code", mode="before")
    @classmethod
    def validate_pipe_code_syntax(cls, code: str) -> str:
        # Strip namespace prefix if present (e.g., "domain.my_pipe" → "my_pipe").
        # An LLM author sometimes writes dotted pipe codes; the namespace
        # comes from the bundle's domain field, not from the pipe code itself.
        if "." in code:
            bare_code = code.rsplit(".", maxsplit=1)[1]
            log.warning(
                "A namespace prefix was stripped from a pipe code",
                fields={"pipe_code": bare_code, "pipe_ref": code, USER_ACTION_FIELD: "Write the pipe code bare"},
            )
            code = bare_code
        if not is_snake_case(code):
            msg = f"Invalid pipe code syntax '{code}'. Must be in snake_case."
            raise ValueError(msg)
        return code

    @field_validator("type", mode="after")
    @classmethod
    def validate_pipe_type(cls, value: Any) -> Any:
        allowed = valid_pipe_type_tags()
        if value not in allowed:
            msg = f"Invalid pipe type '{value}'. Must be one of: {allowed}"
            raise ValueError(msg)
        return value

    @field_validator("pipe_category", mode="after")
    @classmethod
    def validate_pipe_category(cls, value: Any) -> Any:
        # A signature carries `pipe_category = None` (no executable category); every executable pipe
        # pins a `Literal["PipeOperator"|"PipeController"]`, so `None` unambiguously means "signature".
        if value is not None and value not in PipeCategory.value_list():
            msg = f"Invalid pipe category '{value}'. Must be one of: {PipeCategory.value_list()}"
            raise ValueError(msg)
        return value

    @model_validator(mode="after")
    def validate_pipe_category_based_on_type(self) -> Self:
        if self.is_signature:
            # Signatures sit outside the executable taxonomy: `type` is the signature tag (not a
            # `PipeType`) and `pipe_category` is None, so the type↔category consistency check below
            # (which coerces `PipeType(self.type)`) does not apply.
            return self
        try:
            pipe_type = PipeType(self.type)
        except ValueError as exc:
            # If type is invalid, it should have been caught by the field validator
            # but we handle it gracefully here
            msg = f"Invalid pipe type '{self.type}' for pipe '{self.code}'. Must be one of: {PipeType.value_list()}"
            raise ValueError(msg) from exc

        if self.pipe_category != pipe_type.category:
            msg = (
                f"Inconsistency detected in pipe '{self.code}': pipe_category '{self.pipe_category}' "
                f"does not match the expected category '{pipe_type.category}' for type '{self.type}'"
            )
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def validate_pipe(self) -> Self:
        # Pydantic calls this again each time a built pipe is put into another model, such as the `PipeJob` of each of its steps.
        if self._is_checked:
            return self
        self.generic_validate_inputs_static()
        self.generic_validate_output_static()
        # Built from templates trusted to be judged already, it is checked once by the first model it is put into.
        self._is_checked = not are_authored_templates_trusted()
        return self

    @override
    def model_copy(self, *, update: Mapping[str, Any] | None = None, deep: bool = False) -> Self:
        copied = super().model_copy(update=update, deep=deep)
        if update:
            copied._is_checked = False  # ruff: ignore[private-member-access] - the same class's own attribute, on its copy
        return copied

    @final
    def validate_with_libraries(self):
        self.generic_validate_inputs_with_library()
        self.generic_validate_output_with_library()

    @final
    def generic_validate_inputs_static(self):
        self.validate_inputs_static()

    @final
    def generic_validate_output_static(self):
        self.validate_output_static()

    def _expected_inputs_for_fix(self, needed_inputs: InputStuffSpecs) -> dict[str, str] | None:
        """Render the full needed-inputs mapping a fix would write, or ``None`` for operators.

        Controller-gated: only a controller's ``needed_inputs()`` is a trustworthy ground truth
        for its declared ``inputs`` table (operators re-emit their own declaration). The
        author's declared representation is preserved (keeping their presence marker — presence
        is deliberately not part of the drift contract) whenever the validator would accept it:
        either its concept + multiplicity already match the needed spec, or the needed spec is a
        flexible type (``Dynamic``/``Anything``), which the validator accepts against any concrete
        declaration. This mirrors the flexible-type carve-out in ``generic_validate_inputs_with_library``
        so a co-occurring drift on another input never rewrites a valid concrete declaration back
        to ``Dynamic``/``Anything``. Refs are derived from the needed spec only for variables being
        added or whose concept/multiplicity genuinely changes against a non-flexible need.
        """
        if not self.is_controller:
            return None
        expected_inputs: dict[str, str] = {}
        for named_stuff_spec in needed_inputs.named_stuff_specs:
            var_name = named_stuff_spec.variable_name
            declared_stuff_spec = self.inputs.root.get(var_name)
            if declared_stuff_spec is not None and (
                named_stuff_spec.concept.code in {NativeConceptCode.DYNAMIC, NativeConceptCode.ANYTHING}
                or (declared_stuff_spec.concept == named_stuff_spec.concept and declared_stuff_spec.multiplicity == named_stuff_spec.multiplicity)
            ):
                spec_to_render: StuffSpec = declared_stuff_spec
            else:
                spec_to_render = self._needed_spec_as_declared(needed_stuff_spec=named_stuff_spec, declared_stuff_spec=declared_stuff_spec)
            expected_inputs[var_name] = spec_to_render.to_bundle_representation(relative_to_domain=self.domain_code)
        return expected_inputs

    @staticmethod
    def _needed_spec_as_declared(*, needed_stuff_spec: StuffSpec, declared_stuff_spec: StuffSpec | None) -> StuffSpec:
        """The spec an input must be declared with, keeping the author's word that the items of its list may be missing."""
        if declared_stuff_spec is None or not declared_stuff_spec.optional_items or needed_stuff_spec.multiplicity is not True:
            return needed_stuff_spec
        return StuffSpec(concept=needed_stuff_spec.concept, multiplicity=True, optional_items=True)

    def _declared_inputs_for_fix(self) -> dict[str, str] | None:
        """Render the currently declared inputs the same way, or ``None`` for operators.

        Carried alongside ``expected_inputs`` so the fix planner (pure, no file access) can
        emit a minimal diff against the declaration instead of a table rewrite.
        """
        if not self.is_controller:
            return None
        return {
            var_name: declared_stuff_spec.to_bundle_representation(relative_to_domain=self.domain_code)
            for var_name, declared_stuff_spec in self.inputs.root.items()
        }

    def refuse_undeclared_needed_input(self, *, variable_name: str) -> None:
        """Raise a pipe's own refusal of a needed input it does not declare, before the generic one; nothing by default.

        A controller whose need is better named than "required variable" overrides it: a PipeSequence asks, for a
        binding step's root, for the concept whose structure holds the path the binding walks.
        """

    @final
    def generic_validate_inputs_with_library(self):
        # First validate required variables are in the inputs: a variable path reads the input its root names
        input_names = set(self.inputs.variables)
        for required_variable_path in self.required_variables():
            if get_root_from_dotted_path(required_variable_path) not in input_names:
                msg = (
                    f"Required variable '{required_variable_path}' is not in the inputs of pipe '{self.code}'. "
                    f"Current inputs: {self.inputs.format_for_display()}"
                )
                raise PipeValidationError(
                    message=msg,
                    error_type=PipeValidationErrorType.MISSING_INPUT_VARIABLE,
                    domain_code=self.domain_code,
                    pipe_code=self.code,
                    variable_names=[required_variable_path],
                )

        # Then validate that all inputs are actually needed and match requirements exactly
        the_needed_inputs = self.needed_inputs()

        # Check all required variables are in the inputs and match the required StuffSpec
        for named_stuff_spec in the_needed_inputs.named_stuff_specs:
            var_name = named_stuff_spec.variable_name

            if var_name not in input_names:
                self.refuse_undeclared_needed_input(variable_name=var_name)
                msg = f"Required variable '{var_name}' is not in the inputs of pipe '{self.code}'. Current inputs: {self.inputs.format_for_display()}"
                raise PipeValidationError(
                    message=msg,
                    error_type=PipeValidationErrorType.MISSING_INPUT_VARIABLE,
                    domain_code=self.domain_code,
                    pipe_code=self.code,
                    variable_names=[var_name],
                    expected_inputs=self._expected_inputs_for_fix(the_needed_inputs),
                    declared_inputs=self._declared_inputs_for_fix(),
                )

            # TODO: add this to the PipeController validation. (This might need to refactor a little bit how we can override the validation)
            if self.is_controller:
                # Compare the essential parts of StuffSpec (concept code + multiplicity)
                # Skip validation if the needed stuff_spec is Dynamic or Anything (flexible output types)
                declared_stuff_spec = self.inputs.root[var_name]
                needed_stuff_spec = the_needed_inputs.root[var_name]

                # Allow mismatch if the needed stuff_spec is a flexible type (Dynamic or Anything).
                # Presence markers are deliberately NOT compared: a controller's boundary marker may
                # legitimately differ from a child's need (e.g. a sequence declares `X?` while a step
                # needs `X` plain — that is exactly the lift-skip case, D3). Only concept and
                # multiplicity define the spec contract here.
                if needed_stuff_spec.concept.code not in {NativeConceptCode.DYNAMIC, NativeConceptCode.ANYTHING} and (
                    declared_stuff_spec.concept != needed_stuff_spec.concept or declared_stuff_spec.multiplicity != needed_stuff_spec.multiplicity
                ):
                    # Render both specs the way an author would write them in this pipe's domain
                    # (bare `Number` / `Text[]`, qualified only for foreign domains) — never the
                    # Python repr of the Concept/StuffSpec objects.
                    declared_ref = declared_stuff_spec.to_bundle_representation(relative_to_domain=self.domain_code)
                    required_stuff_spec = self._needed_spec_as_declared(needed_stuff_spec=needed_stuff_spec, declared_stuff_spec=declared_stuff_spec)
                    required_ref = required_stuff_spec.to_bundle_representation(relative_to_domain=self.domain_code)
                    msg = (
                        f"In pipe '{self.code}', input '{var_name}' is declared as '{declared_ref}' "
                        f"but its step needs '{required_ref}'. Update the input to '{required_ref}'."
                    )
                    raise PipeValidationError(
                        message=msg,
                        error_type=PipeValidationErrorType.INPUT_STUFF_SPEC_MISMATCH,
                        domain_code=self.domain_code,
                        pipe_code=self.code,
                        variable_names=[var_name],
                        expected_inputs=self._expected_inputs_for_fix(the_needed_inputs),
                        declared_inputs=self._declared_inputs_for_fix(),
                    ).with_params(input=var_name, declared=declared_ref, expected=[required_ref])

        # Check that all declared inputs are actually needed
        needed_names = set(the_needed_inputs.declared_names)
        for input_name in self.inputs.variables:
            if input_name not in needed_names:
                msg = f"Extraneous input '{input_name}' found in the inputs of pipe {self.code}"
                raise PipeValidationError(
                    message=msg,
                    error_type=PipeValidationErrorType.EXTRANEOUS_INPUT_VARIABLE,
                    domain_code=self.domain_code,
                    pipe_code=self.code,
                    variable_names=[input_name],
                    expected_inputs=self._expected_inputs_for_fix(the_needed_inputs),
                    declared_inputs=self._declared_inputs_for_fix(),
                )

        self.validate_inputs_with_library()

    @final
    def generic_validate_output_with_library(self):
        self.validate_output_with_library()

    @abstractmethod
    def validate_inputs_with_library(self):
        pass

    @abstractmethod
    def validate_inputs_static(self):
        pass

    @abstractmethod
    def validate_output_with_library(self):
        pass

    @abstractmethod
    def validate_output_static(self):
        pass

    def validate_once_built(self) -> None:
        """Refuse what makes this pipe unusable that it can tell as soon as it is built, before the library around it is complete.

        A dependency package's pipe refused here counts as one its package could not build, so it refuses only a
        reference to it, as a pipe whose construction failed does. Nothing by default: a `PipeFunc` locates its function,
        and a `PipeCompose` judges its output.

        Raises:
            PipeValidationError: The pipe is unusable.
        """

    def _scan_input_presence(self, *, working_memory: WorkingMemory) -> InputPresenceScan:
        """Apply the runtime trichotomy (D3) to this pipe's needed inputs.

        The presence marker is read from this pipe's OWN input declaration when it exists —
        that is the boundary contract (D5: boundaries explicit). A controller's aggregated
        ``needed_inputs()`` carries the children's markers, and e.g. a sequence declaring
        ``X?`` over a step that needs ``X`` plain must run (its steps lift), not lift wholesale.
        """
        missing_names: list[str] = []
        forced_absent: list[AbsentInput] = []
        liftable: list[AbsentInput] = []
        for named_stuff_spec in self.needed_inputs().named_stuff_specs:
            if working_memory.get_optional_stuff(named_stuff_spec.variable_name):
                continue
            absence_record = working_memory.get_optional_absence(named_stuff_spec.variable_name)
            declared_stuff_spec = self.inputs.root.get(named_stuff_spec.variable_name)
            presence = declared_stuff_spec.presence if declared_stuff_spec else named_stuff_spec.presence
            match presence:
                case AuthoredPresence.OPTIONAL | AuthoredPresence.TOLERANT:
                    continue
                case AuthoredPresence.FORCE:
                    if absence_record:
                        forced_absent.append(AbsentInput(named_stuff_spec=named_stuff_spec, absence_record=absence_record))
                    else:
                        missing_names.append(named_stuff_spec.variable_name)
                case AuthoredPresence.PLAIN:
                    if absence_record:
                        liftable.append(AbsentInput(named_stuff_spec=named_stuff_spec, absence_record=absence_record))
                    else:
                        missing_names.append(named_stuff_spec.variable_name)
        return InputPresenceScan(missing_names=missing_names, forced_absent=forced_absent, liftable=liftable)

    @final
    async def validate_before_run(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
    ) -> InputPresenceScan:
        try:
            presence_scan = await self._check_inputs_before_run(
                job_metadata=job_metadata, working_memory=working_memory, pipe_run_params=pipe_run_params
            )
        except Exception as gate_exc:
            # Observes and re-raises. The run's entry pipe reads what the caller sent, so what is refused here is the request,
            # before any pipe starts: no output tolerates it, the main pipe's own declared `??` included.
            if len(pipe_run_params.pipe_stack) <= 1:
                forbid_tolerance(error=gate_exc)
            raise

        # The pipe is about to be lifted (skipped): its own validation is moot, on inputs it will never consume.
        if presence_scan.liftable:
            return presence_scan

        # Specific pipe validation function. What fails here is the pipe's own work, such as a condition evaluating its
        # expression, so it is a failure of its run, at the entry as anywhere.
        await self._validate_before_run(
            job_metadata=job_metadata, working_memory=working_memory, pipe_run_params=pipe_run_params, output_name=output_name
        )
        return presence_scan

    async def _check_inputs_before_run(
        self, *, job_metadata: JobMetadata, working_memory: WorkingMemory, pipe_run_params: PipeRunParams
    ) -> InputPresenceScan:
        """Check that this pipe can run on the inputs it was given: each is present, readable, and what its slot declares.

        Returns:
            What was found absent, a pipe with a `liftable` input being skipped rather than run.
        """
        # A PipeSignature has no implementation: reject live execution before the input
        # checks below, so callers get the actionable error, not a misleading "missing inputs".
        if self.is_signature and pipe_run_params.run_mode.is_live:
            raise PipeSignatureNotExecutableError(pipe_ref=self.pipe_ref)

        # The runtime trichotomy (D3): a recorded absence on a `!` input is a typed failure with
        # provenance; absent with no record (and not optional) is a hard miss — the bug case.
        presence_scan = self._scan_input_presence(working_memory=working_memory)

        if presence_scan.forced_absent:
            forced = presence_scan.forced_absent[0]
            raise OptionalValueAbsentError.make(
                run_mode=pipe_run_params.run_mode,
                pipe_code=self.code,
                variable_name=forced.named_stuff_spec.variable_name,
                concept_ref=forced.named_stuff_spec.concept.concept_ref,
                absence_record=forced.absence_record,
            )

        if presence_scan.missing_names:
            run_label = "Dry run" if pipe_run_params.run_mode.is_dry else "Live run"
            msg = f"{run_label} of {self.type} '{self.code}': missing required inputs: {', '.join(presence_scan.missing_names)}."
            optional_input_names = [
                named_stuff_spec.variable_name for named_stuff_spec in self.needed_inputs().named_stuff_specs if named_stuff_spec.presence.is_optional
            ]
            if optional_input_names:
                msg += f" These optional inputs may be omitted: {', '.join(optional_input_names)}."
            # The run's entry pipe reads what the caller sent, so a name missing there is an input the caller left
            # out of the request; a nested pipe reads what earlier steps of the method produced, so a name missing
            # there is the method's wiring. The pipe stack tells them apart: it holds this pipe alone at the entry.
            # Either way the message names only the pipe and its input names, and the error names them as the parameter
            # its code declares (`PipeRunInputsError.problem_params`).
            missing_inputs_code = CoreCode.INPUT_MISSING if len(pipe_run_params.pipe_stack) <= 1 else CoreCode.PIPE_INPUT_UNRESOLVED
            raise PipeRunInputsError(
                message=msg,
                run_mode=pipe_run_params.run_mode,
                pipe_code=self.code,
                missing_inputs=presence_scan.missing_names,
            ).with_error_code(missing_inputs_code)

        # The pipe is about to be lifted (skipped): resource checks are moot — they would inspect
        # inputs the pipe will never consume.
        if presence_scan.liftable:
            return presence_scan

        # Validate external resources (URLs, file paths) referenced by input contents.
        # Skipped in dry-run mode because inputs are mock-generated with fake URLs.
        # Skipped on a run with a read scope too: the only thing this checks is that a local path
        # exists, and such a run reads no local path at all, which the leaves refuse before any IO.
        # Checking first would stat the host's disk on the method's say-so, and a missing path failing
        # here while an existing one is refused later would tell the caller which files exist.
        if not pipe_run_params.run_mode.is_dry and job_metadata.run_metadata.read_scope is None:
            for named_stuff_spec in self.needed_inputs().named_stuff_specs:
                variable_name = named_stuff_spec.variable_name
                stuff = working_memory.get_optional_stuff(variable_name)
                if stuff is not None:
                    try:
                        stuff.content.validate_resources()
                    except ValueError as exc:
                        # No parameter repeats the check's message, although the resource is the
                        # caller's: it names the path as resolved on this host, which only the
                        # operator's diagnostics may show, as `PipelineInputContentError`'s.
                        msg = f"Input '{variable_name}' of pipe '{self.code}' references an invalid resource: {exc}"
                        raise PipeRunInputsError(
                            message=msg,
                            run_mode=pipe_run_params.run_mode,
                            pipe_code=self.code,
                            variable_name=variable_name,
                        ).with_error_code(CoreCode.INPUT_REFERENCE_NOT_FOUND) from exc

        # The input gate's contract check: the caller's value of a slot declaring contract facts or options must satisfy
        # them. Only at the run's entry pipe, whose inputs are the caller's, and never on a dry run's mock values.
        if not pipe_run_params.run_mode.is_dry and len(pipe_run_params.pipe_stack) <= 1:
            await self.ensure_inputs_honour_their_contracts(working_memory=working_memory, pipe_run_params=pipe_run_params, job_metadata=job_metadata)

        # A nested pipe's slots may take fewer formats than what the run's setup judged its files against, such as a step
        # reached through a condition: its files are judged against them before it runs. The entry pipe's were judged
        # at setup, and a dry run's values are mocks.
        if not pipe_run_params.run_mode.is_dry and len(pipe_run_params.pipe_stack) > 1:
            await self._ensure_received_files_in_formats(working_memory=working_memory, pipe_run_params=pipe_run_params, job_metadata=job_metadata)

        return presence_scan

    async def ensure_inputs_honour_their_contracts(
        self, *, working_memory: WorkingMemory, pipe_run_params: PipeRunParams, job_metadata: JobMetadata
    ) -> None:
        """Refuse a caller's input that breaks its slot's contract facts or options, as `input.invalid`.

        The check reads the real value: a text past the inline threshold, which the input normalizer stored, or one the
        caller gave by URL, travels as a reference, so the content generator's ``check_input_contracts`` leaf reads the
        stored values of the slots declaring facts, authorizing each read against the run's read scope, then checks every
        value under the run's pattern-search budget, measured in wall time. A runtime running this gate as replayable
        workflow code runs the leaf where wall time is allowed, and records its verdict. The texts the leaf read are kept
        on the contents, so code in this process reads them without reading them again; a leaf handed a content in
        another process still gets its reference. A value that still cannot be read is refused rather than let through
        unchecked. A value the work policy refused to search adds the policy's words as the problem's one item.
        """
        constrained_specs = {
            variable_name: stuff_spec
            for variable_name, stuff_spec in self.inputs.root.items()
            if stuff_spec.contract_facts or stuff_spec.choice_values is not None
        }
        roots: dict[str, Any] = {}
        for variable_name in constrained_specs:
            stuff = working_memory.get_optional_stuff(variable_name)
            if stuff is not None:
                roots[variable_name] = stuff.content
        if not roots:
            return
        found_break = await self._check_input_contracts_through_leaf(
            roots=roots, constrained_specs=constrained_specs, job_metadata=job_metadata, pipe_run_params=pipe_run_params
        )
        if found_break is None:
            return
        msg = f"Input '{found_break.input_name}' of pipe '{self.code}' breaks its contract: {found_break.message}"
        work_refusal = found_break.work_refusal
        refused_search_items = (
            [refused_search_item(reason=work_refusal.reason, advice=work_refusal.advice, input_name=found_break.input_name, field=found_break.field)]
            if work_refusal is not None
            else []
        )
        raise (
            PipeRunInputsError(
                message=msg,
                run_mode=pipe_run_params.run_mode,
                pipe_code=self.code,
                variable_name=found_break.input_name,
            )
            .with_error_code(CoreCode.INPUT_INVALID)
            .with_params(input=found_break.input_name, field=found_break.field)
            .with_items(items=refused_search_items)
        )

    async def _check_input_contracts_through_leaf(
        self,
        *,
        roots: dict[str, Any],
        constrained_specs: dict[str, StuffSpec],
        job_metadata: JobMetadata,  # ruff: ignore[unused-method-argument] (the override reads the run's scope from it)
        pipe_run_params: PipeRunParams,  # ruff: ignore[unused-method-argument] (the override reads the run's mode from it)
    ) -> InputContractBreak | None:
        """Check the given input contents against their slots' contracts through the content generator's leaf.

        Implemented once, by `pipelex.pipe_machinery.pipe_reading_stored_inputs.PipeReadingStoredInputs`, the base of
        `PipeOperator`, `PipeController` and `PipeSignature`, since the leaf cannot be reached from here: it goes through
        `runtime_hub`, whose chain comes back here through `orchestrator_registry` and `pipe_job`, a cycle pyright reports
        (see `_make_single_concept_data_for_registry`). This body checks in process and reads nothing, so a pipe class
        that does not derive from that base fails closed: the gate refuses a stored value it cannot read, and the slots
        together are given what one input may take, `PATTERN_INPUT_SEARCH_BUDGET_SECONDS`, the deployment's run budget
        being out of reach for the same cycle.
        """
        check = make_input_contract_check(roots=roots, constrained_specs=constrained_specs, uri_references=[])
        verdict = await check_input_contracts_with_texts(
            check=check, texts=[], run_budget=PatternSearchBudget(seconds=PATTERN_INPUT_SEARCH_BUDGET_SECONDS, holder="one run's inputs")
        )
        return verdict.contract_break

    async def _ensure_received_files_in_formats(
        self,
        *,
        working_memory: WorkingMemory,  # ruff: ignore[unused-method-argument] (the override reads the files from it)
        pipe_run_params: PipeRunParams,  # ruff: ignore[unused-method-argument] (the override reads the run's mode from it)
        job_metadata: JobMetadata,  # ruff: ignore[unused-method-argument] (the override reads the run's scope from it)
    ) -> None:
        """Refuse a file a slot of this pipe receives in none of the slot's file formats, as `input.invalid`.

        Implemented by `pipelex.pipe_machinery.pipe_reading_stored_inputs.PipeReadingStoredInputs`, which reaches the
        content generator's `read_file_heads` leaf, out of reach from here for the cycle `_check_input_contracts_through_leaf`
        names. A pipe class deriving from `PipeAbstract` directly reads no file, and checks nothing.
        """
        return

    @abstractmethod
    async def _validate_before_run(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
    ):
        pass

    @final
    async def validate_after_run(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
    ):
        await self._validate_after_run(
            job_metadata=job_metadata, working_memory=working_memory, pipe_run_params=pipe_run_params, output_name=output_name
        )

    @abstractmethod
    async def _validate_after_run(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
    ):
        pass

    @abstractmethod
    def required_variables(self) -> set[str]:
        """Return the variables that are required for the pipe to run.
        The required variables are only the list:
        # 1 - The inputs of dependency pipes
        # 2 - The variables in the pipe definition
            - PipeConditon : Variables in the expression
            - PipeBatch: Variables in the batch_params
            - PipeLLM : Variables in the prompt
        """

    @abstractmethod
    def needed_inputs(self, *, visited_pipes: set[str] | None = None) -> InputStuffSpecs:
        """Return the stuff specs that are needed for the pipe to run.

        Args:
            visited_pipes: The `visit_key` of each pipe currently being processed, to prevent infinite recursion.
                          If None, starts recursion detection with an empty set.

        Returns:
            InputStuffSpecs containing all needed inputs for this pipe

        """

    def memory_writes(self, *, visited_pipes: set[str] | None = None) -> dict[str, MemoryWrite]:  # ruff: ignore[unused-method-argument] (the overrides recurse)
        """What the pipe stores in the working memory it runs on, besides its own result, which its caller names.

        Each name maps to what it holds once the pipe returns: its spec, why it may hold an absence, and whether every run
        stores it (`MemoryWrite`). An operator stores only its result, so it stores nothing more. A controller that runs its
        steps or its outcome on its caller's memory, rather than on copies, overrides this, and its calling sequence's
        typed flow, needed inputs and absence-taint walk all read what it stores from here.

        Args:
            visited_pipes: The `visit_key` of each pipe currently being processed, to prevent infinite recursion.
        """
        return {}

    def single_output_absence(self, *, absent_input_name: str | None, visited_pipes: set[str]) -> SlotTaint | None:  # ruff: ignore[unused-method-argument] (the overrides walk)
        """Why the pipe, which declares a list and is asked for one value, may give nothing though it runs, `None` when it always gives one.

        A pipe that runs gives what it is asked for, so nothing is absent. A controller passing the request on to a pipe it runs
        overrides this: that pipe, skipped, gives an empty list when it is asked for a list, and nothing when it is asked for one value.

        Args:
            absent_input_name: The optional input of the pipe that its caller may not give, `None` to look only for an absence
                that arises inside the pipe. A pipe is asked once per such input, since each makes the result absent by itself.
            visited_pipes: The `visit_key` of each pipe currently being processed, to prevent infinite recursion.
        """
        return None

    def _pipe_run_fields(self, *, pipe_run_params: PipeRunParams) -> dict[str, Any]:
        """The fields of the pipe announcement, the ones the console's pipe-run layout draws as the pipe tree.

        The depth counts the pipes this one runs under: the top-level pipe is already on the stack when it
        announces itself, so it stands at depth 0, and a pipe run with no stack at all is drawn there too.
        Only a live run announces itself, so the fields carry no run mode.
        """
        return {
            "pipe_type": self.pipe_type,
            "pipe_code": self.code,
            "output_concept": self.output.concept.code,
            "pipe_depth": max(len(pipe_run_params.pipe_stack) - 1, 0),
        }

    @final
    async def run_pipe(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
        library_crate: LibraryCrate | None = None,
    ) -> PipeOutput:
        # Push the pipe's frame onto the stack, run it, and always pop it — even on failure —
        # so a failed pipe never leaves a stale frame behind on the shared pipe_stack, where it
        # could accumulate entries and trip PipeStackOverflowError. Required cleanup belongs in a
        # `finally` block.
        #
        # The run's caller is made the ambient one for as long as the pipe runs, so a
        # capture with no run in hand — an exception raised in here, captured once it
        # escapes the interpreter — is still attributed to the person the run is for.
        # Every pipe, at every depth, opens the scope from its own job metadata: a
        # Temporal activity runs a sub-pipe with no outer scope to inherit.
        #
        # Every pipe run first hands the event loop back once, so a run of many pipes that never wait on anything, such as
        # a tree of controllers over templates, lets the other requests the loop serves through between two of its pipes.
        await asyncio.sleep(0)
        # A dry run follows a loop once: a pipe already on the current path, which a condition's outcome or a step runs
        # again below itself, is not dry-run a second time. Its call is a loop back to the pipe already being dry-run, which
        # proves the rest of the loop; the call's inputs are still checked and it stands for the pipe's declared output.
        # The pipe is told by its library key, so a dependency's pipe of the consumer's own `domain.code` is another pipe.
        is_dry_loop_back = pipe_run_params.run_mode.is_dry and pipe_run_params.loop_turn_of(pipe_ref=self.library_key) > 0
        pipe_run_params.push_pipe_to_stack(pipe_code=self.code, pipe_ref=self.library_key)
        # A scope may watch every pipe run made inside it, such as a validation sweep noting what its dry runs reach
        # (`pipelex.pipe_machinery.pipe_run_watch`). It sees the memory and the run params the pipe received, before it runs.
        watcher = get_pipe_run_watcher()
        run_watch: AbstractContextManager[None] = (
            watcher.watch(pipe=self, working_memory=working_memory, pipe_run_params=pipe_run_params) if watcher is not None else nullcontext()
        )
        try:
            with (
                run_watch,
                scoped_caller_identity(caller_identity=CallerIdentity.make_from_run_metadata(run_metadata=job_metadata.run_metadata)),
                # The run's maximum declared item count, when its host stated one, bounds the dry-run mock builders of
                # this pipe and of every pipe below it, in this process or a worker's; None keeps the one in force.
                scoped_max_declared_item_count(maximum=job_metadata.run_metadata.max_declared_item_count),
                # One budget of mock items for this process's share of the dry run: the outermost pipe run opens it,
                # unless a validation or the run's own router already did with the tally its setup opened, and every
                # pipe below it, a batch's concurrent branches included, adds to it. A worker's activity opens its own.
                scoped_dry_run_mock_budget(),
                # One budget of pipe runs for this process's share of the run: the outermost pipe run opens it, every pipe
                # below it, a batch's or a parallel's concurrent branches included, adds itself to it before it starts.
                scoped_pipe_run_budget() as pipe_run_tally,
                # One count of what the run's spans record, which the work policy is asked about.
                scoped_span_content_tally(),
                # One count of what the run keeps in memory, which the work policy is asked about too.
                scoped_run_memory_tally(),
            ):
                spend_pipe_run(tally=pipe_run_tally, pipe_code=self.code, budget=pipe_run_params.max_pipe_runs)
                # A list declared `X[]` is read without its gaps, by this pipe and by every pipe it runs, and the stored one
                # gets them back once the pipe has run, for the pipes that run later.
                kept_lists = working_memory.hand_over_without_gaps(names=self._names_of_lists_read_without_gaps())
                graph_values = GraphTracerManager.graph_values_recorded_under(trace_context=job_metadata.trace_context)
                if graph_values is not None:
                    for kept_list in kept_lists:
                        handed_over = working_memory.root[kept_list.name]
                        graph_values.note_list_without_gaps(with_gaps=kept_list.stuff.content, without_gaps=handed_over.content, owner=handed_over)
                memory_after_run = working_memory
                try:
                    pipe_output = await self._run_pipe_traced(
                        job_metadata=job_metadata,
                        working_memory=working_memory,
                        pipe_run_params=pipe_run_params,
                        output_name=output_name,
                        library_crate=library_crate,
                        is_dry_loop_back=is_dry_loop_back,
                    )
                    memory_after_run = pipe_output.working_memory
                    return pipe_output
                finally:
                    memory_after_run.take_back_with_gaps(kept_lists=kept_lists)
        finally:
            pipe_run_params.pop_pipe_from_stack(pipe_code=self.code)

    def _names_of_lists_read_without_gaps(self) -> list[str]:
        """The inputs this pipe declares as lists with no `?` before the brackets, whose missing items it does not see."""
        return [input_name for input_name, stuff_spec in self.inputs.root.items() if stuff_spec.is_multiple() and not stuff_spec.optional_items]

    def _give_list_as_declared(self, *, pipe_output: PipeOutput, pipe_run_params: PipeRunParams) -> None:
        """Leave the gaps out of a list this pipe gives as `X[]`, whose reader could not see them, and fail on one due to a failure.

        The declaration alone decides: the batch built for a step's or a branch's `batch_over` declares no list, so the list
        it gathers keeps its gaps, as does one given by a pipe declaring one `Anything`.

        Raises:
            PipeRouterError: The problem of the first gap of the list that is due to a failure.
        """
        if not self.output.is_multiple() or self.output.optional_items:
            return
        produced = pipe_output.working_memory.get_optional_main_stuff()
        if produced is None or not produced.is_list:
            return
        content = cast("ListContent[StuffContent]", produced.content)
        if not content.has_gaps:
            return
        given_content = leave_gaps_out(
            content=content, list_label=f"the output of pipe '{self.code}'", giving_pipe_code=self.code, pipe_run_params=pipe_run_params
        )
        pipe_output.working_memory.replace_main_content(content=given_content)

    @final
    async def _run_pipe_traced(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
        library_crate: LibraryCrate | None = None,
        is_dry_loop_back: bool = False,
    ) -> PipeOutput:
        """Run the pipe with graph tracing — the inner body of `run_pipe()`.

        Split out so `run_pipe()` stays a thin push / `try`-`finally` / pop wrapper that
        keeps the pipe's `pipe_stack` frame balanced on every exit path.
        """
        # Handle graph tracing if enabled
        graph_node_id: str | None = None
        child_trace_context: TraceContext | None = None
        tracer_manager = None
        # The meter of the values the run's graph records, when this pipe's node writes its values out: each value is
        # admitted to it before it is written, so the graph's values are held together to the run's repetition limits.
        graph_values: GraphValuesMeter | None = None
        # The stuffs this pipe reads, by digest, as its graph node records them.
        input_digests: set[str] = set()

        parent_trace_context = job_metadata.trace_context
        if parent_trace_context is not None:
            tracer_manager = GraphTracerManager.get_instance()
            if tracer_manager is not None:
                graph_values = GraphTracerManager.graph_values_recorded_under(trace_context=parent_trace_context)
                started_at = datetime.now(UTC)
                node_kind = NodeKind.CONTROLLER if self.is_controller else NodeKind.OPERATOR

                # Capture input specs from working memory for data flow tracking
                input_specs: list[IOSpec] = []
                read_stuffs = {name: working_memory.get_optional_stuff(name) for name in self.needed_inputs().declared_names}
                digests_read_with_gaps = {stuff.stuff_code for stuff in read_stuffs.values() if stuff is not None and stuff.has_gaps}
                for var_name, stuff in read_stuffs.items():
                    if stuff is not None:
                        # E1: gate the expensive payload serialization on emit_graph_events too — in
                        # costs-only mode the GraphSpec is never assembled, so these dumps would be built
                        # then discarded. The lightweight IOSpec (name/concept/content_type/digest) is kept
                        # so node ids and usage-event correlation are unaffected.
                        # Two names of one stuff write its value once, on the first, or on the first that holds the gaps
                        # of a list another name reads without them.
                        is_value_name = stuff.stuff_code not in input_digests and stuff.has_gaps == (stuff.stuff_code in digests_read_with_gaps)
                        include_graph_data = parent_trace_context.emit_graph_events and is_value_name
                        if is_value_name:
                            input_digests.add(stuff.stuff_code)
                        input_spec = make_stuff_io_spec(
                            name=var_name,
                            stuff=stuff,
                            include_data=include_graph_data and parent_trace_context.data_inclusion.stuff_json_content,
                            is_output=False,
                            graph_values=graph_values,
                        )
                        input_specs.append(input_spec)

                # Serialize pipe and concept data for registries if enabled (E1: also gated on
                # emit_graph_events — the registries only feed the GraphSpec).
                pipe_data: dict[str, Any] | None = None
                concept_data: list[dict[str, Any]] | None = None
                if parent_trace_context.emit_graph_events and parent_trace_context.data_inclusion.pipe_and_concept_registry:
                    pipe_data = self._make_pipe_data_for_registry(library_crate=library_crate)
                    concept_data = self._make_concept_data_for_registry(library_crate=library_crate)

                graph_node_id, child_trace_context = tracer_manager.on_pipe_start(
                    trace_context=parent_trace_context,
                    pipe_code=self.code,
                    pipe_ref=self.pipe_ref,
                    pipe_type=self.type,
                    node_kind=node_kind,
                    started_at=started_at,
                    input_specs=input_specs or None,
                    pipe_data=pipe_data,
                    concept_data=concept_data,
                    description=self.description,
                    activity=self.activity,
                    action=self.action,
                    domain_code=self.domain_code,
                    step_count=self.traced_step_count(),
                    branch_count=self.traced_branch_count(),
                )
                # Update job metadata with child trace context for nested pipes
                if child_trace_context is not None:
                    job_metadata = job_metadata.copy_with_update(
                        otel_context=job_metadata.otel_context,
                        trace_context=child_trace_context,
                    )
        skip_cause: AbsentInput | None = None
        try:
            presence_scan = await self.validate_before_run(
                job_metadata=job_metadata, working_memory=working_memory, pipe_run_params=pipe_run_params, output_name=output_name
            )
            if presence_scan.liftable:
                # Implicit lifting (D3): a plain input fed a recorded absence skips the pipe;
                # its output is recorded absent with provenance chaining to the input's record.
                skip_cause = self._find_skip_cause(working_memory=working_memory, liftable=presence_scan.liftable)
                pipe_output = self._make_lifted_output(
                    job_metadata=job_metadata,
                    working_memory=working_memory,
                    liftable=presence_scan.liftable,
                    skip_cause=skip_cause,
                    pipe_run_params=pipe_run_params,
                    output_name=output_name,
                )
            else:
                match pipe_run_params.run_mode:
                    case PipeRunMode.LIVE:
                        pipe_output = await self.live_run_pipe(
                            job_metadata=job_metadata,
                            working_memory=working_memory,
                            pipe_run_params=pipe_run_params,
                            output_name=output_name,
                            library_crate=library_crate,
                        )
                    case PipeRunMode.DRY if is_dry_loop_back:
                        pipe_output = await self.dry_run_loop_back(
                            job_metadata=job_metadata,
                            working_memory=working_memory,
                            pipe_run_params=pipe_run_params,
                            output_name=output_name,
                            library_crate=library_crate,
                        )
                    case PipeRunMode.DRY:
                        pipe_output = await self.dry_run_pipe(
                            job_metadata=job_metadata,
                            working_memory=working_memory,
                            pipe_run_params=pipe_run_params,
                            output_name=output_name,
                            library_crate=library_crate,
                        )
                await self.validate_after_run(
                    job_metadata=job_metadata, working_memory=working_memory, pipe_run_params=pipe_run_params, output_name=output_name
                )
                # A live run held its output to the repetition limits already, before its span wrote it out.
                if not pipe_run_params.run_mode.is_live:
                    self._ensure_output_repeats_within_limits(pipe_output=pipe_output)
                # Written out as this node's output, the value joins those the run's graph records, which are held to the
                # same limits together: admitted here, the refusal fails this node rather than its parent.
                produced = pipe_output.working_memory.get_optional_main_stuff()
                if produced is not None and graph_values is not None:
                    graph_values.admit(stuff=produced)
        except Exception as exc:
            # Broad catch is intentional: graph tracing must record EVERY failure mode,
            # including unexpected ones — an untraced failure is an observability hole.
            # This observes-and-re-raises (no swallow, no convert), so no bug is hidden.
            # Can't be a `finally`: the success/error paths record different things and
            # the error path needs the exception object.
            # Record graph tracing error
            if tracer_manager is not None and parent_trace_context is not None:
                error_stack: str | None = None
                if parent_trace_context.data_inclusion.error_stack_traces:
                    error_stack = traceback.format_exc()
                tracer_manager.on_pipe_end_error(
                    lookup_key=parent_trace_context.lookup_key,
                    node_id=graph_node_id,
                    ended_at=datetime.now(UTC),
                    problem=make_node_problem(error=exc, pipe_code=self.code, pipe_path=list(pipe_run_params.pipe_stack)),
                    error_stack=error_stack,
                )
            raise

        # Record graph tracing completion — a lifted (skipped) pipe ends its node in the distinct
        # `skipped` state with the skip reason; every other completion is a success.
        if tracer_manager is not None and parent_trace_context is not None:
            # Capture output spec for data flow tracking — a completed pipe run always resolves its
            # declared output: a value or a recorded absence. An absent output has no payload to
            # capture. A LIFTED pipe with a PLURAL output still wrote a real empty-list Stuff (D4)
            # that downstream pipes consume, so its spec must register in the producer map exactly
            # like a produced value — otherwise the consumers' DATA edges silently drop.
            main_resolved = pipe_output.working_memory.resolve_main_stuff()
            output_spec: IOSpec | None = None
            output_concept_data: dict[str, Any] | None = None
            if isinstance(main_resolved, Stuff):
                main_stuff = main_resolved
                # E1: same gating as the input block — skip the discarded payload dumps in costs-only mode.
                include_graph_data = parent_trace_context.emit_graph_events
                output_spec = make_stuff_io_spec(
                    name=output_name or main_stuff.stuff_name or "main_stuff",
                    stuff=main_stuff,
                    include_data=include_graph_data and parent_trace_context.data_inclusion.stuff_json_content,
                    is_output=main_stuff.stuff_code not in input_digests,
                    graph_values=graph_values,
                    # The optional-edge marker (D8): a data edge fed by this output reports that the
                    # value may be absent in other runs.
                    extra={"optional": True} if self.output.presence.is_optional else None,
                )

                # Serialize output concept for registry if enabled (E1: also gated on emit_graph_events).
                if parent_trace_context.emit_graph_events and parent_trace_context.data_inclusion.pipe_and_concept_registry:
                    output_concept_data = self._make_single_concept_data_for_registry(main_stuff.concept, library_crate=library_crate)

            if skip_cause is not None:
                tracer_manager.on_pipe_end_skipped(
                    lookup_key=parent_trace_context.lookup_key,
                    node_id=graph_node_id,
                    ended_at=datetime.now(UTC),
                    skip_reason=self._make_skip_reason(skip_cause=skip_cause),
                    output_spec=output_spec,
                    output_concept_data=output_concept_data,
                )
                # Plural companion slots also wrote real empty-list Stuffs on the lift — register
                # them as this node's outputs so their downstream DATA edges resolve too.
                # (graph_node_id is set whenever tracing recorded the start; guard for the type.)
                if graph_node_id is not None:
                    for companion_slot in self.lifted_companion_slots():
                        if not companion_slot.is_plural:
                            continue
                        companion_stuff = pipe_output.working_memory.get_optional_stuff(companion_slot.slot_name)
                        if companion_stuff is None:
                            continue
                        tracer_manager.register_controller_output(
                            lookup_key=parent_trace_context.lookup_key,
                            node_id=graph_node_id,
                            output_spec=make_stuff_io_spec(
                                name=companion_slot.slot_name,
                                stuff=companion_stuff,
                                include_data=False,
                                is_output=True,
                                graph_values=None,
                            ),
                        )
            else:
                tracer_manager.on_pipe_end_success(
                    lookup_key=parent_trace_context.lookup_key,
                    node_id=graph_node_id,
                    ended_at=datetime.now(UTC),
                    output_spec=output_spec,
                    output_concept_data=output_concept_data,
                )

        return pipe_output

    def lifted_companion_slots(self) -> list[CompanionSlot]:
        """Extra slots this pipe would have written besides its main output, to resolve when it
        is lifted: every name its `memory_writes` always stores, so a name its caller's analyses
        count as stored is never left holding neither a value nor an absence. A name only some
        runs store is left as the caller had it, which those analyses already allow for. An
        operator stores nothing more; an `add_each_output` PipeParallel reports its branch slots
        with the branch pipe that produces each.
        """
        companion_slots: list[CompanionSlot] = []
        for slot_name, memory_write in self.memory_writes().items():
            if not memory_write.is_always_written:
                continue
            stuff_spec = memory_write.stuff_spec
            companion_slots.append(
                CompanionSlot(
                    slot_name=slot_name,
                    concept=stuff_spec.concept if stuff_spec is not None else None,
                    is_plural=stuff_spec is not None and stuff_spec.is_multiple(),
                    producing_pipe_code=self.code,
                )
            )
        return companion_slots

    @classmethod
    def _find_skip_cause(cls, *, working_memory: WorkingMemory, liftable: list[AbsentInput]) -> AbsentInput:
        """The absent input a skipped pipe names as its cause, a record holding one alone.

        A failure comes before any other absence, since it is what a reader has to be told, and the latest one before an earlier
        one: a batch reads there whether the item that gives nothing had a failure of its own.
        """
        latest_failure = working_memory.latest_failure_among(names=[absent.named_stuff_spec.variable_name for absent in liftable])
        return next((absent for absent in liftable if absent.absence_record is latest_failure), liftable[0])

    @classmethod
    def _make_skip_reason(cls, *, skip_cause: AbsentInput) -> str:
        """The one skip-reason wording, shared by the absence record and the graph node."""
        return f"skipped because input '{skip_cause.named_stuff_spec.variable_name}' is absent"

    def _make_lifted_output(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        liftable: list[AbsentInput],
        skip_cause: AbsentInput,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
    ) -> PipeOutput:
        """Skip this pipe (implicit lifting, D3) and record its output as absent with provenance.

        A plural output does not go absent: it normalizes to an empty list (D4) — `[]`-emptiness
        is the absence story for plurals — with a ledger note kept for observability; taint stops.
        Plurality is resolved like the run path resolves it (declared multiplicity + the
        invocation-level override), matching what the static taint pass promised downstream.
        Companion slots the pipe would also have written (`lifted_companion_slots`) are resolved
        the same way, so no downstream consumer meets a neither-value-nor-record hard miss.
        """
        absent_names = [absent.named_stuff_spec.variable_name for absent in liftable]
        log.info("Pipe run skipped for absent inputs", fields={"pipe_type": self.pipe_type, "pipe_code": self.code, "variable_names": absent_names})

        multiplicity_resolution = output_multiplicity_to_apply(
            base_multiplicity=self.output.multiplicity,
            override_multiplicity=pipe_run_params.output_multiplicity,
        )
        self._resolve_outputs_absent(
            working_memory=working_memory,
            output_name=output_name,
            is_plural=multiplicity_resolution.is_multiple_outputs_enabled,
            absence=AbsenceRecord(
                variable_name=output_name or MAIN_STUFF_NAME,
                kind=AbsenceKind.SKIPPED,
                reason=self._make_skip_reason(skip_cause=skip_cause),
                producing_pipe=self.code,
                upstream=skip_cause.absence_record,
            ),
        )
        return PipeOutput(working_memory=working_memory, pipeline_run_id=job_metadata.run_metadata.pipeline_run_id)

    @final
    def make_failed_output(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        output_name: str | None,
        problem: PipelexProblem,
    ) -> PipeOutput:
        """Record this pipe's output as an absence of the kind `failed`, for a failure its output declared `??` tolerates.

        Only a run asked for a single value tolerates a failure (`pipelex.pipe_run.failure_tolerance`), so the output is a single
        absence. The companion slots the pipe would also have written (`lifted_companion_slots`) are resolved as a skipped pipe
        resolves them, since the analyses of its callers count them as stored.

        Args:
            job_metadata: The run's metadata.
            working_memory: The working memory as it was before the pipe ran.
            output_name: The name the pipe's result is stored under.
            problem: The failure's problem, in the caller's view and without a status.
        """
        self._resolve_outputs_absent(
            working_memory=working_memory,
            output_name=output_name,
            is_plural=False,
            absence=AbsenceRecord(
                variable_name=output_name or MAIN_STUFF_NAME,
                kind=AbsenceKind.FAILED,
                reason=problem.detail or problem.title,
                producing_pipe=self.code,
                problem=problem,
            ),
        )
        return PipeOutput(working_memory=working_memory, pipeline_run_id=job_metadata.run_metadata.pipeline_run_id)

    def _resolve_outputs_absent(
        self,
        *,
        working_memory: WorkingMemory,
        output_name: str | None,
        is_plural: bool,
        absence: AbsenceRecord,
    ) -> None:
        """Resolve everything this pipe would have stored, its output and its companion slots, as the given absence.

        Args:
            working_memory: The working memory to write into.
            output_name: The name the pipe's result is stored under.
            is_plural: Whether the run asks the pipe for a list, which resolves to an empty one.
            absence: The absence of the pipe's output, which each companion slot takes under its own name.
        """
        working_memory.note_new_failure(record=absence)
        if is_plural:
            empty_list_stuff = Stuff(
                concept=self.output.concept,
                content=ListContent[StuffContent](items=[]),
                stuff_name=absence.variable_name,
                stuff_code=shortuuid.uuid()[:5],
            )
            working_memory.set_new_main_stuff(empty_list_stuff, name=output_name)
            # Observability note only — the empty list is the value consumers see.
            working_memory.record_absence(absence)
        else:
            working_memory.record_new_main_absence(absence)

        for companion_slot in self.lifted_companion_slots():
            if companion_slot.slot_name == output_name:
                # The pipe's result is stored after what its steps store, so it holds the name, as on a run.
                continue
            companion_record = absence.model_copy(
                update={"variable_name": companion_slot.slot_name, "producing_pipe": companion_slot.producing_pipe_code}
            )
            working_memory.note_new_failure(record=companion_record)
            if companion_slot.is_plural and companion_slot.concept is not None:
                empty_companion_stuff = Stuff(
                    concept=companion_slot.concept,
                    content=ListContent[StuffContent](items=[]),
                    stuff_name=companion_slot.slot_name,
                    stuff_code=shortuuid.uuid()[:5],
                )
                working_memory.set_stuff(name=companion_slot.slot_name, stuff=empty_companion_stuff)
                working_memory.record_absence(companion_record)
            else:
                working_memory.record_resolved_absence(companion_record)

    @final
    async def live_run_pipe(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
        library_crate: LibraryCrate | None = None,
    ) -> PipeOutput:
        assert not pipe_run_params.run_mode.is_dry, f"Live run of {self.type} '{self.code}' called with run_mode = {pipe_run_params.run_mode}"
        # Generate pipe_run_id (business ID, always set)
        this_pipe_run_id = PipelineFactory.make_pipe_run_id()

        # The pipe run's id exists from here on, so this is where the log context takes it: every
        # record emitted during the run, its announcement, its span lines and its failure included,
        # names the pipe run it belongs to, a nested pipe's until it binds its own. The outer binding
        # comes back when the pipe returns, however it returns. A pipe lifted for absent optional
        # inputs never gets here: it has no run and no id, and its skip line carries the enclosing binding.
        # The run ends with its summary event, under the same binding, whichever way it ends: it is logged
        # as the pipe's own span closes when the run reaches it, and here when the setup before it fails.
        pipe_run_fields = self._pipe_run_fields(pipe_run_params=pipe_run_params)
        with log.context(pipe_run_id=this_pipe_run_id), PipeRunEnd(pipe_fields=pipe_run_fields) as run_end:
            # A fixed message, the pipe in the fields: the console draws the pipe tree from them through
            # the pipe-run layout, and every other sink writes them as keys a query can select on.
            log.info(PIPE_RUN_STARTS_MESSAGE, fields=pipe_run_fields, layout=LogLayout.PIPE_RUN)

            # Handle telemetry ------------------------------------------------------------

            # Derive OtelContext if telemetry is enabled (a tracer is available). The assertion above
            # holds this method to a live run, so no run-mode check is needed.
            # The trace_id comes from parent's otel_context (already computed at pipeline start)
            this_otel_context: OtelContext | None = None
            span: Span | None = None
            is_root_span: bool = False
            is_span_opened_in_workflow_code: bool = False

            this_pipe_id: str | None = None

            parent_otel_context = job_metadata.otel_context
            if parent_otel_context is not None:
                # The pipe's stable identifier, computed once: its span carries it, and so does every inference span it
                # makes, through the metadata handed down. None when the runtime has no `pipe_id_key`.
                this_pipe_id = make_pipe_id_for_run(run_metadata=job_metadata.run_metadata, domain_code=self.domain_code, pipe_ref=self.pipe_ref)
                # Start OTel span first
                span, is_root_span, is_span_opened_in_workflow_code = self._start_pipe_span(
                    parent_otel_context=parent_otel_context,
                    run_metadata=job_metadata.run_metadata,
                    working_memory=working_memory,
                    pipe_id=this_pipe_id,
                )
                # Get the actual span_id from OTel (OTel generates its own span_id)
                if span:
                    span_context = span.get_span_context()
                    # The pipe's span names its children's parent, and its sampled flag, which follows the
                    # host's decision on a run that joined the host's trace, is the one they carry.
                    this_otel_context = OtelContext(
                        trace_id=parent_otel_context.trace_id,
                        trace_name=parent_otel_context.trace_name,
                        trace_name_redacted=parent_otel_context.trace_name_redacted,
                        span_id=span_context.span_id,
                        is_sampled=span_context.trace_flags.sampled,
                        trace_state=OtelFactory.make_trace_state_header(trace_state=span_context.trace_state),
                    )

            # A file one of this pipe's slots receives by an http(s) address is judged against the slot's file formats when
            # the runtime fetches it, here or in any pipe this one runs, in this process or in another, so what the slots
            # hold it to goes down in the metadata, after what the enclosing pipes hold it to (`received_file_formats`).
            fetched_file_constraints = joined_constraints(
                enclosing=job_metadata.fetched_file_constraints,
                added=make_fetched_input_constraints(
                    pipe_code=self.code,
                    input_specs=self.inputs,
                    working_memory=working_memory,
                    entry_file_reads=job_metadata.run_metadata.entry_files,
                ),
            )

            # Create child metadata with updated pipe_code and pipe_run_id
            # This passes down a modified copy rather than mutating the original
            # otel_context is passed separately because it must always be set explicitly
            # (even when None, with no tracer) to avoid inheriting stale parent context
            child_metadata = job_metadata.copy_with_update(
                otel_context=this_otel_context,
                pipe_code=self.code,
                pipe_id=this_pipe_id,
                pipe_run_id=this_pipe_run_id,
                fetched_file_constraints=fetched_file_constraints,
            )

            # Run pipe ------------------------------------------------------------

            # The span is the Pipelex span active here until it ends, whichever way it ends, so a log
            # line inside the run names it under `pipelex.*`. OpenTelemetry's current context is left
            # alone by default, so a host's own instrumentation is never re-parented and a line's standard
            # trace fields keep naming the host's span; an operator who turned `join_host_trace` on gets the
            # span made current instead, so the host's instrumentation and error tracker see it. Either way
            # the span's children still take their parent from `child_metadata`. The run's summary event is
            # logged at the end of this block, as the span closes: the span has ended by then, but it is
            # still the active Pipelex span, so the event carries its ids.
            with (
                pipelex_span_active(span=span, make_current=TelemetryManagerAbstract.is_join_host_trace_enabled()),
                run_end.ends_here(),
            ):
                try:
                    with checking_fetched_files(constraints=fetched_file_constraints):
                        pipe_output = await self._live_run_pipe(
                            job_metadata=child_metadata,
                            working_memory=working_memory,
                            pipe_run_params=pipe_run_params,
                            output_name=output_name,
                            library_crate=library_crate,
                        )
                    self._give_list_as_declared(pipe_output=pipe_output, pipe_run_params=pipe_run_params)
                    self._ensure_output_repeats_within_limits(pipe_output=pipe_output)
                except BaseException as exc:
                    # Broad catch is intentional: the OTel span must be closed with ERROR status
                    # on any failure, a cancellation included, which is not an Exception.
                    # Observes-and-re-raises — see note on the catch in _run_pipe_traced.
                    # The pipe failed, whatever its output tolerates, so its span ends in error. The trace is the run's, and a
                    # run whose main pipe tolerates its failure is completed.
                    is_tolerated = declares_tolerance(output=self.output, pipe_run_params=pipe_run_params) and is_tolerable_failure(error=exc)
                    self._end_pipe_span_error(
                        span,
                        error=exc,
                        is_root_span=is_root_span,
                        is_opened_in_workflow_code=is_span_opened_in_workflow_code,
                        is_tolerated=is_tolerated,
                    )
                    raise

                # Handle telemetry ------------------------------------------------------------

                self._end_pipe_span_success(
                    span=span, pipe_output=pipe_output, is_root_span=is_root_span, is_opened_in_workflow_code=is_span_opened_in_workflow_code
                )

        return pipe_output

    def _ensure_output_repeats_within_limits(self, *, pipe_output: PipeOutput) -> None:
        """Refuse an output whose shared parts, written out, would be repeated past this runtime's limits.

        A pipe's output may hold one part in several places, such as two fields composed from one input: written out, on
        the pipe's span, as a step of the run's graph, in a prompt or in the run's results, it is repeated wherever it is
        reached. So it is refused before anything writes it.

        Raises:
            RepeatedValuesOverLimitError: Writing the output out would repeat more than the limits allow.
        """
        produced = pipe_output.working_memory.get_optional_main_stuff()
        if produced is not None:
            ensure_repeats_within_limits(value=produced.content, slot=f"the output of the pipe '{self.code}'")

    @final
    async def dry_run_pipe(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
        library_crate: LibraryCrate | None = None,
    ) -> PipeOutput:
        log.verbose(f"Dry run of {self.type}: '{self.code}'")
        assert pipe_run_params.run_mode.is_dry, f"Dry run of {self.type} '{self.code}' called with run_mode = {pipe_run_params.run_mode}"
        # Stamp the running pipe onto the metadata handed down, exactly as `live_run_pipe` does.
        # Without it a dry run's `job_metadata.pipe_code` stays whatever the caller passed — usually
        # unset — so everything downstream that identifies a step by it (leaf-activity labelling in a
        # distributed backend, log correlation) sees an anonymous step in DRY and a named one in LIVE.
        # Telemetry stays live-only on purpose: `pipe_run_id` and `otel_context` belong to a real run.
        # A dry run opens no span, so `otel_context` is cleared, and explicitly, which is the point of
        # that parameter being required: inheriting the parent's would attach a dry step to a live span.
        child_metadata = job_metadata.copy_with_update(otel_context=None, pipe_code=self.code, pipe_id=None)
        pipe_output = await self._dry_run_pipe(
            job_metadata=child_metadata,
            working_memory=working_memory,
            pipe_run_params=pipe_run_params,
            output_name=output_name,
            library_crate=library_crate,
        )
        self._give_list_as_declared(pipe_output=pipe_output, pipe_run_params=pipe_run_params)
        return pipe_output

    async def dry_run_loop_back(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
        library_crate: LibraryCrate | None = None,
    ) -> PipeOutput:
        """Close a loop in a dry run: called for a pipe already being dry-run further up the path, in place of `dry_run_pipe`.

        Only a pipe that calls other pipes can be reached again on its own path, so `PipeController` overrides this to stand
        for its declared output without dry-running its steps again. A pipe calling no other pipe closes no loop, so it is
        dry-run as usual.
        """
        return await self.dry_run_pipe(
            job_metadata=job_metadata,
            working_memory=working_memory,
            pipe_run_params=pipe_run_params,
            output_name=output_name,
            library_crate=library_crate,
        )

    @abstractmethod
    async def _live_run_pipe(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
        library_crate: LibraryCrate | None = None,
    ) -> PipeOutput:
        pass

    @abstractmethod
    async def _dry_run_pipe(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
        library_crate: LibraryCrate | None = None,
    ) -> PipeOutput:
        pass

    def _start_pipe_span(
        self,
        *,
        parent_otel_context: OtelContext,
        run_metadata: RunMetadata,
        working_memory: WorkingMemory,
        pipe_id: str | None,
    ) -> PipeSpanStart:
        """Start an OTel span for this pipe execution.

        Always includes full (non-redacted) pipe codes and content in span attributes.
        Redaction is handled by individual exporters based on their TelemetryRedactionConfig.

        Args:
            parent_otel_context: The parent's OTel context.
            run_metadata: The run half of the job metadata — the pipeline run ID for
                span attributes, and the identity every exporter attributes the span to.
            working_memory: The working memory containing input stuffs for telemetry capture.
            pipe_id: The pipe's stable identifier (`pipelex.system.telemetry.pipe_identity`), None when the runtime
                has no `pipe_id_key`.

        Returns:
            The started span, or None if no tracer records one, whether it is the trace root span, and whether it
            started on an orchestrator's workflow clock, which decides how its end is read.
        """
        tracer = TelemetryManagerAbstract.get_instance_tracer()
        if tracer is None:
            return PipeSpanStart(span=None, is_root_span=False, is_opened_in_workflow_code=False)

        pipeline_run_id = run_metadata.pipeline_run_id

        # Always use full pipe code - redaction is handled by exporters
        span_name = f"{self.pipe_type}: {self.code}"

        # For a run's first span: parent_otel_context.span_id is OTEL_VIRTUAL_ROOT_PARENT_SPAN_ID (1)
        # This ensures OTel uses our trace_id (INVALID_SPAN_ID=0 makes context invalid).
        # A run that joined its host's trace starts its first span under the host's span instead,
        # in the host's trace.
        # For child spans: parent_otel_context.span_id is the actual parent's span_id
        is_run_first_span = parent_otel_context.span_id == OTelConstants.OTEL_VIRTUAL_ROOT_PARENT_SPAN_ID
        parent_span_id: int
        if is_run_first_span and parent_otel_context.host_span_id is not None:
            parent_span_id = parent_otel_context.host_span_id
        else:
            parent_span_id = parent_otel_context.span_id
        # The run's first span is the root of the trace in Pipelex's own streams unless the run joined the span of a
        # pipe running in this process, which those streams receive: a nested run is a subtree of the enclosing one.
        # A root span carries `pipelex.run_root`, so the PostHog exporter leaves out a parent its stream never
        # receives, the virtual one or a host's, and only a root span writes Langfuse's trace-level attributes.
        is_root_span = is_run_first_span and not parent_otel_context.is_host_span_pipelex

        # Build all span attributes upfront with FULL (non-redacted) values
        # PostHog exporters will apply redaction based on their TelemetryRedactionConfig
        # Langfuse gets full data - users who configure Langfuse control their own data exposure
        span_attributes: dict[str, str | bool] = {
            # Pipelex-specific attributes (always full values, exporters redact as needed)
            PipelexSpanAttr.TRACE_NAME: parent_otel_context.trace_name,
            PipelexSpanAttr.TRACE_NAME_REDACTED: parent_otel_context.trace_name_redacted,
            PipelexSpanAttr.SPAN_CATEGORY: SpanCategory.PIPE,
            PipelexSpanAttr.PIPELINE_RUN_ID: pipeline_run_id,
            PipelexSpanAttr.PIPE_CATEGORY: self.pipe_category,
            PipelexSpanAttr.PIPE_TYPE: self.pipe_type,
            PipelexSpanAttr.PIPE_CODE: self.code,  # Full pipe code, exporter handles redaction
        }
        if is_root_span:
            span_attributes[PipelexSpanAttr.RUN_ROOT] = True

        # The run's own identity, so every exporter attributes the span to the caller
        # rather than to the process that happens to be running it.
        is_langfuse_enabled = TelemetryManagerAbstract.get_langfuse_enabled()
        span_attributes.update(make_run_identity_span_attributes(run_metadata=run_metadata, is_langfuse_enabled=is_langfuse_enabled))
        # The run's method, the pipe's stable identifier and the run's own pipe-code setting, for every exporter.
        span_attributes.update(make_run_method_span_attributes(run_metadata=run_metadata, pipe_id=pipe_id))

        # Langfuse-specific attributes: always send full data
        if is_langfuse_enabled:
            span_attributes.update(
                {
                    LangfuseSpanAttr.TRACE_NAME: parent_otel_context.trace_name,
                    LangfuseSpanAttr.RELEASE: get_package_version(),
                    LangfuseSpanAttr.OBSERVATION_TYPE: SpanCategory.PIPE,
                    LangfuseSpanAttr.OBSERVATION_PIPE_CATEGORY: self.pipe_category,
                    LangfuseSpanAttr.OBSERVATION_PIPE_TYPE: self.pipe_type,
                    LangfuseSpanAttr.OBSERVATION_PIPE_CODE: self.code,
                    LangfuseSpanAttr.OBSERVATION_PIPELINE_RUN_ID: pipeline_run_id,
                }
            )
            if self.description:
                span_attributes[LangfuseSpanAttr.OBSERVATION_DESCRIPTION] = self.description

            # For root span, also set trace-level metadata
            if is_root_span:
                # Set trace-level metadata (filterable in Langfuse UI)
                span_attributes[LangfuseSpanAttr.TRACE_PIPE_CODE] = self.code
                span_attributes[LangfuseSpanAttr.TRACE_PIPE_TYPE] = self.pipe_type
                span_attributes[LangfuseSpanAttr.TRACE_PIPE_CATEGORY] = self.pipe_category
                span_attributes[LangfuseSpanAttr.TRACE_PIPELINE_RUN_ID] = pipeline_run_id
                if self.description:
                    span_attributes[LangfuseSpanAttr.TRACE_DESCRIPTION] = self.description

        # The sampled flag the run carries: always set on a run of its own, the host's decision on a run that
        # joined the host's trace, so the tracer's parent-based sampler follows the host.
        parent_span_context = SpanContext(
            trace_id=parent_otel_context.trace_id,
            span_id=parent_span_id,
            is_remote=True,
            trace_flags=TraceFlags(TraceFlags.SAMPLED if parent_otel_context.is_sampled else TraceFlags.DEFAULT),
            trace_state=OtelFactory.make_trace_state(trace_state_header=parent_otel_context.trace_state),
        )
        parent_ctx = trace.set_span_in_context(NonRecordingSpan(parent_span_context))

        # Start span with attributes - OTel generates the span_id, we capture it after. In an orchestrator's replayable
        # workflow code, the id comes from the workflow's deterministic random and the start from its clock, so a replay
        # recomputes both; elsewhere the id is random and the start is the wall clock (see replay_safe_spans).
        # A start on the workflow's clock is what marks the span as opened in workflow code: its end, which may come
        # from a teardown where the probe can no longer tell, is read by that mark rather than by asking again.
        start_time_ns = pipe_span_start_time_ns()
        with opening_pipe_span():
            span = tracer.start_span(
                name=span_name,
                kind=SpanKind.INTERNAL,
                context=parent_ctx,
                attributes=span_attributes,
                start_time=start_time_ns,
            )
        # A tracer that records nothing, the no-op tracer `OTEL_SDK_DISABLED` hands out for one, gives back the
        # parent it was handed rather than a span of its own; that is no span, exactly as with no tracer.
        if span.get_span_context() == parent_span_context:
            return PipeSpanStart(span=None, is_root_span=False, is_opened_in_workflow_code=False)

        # Capture full input content for Langfuse, only on a span that records: one the sampler dropped, in a run the
        # host sampled out, would discard it, and serializing the inputs is the costly part of starting a span.
        if is_langfuse_enabled and span.is_recording():
            needed_input_names = set(self.needed_inputs().declared_names)
            needed_contents = [stuff.content for name in needed_input_names if (stuff := working_memory.get_optional_stuff(name)) is not None]
            inputs_json = make_span_content(
                capture=SpanContentCapture(is_captured=True),  # No truncation for Langfuse
                measure=lambda: count_written_characters(value=needed_contents),
                write=lambda: OtelFactory.make_inputs_json(working_memory=working_memory, needed_input_names=needed_input_names, max_length=None),
            )
            if inputs_json is not None:
                span.set_attribute(LangfuseSpanAttr.OBSERVATION_INPUT, inputs_json)
                if is_root_span:
                    span.set_attribute(LangfuseSpanAttr.TRACE_INPUT, inputs_json)

        return PipeSpanStart(span=span, is_root_span=is_root_span, is_opened_in_workflow_code=start_time_ns is not None)

    def _end_pipe_span_success(self, span: Span | None, *, pipe_output: PipeOutput, is_root_span: bool, is_opened_in_workflow_code: bool) -> None:
        """End the pipe's OTel span with success status. Safe to call if span is None.

        Args:
            span: The OTel span to end, or None if telemetry is disabled.
            pipe_output: The pipe output containing the result for telemetry capture.
            is_root_span: Whether this is the root span of the trace.
            is_opened_in_workflow_code: Whether the span started on an orchestrator's workflow clock.
        """
        if span is None:
            return
        # Only the pipe's real end exports its span: never a replay of workflow code that already ran it. A probe that
        # fails while asked leaves the span unexported and the pipe's success as it came.
        pipe_end = resolve_pipe_span_end(is_opened_in_workflow_code=is_opened_in_workflow_code)
        if not pipe_end.is_real_end:
            return

        # Always capture full output content for Langfuse, on a span that records it
        if TelemetryManagerAbstract.get_langfuse_enabled() and span.is_recording():
            produced = pipe_output.working_memory.get_optional_main_stuff()
            output_json = make_span_content(
                capture=SpanContentCapture(is_captured=True),  # No truncation for Langfuse
                measure=lambda: count_written_characters(value=produced.content) if produced is not None else 0,
                write=lambda: OtelFactory.make_output_json(pipe_output=pipe_output, max_length=None),
            )
            if output_json is not None:
                span.set_attribute(LangfuseSpanAttr.OBSERVATION_OUTPUT, output_json)

                # For root span, also set trace-level output
                if is_root_span:
                    span.set_attribute(LangfuseSpanAttr.TRACE_OUTPUT, output_json)

        span.set_attribute(PipelexSpanAttr.OUTCOME, SpanOutcome.SUCCESS)
        span.set_status(Status(StatusCode.OK))
        if TelemetryManagerAbstract.get_langfuse_enabled():
            span.set_attribute(LangfuseSpanAttr.OBSERVATION_OUTCOME, SpanOutcome.SUCCESS)
            if is_root_span:
                span.set_attribute(LangfuseSpanAttr.TRACE_OUTCOME, SpanOutcome.SUCCESS)
        span.end(end_time=pipe_end.end_time_ns)

    def _end_pipe_span_error(
        self,
        span: Span | None,
        *,
        error: BaseException,
        is_root_span: bool = False,
        is_opened_in_workflow_code: bool,
        is_tolerated: bool = False,
    ) -> None:
        """End the pipe's OTel span with error status. Safe to call if span is None.

        Args:
            span: The OTel span to end, or None if telemetry is disabled.
            error: The exception that caused the error.
            is_root_span: Whether this is the root span of the trace.
            is_opened_in_workflow_code: Whether the span started on an orchestrator's workflow clock.
            is_tolerated: Whether the pipe's output, declared `??`, tolerates the failure: the span still ends in error, and the
                trace it is the root of, which stands for the completed run, in success.
        """
        if span is None:
            return
        # Only the pipe's real end exports its span: never a replay of workflow code that already ran it, nor the
        # workflow code unwinding on an eviction or a retried workflow task, after which the pipe runs again. Asking
        # never replaces `error`, which the caller re-raises.
        pipe_end = resolve_pipe_span_end(is_opened_in_workflow_code=is_opened_in_workflow_code, error=error)
        if not pipe_end.is_real_end:
            return

        span.set_attribute(PipelexSpanAttr.OUTCOME, SpanOutcome.FAILURE)
        # Stamped on the clock the span ends on: the workflow's in workflow code, the wall clock (None) elsewhere.
        span.record_exception(error, timestamp=pipe_end.end_time_ns)
        span.set_status(Status(StatusCode.ERROR, str(error)))
        if TelemetryManagerAbstract.get_langfuse_enabled():
            span.set_attribute(LangfuseSpanAttr.OBSERVATION_OUTCOME, SpanOutcome.FAILURE)
            if is_root_span:
                span.set_attribute(LangfuseSpanAttr.TRACE_OUTCOME, SpanOutcome.SUCCESS if is_tolerated else SpanOutcome.FAILURE)
        span.end(end_time=pipe_end.end_time_ns)
