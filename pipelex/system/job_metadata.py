import operator
import re
from contextlib import AbstractContextManager
from datetime import datetime
from enum import StrEnum
from typing import Any, Self, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from pipelex.core.pipes.declared_count_bounds import DECLARED_ITEM_COUNT_CEILING
from pipelex.system.entry_file_reads import EntryFileRead
from pipelex.system.exceptions import RunParameterError
from pipelex.system.fetched_file_constraints import FetchedFileConstraints, constraints_on_held_files
from pipelex.system.run_extras import validate_run_extras
from pipelex.system.storage_scope import validate_read_scope, validate_storage_scope, validate_storage_scope_within_read_scope
from pipelex.system.telemetry.otel_context import OtelContext
from pipelex.system.template_bindings import TemplateBinding, TemplateBindingCheck, validate_template_bindings
from pipelex.system.trace_context import TraceContext
from pipelex.tools.log.log_context import LogContext, bind_log_context
from pipelex.tools.typing.pydantic_utils import empty_list_factory_of

# The one rule of an inbound request id, which the API server's middleware applies to an `X-Request-ID` header and a run
# applies to the id its host passes: a request id is echoed in a response header and written into log lines, plain and
# key=value alike, so it holds letters, digits, `_` and `-` alone, the characters of a ULID or a UUID. A space, a quote, an
# `=` or a `;` could forge a field in a key=value line or a parameter of a header, and a control character a whole line.
REQUEST_ID_MAX_LENGTH = 128
REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]+")


def is_valid_request_id(*, value: str) -> bool:
    """Whether `value` is a usable inbound request id: at most `REQUEST_ID_MAX_LENGTH` of the characters the rule allows.

    The rule is matched whole (`fullmatch`, which a final newline cannot slip past as it can a `$` anchor).
    """
    return len(value) <= REQUEST_ID_MAX_LENGTH and REQUEST_ID_PATTERN.fullmatch(value) is not None


def validate_request_id(*, value: str) -> str:
    """Return `value` if it is a usable inbound request id, else raise `RunParameterError`.

    The one statement of the constraint (`is_valid_request_id`), which `RunMetadata` applies at construction, a host
    entry point applies before it builds a run, and the API server's middleware applies to an inbound header, so all of
    them refuse exactly the same values.

    Raises:
        RunParameterError: the value is empty, longer than `REQUEST_ID_MAX_LENGTH`, or holds a character other than an
            ASCII letter or digit, `_` or `-`.
    """
    if len(value) > REQUEST_ID_MAX_LENGTH:
        msg = f"Invalid request_id: it has {len(value)} characters, and at most {REQUEST_ID_MAX_LENGTH} are allowed."
        raise RunParameterError(msg)
    if not is_valid_request_id(value=value):
        # The value is not quoted: it is the text the rule refuses to write into a log line.
        msg = (
            "Invalid request_id: expected one or more ASCII letters, digits, '_' or '-'. "
            "The value is echoed in headers and written into log lines, where any other character could forge a field."
        )
        raise RunParameterError(msg)
    return value


def validate_method_id(*, value: str) -> str:
    """Return `value` if it is a usable method id, else raise `RunParameterError`.

    A method id is the host's own opaque identifier of the stored method a run belongs to, and it rides every span and
    event of the run, so it is held to the request id's rule (`is_valid_request_id`): one to `REQUEST_ID_MAX_LENGTH`
    ASCII letters, digits, `_` or `-`, which covers the hosted platform's `mt_…` ids and a UUID alike. Applied by
    `RunMetadata` at construction, by `pipeline_run_setup` before the run causes anything, and by the API server at the
    wire.

    Raises:
        RunParameterError: the value is empty, too long, or holds another character.
    """
    if not is_valid_request_id(value=value):
        # The value is not quoted: it is the text the rule refuses to write into a log line.
        msg = f"Invalid method_id: expected one to {REQUEST_ID_MAX_LENGTH} ASCII letters, digits, '_' or '-'."
        raise RunParameterError(msg)
    return value


class SpecialPipelineId(StrEnum):
    """The reserved `pipeline_run_id` values, for runs that have no id of their own.

    Lives beside `JobMetadata` because `pipeline_run_id` is its field: this enum is that field's
    vocabulary, and `PipeOutput.pipeline_run_id` defaults to `UNTITLED` from here.
    """

    UNTITLED = "untitled"
    DRY_RUN_UNTITLED = "dry_run_untitled"


# The one rule of a run id, which `RunMetadata` applies at construction and every host seam that takes a run id applies
# before it builds a run (`PipelexMTHDSProtocol.execute`, `PipelexKernel.make`, the API server's run routes). A run id is
# a name as well as a correlation string: a local run's id becomes its storage scope, whose segments hold letters,
# digits, `_` and `-` alone (`pipelex.system.storage_scope`), and a host puts it in a URL path, a storage key, a workflow
# id and the library id. So it holds those characters alone, the characters of every id minted today (a bare `uuid4`,
# `run_<uuid4>`, `dry_run_<uuid4>`), and never a `SpecialPipelineId`, which would silently skip the run's cost report
# and take the reserved untitled library id.
PIPELINE_RUN_ID_MAX_LENGTH = 128
PIPELINE_RUN_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]+")


def validate_pipeline_run_id(*, value: str) -> str:
    """Return `value` if it is a usable run id, else raise `RunParameterError`.

    The one statement of the rule, matched whole (`fullmatch`, which a final newline cannot slip past), so every seam
    that takes a run id refuses exactly the same values.

    Raises:
        RunParameterError: the value is empty, longer than `PIPELINE_RUN_ID_MAX_LENGTH`, holds a character other than an
            ASCII letter or digit, `_` or `-`, or is one of the reserved `SpecialPipelineId` values.
    """
    if len(value) > PIPELINE_RUN_ID_MAX_LENGTH:
        msg = f"Invalid pipeline_run_id: it has {len(value)} characters, and at most {PIPELINE_RUN_ID_MAX_LENGTH} are allowed."
        raise RunParameterError(msg)
    if PIPELINE_RUN_ID_PATTERN.fullmatch(value) is None:
        # The value is not quoted: it is the text the rule refuses to write into a log line or a storage key.
        msg = (
            "Invalid pipeline_run_id: expected one or more ASCII letters, digits, '_' or '-'. "
            "A run id names the run's storage scope, its library and its URL, where any other character could escape them."
        )
        raise RunParameterError(msg)
    if value in {special_id.value for special_id in SpecialPipelineId}:
        msg = f"Invalid pipeline_run_id: '{value}' is reserved for runs that have no id of their own. Pass another id, or none to have one minted."
        raise RunParameterError(msg)
    return value


class JobCategory(StrEnum):
    MOCK_JOB = "mock_job"
    LLM_JOB = "llm_job"
    IMG_GEN_JOB = "img_gen_job"
    JINJA2_JOB = "jinja2_job"
    EXTRACT_JOB = "extract_job"
    SEARCH_JOB = "search_job"
    JUDGMENT_JOB = "judgment_job"
    TRANSCRIPTION_JOB = "transcription_job"
    SPEECH_GEN_JOB = "speech_gen_job"


class UnitJobId(StrEnum):
    LLM_GEN_TEXT = "llm_gen_text"
    LLM_GEN_OBJECT = "llm_gen_object"
    IMG_GEN_TEXT_TO_IMAGE = "img_gen_text_to_image"
    EXTRACT_PAGES = "extract_pages"
    SEARCH_SOURCED_ANSWER = "search_sourced_answer"
    SEARCH_STRUCTURED = "search_structured"
    JUDGMENT_ANSWER = "judgment_answer"
    TRANSCRIPTION_TRANSCRIBE = "transcription_transcribe"
    SPEECH_GEN_SPEAK = "speech_gen_speak"

    @property
    def model_kind(self) -> str:
        match self:
            case UnitJobId.LLM_GEN_TEXT | UnitJobId.LLM_GEN_OBJECT:
                return "LLM"
            case UnitJobId.IMG_GEN_TEXT_TO_IMAGE:
                return "ImgGen"
            case UnitJobId.EXTRACT_PAGES:
                return "Extract"
            case UnitJobId.SEARCH_SOURCED_ANSWER | UnitJobId.SEARCH_STRUCTURED:
                return "Search"
            case UnitJobId.JUDGMENT_ANSWER:
                return "Judgment"
            case UnitJobId.TRANSCRIPTION_TRANSCRIBE:
                return "Transcription"
            case UnitJobId.SPEECH_GEN_SPEAK:
                return "SpeechGen"


class RunMetadata(BaseModel):
    """Who is running, which run it is, where its bytes go, and what it belongs to.

    **The facts that are constant for a whole run**, split out from
    :class:`JobMetadata` — which mixes them with per-job facts that change at
    every step (``pipe_code``, ``pipe_run_id``, ``otel_context``,
    ``content_generation_job_id``). Grouping them says which is which: a copy
    made for a nested pipe replaces the job half and carries this half through
    unchanged.

    It also gives the run identity somewhere to live on a RESULT. A
    :class:`~pipelex.core.pipes.pipe_output.PipeOutput` carries the
    ``JobMetadata`` it was produced under, so a transport that offloads an
    oversized result to storage can key it inside the run's own namespace
    instead of at the root of a bucket.

    **Frozen**, so the field validators below are the last word on every value
    here rather than a check at construction that a later assignment undoes.
    Nothing ever needed to reassign one — these are the facts that are constant
    for a whole run, which is the definition this class exists to draw — and
    since telemetry began forwarding ``extras`` to a backend and
    composing ``storage_scope`` into storage keys, "validated at construction"
    has to mean "validated, full stop".

    **What the freeze does not close**, named here so nobody mistakes any of it
    for closed. Freezing refuses a REASSIGNMENT and nothing else, so an in-place
    edit of the mapping (``run_metadata.extras[k] = v``) still reaches
    a backend unvalidated, and pydantic's two deliberate bypasses —
    ``model_copy(update=...)`` and ``model_construct`` — still build an instance
    without running a validator. The runtime does none of the three, and a
    future consumer must not start: ``copy_with_update`` only ever carries
    already-validated values forward, and a value that arrives from request data
    is constructed here or not at all. Closing them properly means re-validating
    at the point of use, which would put a raise inside a span site, where
    telemetry must never break the app.
    """

    model_config = ConfigDict(frozen=True)

    user_id: str
    pipeline_run_id: str

    # Where every byte this run writes must land. Opaque to the runtime, which
    # composes `assets/`, `results/` and `payloads/` onto it and never parses it
    # — see `pipelex.system.storage_scope` for why the host's own concepts
    # (tenant, organization, method) deliberately do not cross this boundary.
    #
    # REQUIRED, with no default. It used to be derived from `user_id`, which
    # tied where the bytes live to who uploaded them — fine until two people
    # share the work, at which point the second one cannot read the first one's
    # files. A default here would let that coupling grow back silently, so a
    # caller with nothing to store must say so explicitly with
    # `DRY_RUN_STORAGE_SCOPE`.
    storage_scope: str

    # The prefix every storage key this run reads must lie under, and the
    # statement that it reads nothing from the local disk. Opaque like the
    # storage scope, which must lie under it, and supplied by the host — see
    # `pipelex.system.storage_scope` for why it is not derived from the storage
    # scope, and `pipelex.tools.uri.uri_read_scope` for the check.
    #
    # REQUIRED, with no default, for the storage scope's reason: a default on a
    # tenancy field is how a missing value becomes a present-looking one. Here
    # the present-looking value would be `None`, which reads everything, so a
    # host that forgot the field would open every key without a word. `None` is
    # the explicit statement that the run is unscoped: a local run, or a server
    # with a single tenant.
    read_scope: str | None

    # The method the run ran, recorded twice over (`wip/extra-files/design.md`, "The tree digest"): the digest of the
    # method tree its pipe was read from, which names its exact files and changes with any byte of them, and the
    # fingerprint of the run's library crate, the semantic identity of its concepts and pipes, which changes only with
    # their meaning. None when the run's pipe belongs to no tree, or when it was built from no crate.
    method_tree_digest: str | None = None
    crate_fingerprint: str | None = None

    # The host's own identifier of the stored method this run belongs to, such as the hosted platform's bare
    # catalog id (`mt_…`), or None when the run belongs to no stored method. Opaque to the runtime, which never
    # resolves it: telemetry sends it on every span of the run, and it is the first input of each pipe's stable
    # identifier (`pipelex.system.telemetry.pipe_identity`). Constrained by `validate_method_id`, the charset of a
    # request id, since it rides every span and event of the run.
    method_id: str | None = None

    # The full address of the published method package the run addressed (`github.com/acme/methods/invoices`), set by
    # a host that ran a method by its address, or None. Never sent anywhere: it is the method's identity behind each
    # pipe's stable identifier when the run carries no `method_id`.
    method_address: str | None = None

    # Whether this run's telemetry may carry its pipe codes, as the host states it for this run, overriding the
    # deployment's `custom_posthog.tracing.capture.pipe_codes`; None falls back to that setting. When set, it governs
    # the output class names too, which name the method's concepts as the pipe codes name its pipes. It rides the
    # spans as `pipelex.run.capture_pipe_codes`, so the exporter that redacts reads it from the span itself, in
    # whichever process the span was made (`pipelex.system.telemetry.pipe_identity`).
    capture_pipe_codes: bool | None = None

    # The most items the run's method may declare for one slot (`Concept[N]` or a step's `nb_output`), as the host stated
    # it for this run, such as the hosted plane from the caller's plan; None falls back to the deployment's
    # `[interpreter.method_limits] max_declared_item_count`. It rides here so it crosses a process boundary with the run:
    # every pipe run makes it the maximum in force while it runs (`pipelex.core.pipes.declared_item_count`), so the dry-run
    # mock builders of a worker bound themselves by the run's maximum, not by the worker's own configuration.
    max_declared_item_count: int | None = Field(default=None, ge=1, le=DECLARED_ITEM_COUNT_CEILING)

    # The API-inbound ``X-Request-ID`` (set by the dispatcher when an external
    # HTTP request enters Pipelex). Rides here so it crosses the Temporal
    # serialization boundary — every activity / workflow can correlate logs and
    # the resulting problem back to the originating request. Distinct
    # from :class:`pipelex.cogt.inference.error_classification.ProviderErrorMetadata.request_id`,
    # which is the *provider*-side request id (OpenAI ``x-request-id`` etc.) —
    # both can appear together when the API surfaces a provider failure.
    # Constrained at the wire-format boundary by `validate_request_id` (ASCII
    # letters, digits, `_` and `-`, max 128 chars) so an unsanitized upstream
    # value cannot inject a line, a field or a header parameter into the log
    # lines, the headers or the problem documents that carry it.
    request_id: str | None = None

    # The opaque labels the host attaches to this run. Never read by name;
    # telemetry forwards the whole mapping as the groups of each capture, and
    # an inference backend plugin may forward it to the service it calls
    # — see `pipelex.system.run_extras` for why the host's own concepts
    # (organization, tenant, plan tier) deliberately do not cross this boundary,
    # and for the charset and the size bound.
    #
    # It DEFAULTS, unlike `user_id` and `storage_scope` above, and the asymmetry
    # is the point: those two refuse to default because a missing identity once
    # became a present-looking one and a shared storage prefix. An absent label
    # creates no namespace and misattributes nothing — it only leaves the group
    # facet empty — so a caller with no labels to send says nothing.
    extras: dict[str, str] = Field(default_factory=dict)

    # The office templates the host binds, for this run, to the template roles its `PipeDocGen` steps name
    # (`template_role`), each as `{role_key, format, sha256}`. Host-computed, like the scopes: the host decides which file
    # plays a role for whoever runs the method, and the runtime only matches a step's role to a binding and reads the
    # file by its hash through the method file store, under `read_scope` — see `pipelex.system.template_bindings` for why
    # the host's own concepts (a brand, a kit, an organization) do not cross this boundary. Empty when the host binds
    # nothing, and every step naming a role then prints on its fallback.
    template_bindings: list[TemplateBinding] = Field(default_factory=empty_list_factory_of(TemplateBinding))

    # Run setup's verdict on each bound file for each step naming its role, which a step reads when it composes, in
    # whichever process that is. Runtime-computed, never the host's: a step whose binding no check judged falls back.
    template_binding_checks: list[TemplateBindingCheck] = Field(default_factory=empty_list_factory_of(TemplateBindingCheck))

    # Run setup's read of each file the caller gave, by the digest of its URL, with the type that read decided, which a
    # later judgment of the same file reuses, in whichever process that is, and which says that a file a step refuses was
    # the caller's rather than the method's (`pipelex.system.entry_file_reads`). Runtime-computed, never the host's.
    # `None` when no run setup prepared the run's files, such as a pipe run directly, whose files are all the caller's.
    entry_file_reads: list[EntryFileRead] | None = None

    @field_validator("template_bindings")
    @classmethod
    def _validate_template_bindings(cls, value: list[TemplateBinding]) -> list[TemplateBinding]:
        """Refuse a list binding two files to one role and format, or past its bound, at construction."""
        return validate_template_bindings(value=value)

    @field_validator("storage_scope")
    @classmethod
    def _validate_storage_scope(cls, value: str) -> str:
        """Refuse a scope that would escape its namespace, at construction.

        On the TYPE rather than at the call sites: the value becomes a storage
        key prefix, so a `..` or a leading slash in it is a traversal into
        another tenant's data. Validating here means every key the runtime
        derives is safe by construction. `model_copy` does NOT re-run
        validators, which is fine — `copy_with_update` only ever carries an
        already-validated scope forward, and nothing constructs a scope from
        request data after this point.
        """
        return validate_storage_scope(value=value)

    @field_validator("read_scope")
    @classmethod
    def _validate_read_scope(cls, value: str | None) -> str | None:
        """Refuse a read scope that is not a path-safe prefix, at construction."""
        if value is None:
            return None
        return validate_read_scope(value=value)

    @model_validator(mode="after")
    def _validate_storage_scope_within_read_scope(self) -> Self:
        """Refuse a run that could not read what it writes, at construction rather than at its first read."""
        validate_storage_scope_within_read_scope(storage_scope=self.storage_scope, read_scope=self.read_scope)
        return self

    @field_validator("pipeline_run_id")
    @classmethod
    def _validate_pipeline_run_id(cls, value: str) -> str:
        """Refuse a run id that could not name the run's storage scope, library or URL, at construction."""
        return validate_pipeline_run_id(value=value)

    @field_validator("request_id")
    @classmethod
    def _validate_request_id(cls, value: str | None) -> str | None:
        """Refuse a request id that would forge a log line, at construction."""
        if value is None:
            return None
        return validate_request_id(value=value)

    @field_validator("method_id")
    @classmethod
    def _validate_method_id(cls, value: str | None) -> str | None:
        """Refuse a method id that would forge a log line or a telemetry property, at construction."""
        if value is None:
            return None
        return validate_method_id(value=value)

    @field_validator("extras")
    @classmethod
    def _validate_run_extras(cls, value: dict[str, str]) -> dict[str, str]:
        """Refuse a mapping the runtime could not safely forward, at construction.

        On the TYPE for the same reason as `storage_scope`: the value is caller
        data that ends up quoted into log lines and handed to a telemetry
        backend, so a newline in it forges a log line and an unbounded mapping
        is an unbounded capture payload. Validating here means a mapping that
        ARRIVED through construction is safe, which is the case that matters:
        every mapping crossing the wire or a call site is built here.

        The guarantee stops at construction, and deliberately so. The model is
        frozen, so reassigning the field raises — but freezing does not reach
        inside the mapping, and mutating it in place
        (`run_metadata.extras[k] = v`) still bypasses this validator.
        See the class docstring for that hole and for pydantic's two others.
        Nothing in the runtime mutates the mapping after construction; a future
        consumer that forwards it must not start.
        """
        return validate_run_extras(value=value)


class JobMetadata(BaseModel):
    # The run-constant half: who, which run, where its bytes go, which request
    # started it. Nested rather than flattened so a copy for a nested pipe can
    # carry it through untouched while replacing the per-job fields below.
    run_metadata: RunMetadata

    pipe_code: str | None = None

    # The stable identifier of the running pipe (`pipelex.system.telemetry.pipe_identity`), set where its span starts
    # so the inference spans it makes, in this process or in a worker's activity, carry the same value. None when the
    # pipe opened no span or the runtime has no `pipe_id_key`.
    pipe_id: str | None = None

    # Per-process Pipelex session id (``Config.session_id``) captured at the
    # submitter dispatch boundary. Inheriting it through ``JobMetadata`` lets
    # the Temporal observability helpers stay pure functions of the workflow
    # input — replay on a different worker no longer changes the value and
    # so cannot cause a non-determinism mismatch on child-workflow starts.
    session_id: str | None = None

    # Business ID for the current pipe execution (16-char hex string).
    # Always set during pipe runs for tracking purposes.
    pipe_run_id: str | None = None

    # OTel context with precomputed trace/span IDs. None when telemetry is disabled.
    otel_context: OtelContext | None = None

    # Per-execution trace context carrying the shared node tree for both the graph
    # (node/edge) and usage (cost) event streams. None when neither stream is enabled.
    trace_context: TraceContext | None = None

    content_generation_job_id: str | None = None
    unit_job_id: UnitJobId | None = None
    job_category: JobCategory | None = None

    started_at: datetime | None = Field(default_factory=datetime.now)
    completed_at: datetime | None = None

    # What the files this job fetches from http(s) addresses are held to: the file formats of the slots of the pipe
    # running and of every pipe enclosing it, the outermost first (`pipelex.system.fetched_file_constraints`). Each
    # pipe adds its own where it starts. The process that fetches puts them in force
    # (`pipelex.pipe_machinery.received_file_formats.checking_fetched_files`). Left out of a dump when there is none.
    fetched_file_constraints: FetchedFileConstraints = Field(default=(), exclude_if=operator.not_)

    @property
    def duration(self) -> float | None:
        if self.started_at is not None and self.completed_at is not None:
            return (self.completed_at - self.started_at).total_seconds()
        return None

    def log_context(self) -> AbstractContextManager[LogContext]:
        """Bind this job's identifiers onto every record emitted inside the block.

        The one spelling of the binding: ``request_id`` and ``pipeline_run_id`` from the run half,
        ``pipe_run_id`` from the job half. It merges over whatever is already bound, so an identifier
        this metadata does not carry (a submission's ``pipe_run_id``, a run with no ``request_id``)
        inherits the enclosing binding rather than clearing it, and the previous binding comes back
        when the block exits. ``PipeRun.run`` binds a direct-mode run through it, and every kernel
        function that takes a ``job_metadata`` binds its step through it.
        """
        return bind_log_context(
            request_id=self.run_metadata.request_id,
            pipeline_run_id=self.run_metadata.pipeline_run_id,
            pipe_run_id=self.pipe_run_id,
        )

    def for_child_at(self, *, segment: str) -> "JobMetadata":
        """A copy of this metadata for a pipe a controller runs, naming that pipe's place under the controller.

        The segment rides on the trace context, beside the controller's own invocation path, and the pipe's start
        derives its path from the two (see ``TraceContext.invocation_path``). Without a trace context there is no
        path to derive, so the metadata is returned as it is.

        Args:
            segment: The pipe's segment under its controller, from ``pipelex.system.invocation_path``.
        """
        if self.trace_context is None:
            return self
        return self.model_copy(update={"trace_context": self.trace_context.with_child_segment(segment=segment)})

    def with_constraints_on_files_of(self, *, payload: Any) -> "JobMetadata":
        """This metadata with the constraints on the files `payload` holds alone, or itself when that is all of them.

        Called where a part of the run is handed to a call of its own, such as a batch's branch or a transported
        function, so the constraints on the run's other files do not travel with each.
        """
        held = constraints_on_held_files(constraints=self.fetched_file_constraints, payload=payload)
        if len(held) == len(self.fetched_file_constraints):
            return self
        return self.model_copy(update={"fetched_file_constraints": held})

    def copy_with_update(
        self,
        *,
        otel_context: OtelContext | None,
        trace_context: TraceContext | None = None,
        **updates: Any,
    ) -> "JobMetadata":
        """Create a copy of this metadata with updates applied.

        Args:
            otel_context: OTel context to set on the copy. Always set explicitly
                because it's computed fresh per pipe run and should replace the parent's context
                (even when None, e.g. in dry mode or when tracing is disabled).
            trace_context: Per-execution trace context (graph + usage streams) to set on
                the copy. If None, inherits from the current context (unlike otel_context).
            **updates: Fields to update on the copy.
        """
        # trace_context defaults to current value if not provided (inheritance)
        effective_trace_context = trace_context if trace_context is not None else self.trace_context
        return self.model_copy(
            deep=True,
            update={
                "otel_context": otel_context,
                "trace_context": effective_trace_context,
                **updates,
            },
        )


AssignmentType = TypeVar("AssignmentType", bound=BaseModel)


def assignment_with_its_own_constraints(*, assignment: AssignmentType) -> AssignmentType:
    """The assignment, its job's metadata holding the constraints on the files the assignment itself holds and no other.

    A host that sends a leaf to another process calls it on whatever it sends, in the one place its leaves leave from,
    so a leaf that fetches nothing carries no constraint and one that fetches a file carries that file's. Left out, the
    leaf carries every constraint of its pipe: the call is larger, and its files are judged the same.

    The metadata is found in the assignment's own fields or in those of an assignment it nests, as a structured
    generation nests the one of its model call. The assignment is returned as it is when nothing changes, and copied
    otherwise, never changed in place.

    Args:
        assignment: A leaf's assignment, or any model holding a `JobMetadata`.
    """
    constraints = _constraints_of(model=assignment)
    if not constraints:
        return assignment
    held = constraints_on_held_files(constraints=constraints, payload=assignment)
    if len(held) == len(constraints):
        return assignment
    return _with_constraints(model=assignment, constraints=held)


def _constraints_of(*, model: BaseModel) -> FetchedFileConstraints:
    """The constraints of the first job's metadata the model holds, in its own fields or a nested model's."""
    for value in vars(model).values():
        if isinstance(value, JobMetadata):
            return value.fetched_file_constraints
    for value in vars(model).values():
        if isinstance(value, BaseModel) and (constraints := _constraints_of(model=value)):
            return constraints
    return ()


def _with_constraints(*, model: AssignmentType, constraints: FetchedFileConstraints) -> AssignmentType:
    """A copy of the model whose jobs' metadata, its own or a nested model's, hold `constraints`."""
    update: dict[str, Any] = {}
    for name, value in vars(model).items():
        if isinstance(value, JobMetadata):
            update[name] = value.model_copy(update={"fetched_file_constraints": constraints})
        elif isinstance(value, BaseModel) and _constraints_of(model=value):
            update[name] = _with_constraints(model=value, constraints=constraints)
    return model.model_copy(update=update)
