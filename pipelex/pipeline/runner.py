from __future__ import annotations

from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from mthds.protocol.models import ModelCategory as MthdsModelCategory
from mthds.protocol.models import ModelDeck as MthdsModelDeck
from mthds.protocol.models import ModelInfo as MthdsModelInfo
from mthds.protocol.models import VersionInfo
from mthds.protocol.problem.registry import CoreCode
from mthds.protocol.protocol import PROTOCOL_VERSION, MTHDSProtocol
from pydantic import Field, ValidationError
from typing_extensions import override

from pipelex.base_exceptions import PipelexError
from pipelex.cogt.models.model_listing import ModelCategory, list_models
from pipelex.config import get_config
from pipelex.core.pipes.declared_item_count_scope import validate_max_declared_item_count
from pipelex.errors.security_event import emit_security_event, emit_security_event_for_run
from pipelex.errors.unsupported_reasons import METHOD_FILES_UNSUPPORTED_REASON
from pipelex.graph.graph_tracer_manager import GraphTracerManager
from pipelex.interpreter_hub import (
    clear_current_library,
    get_current_library_id_or_none,
    get_library_manager,
    get_pipe_run,
    get_pipeline_manager,
    set_current_library,
)
from pipelex.pipe_run.exceptions import AsyncExecutionNotEnabledError
from pipelex.pipe_run.pipe_run_params import validate_max_loop_turns
from pipelex.pipeline.exceptions import PipeExecutionError, PipelineExecutionError
from pipelex.pipeline.method_sources import set_method_sources_on_output
from pipelex.pipeline.pipeline_response import PipelexRunResultExecute, PipelexRunResultStart, RunState
from pipelex.pipeline.pipeline_run_setup import pipeline_run_setup
from pipelex.pipeline.request_exceptions import PipelexRequestError
from pipelex.pipeline.validate_in_process import validate_bundles_in_process
from pipelex.runtime_hub import get_report_delegate, get_telemetry_manager
from pipelex.system.caller_identity import CallerIdentity
from pipelex.system.job_metadata import validate_method_id, validate_pipeline_run_id, validate_request_id
from pipelex.system.storage_scope import LOCAL_STORAGE_SCOPE, LOCAL_USER_ID
from pipelex.system.telemetry.events import EventName, EventProperty, Outcome
from pipelex.system.template_bindings import TemplateBinding, validate_template_bindings
from pipelex.system.usage_stats.usage_stats_contract import UsageStatsMethodSource
from pipelex.system.usage_stats.usage_stats_runs import method_source_scope
from pipelex.tools.typing.pydantic_utils import format_validation_error_without_input

if TYPE_CHECKING:
    import asyncio
    from collections.abc import Mapping

    from mthds.method_tree.file_entry import MethodFiles
    from mthds.protocol.pipe_output import VariableMultiplicity
    from mthds.protocol.pipeline_inputs import PipelineInputs
    from mthds.protocol.working_memory import WorkingMemoryAbstract

    from pipelex.core.memory.working_memory import WorkingMemory
    from pipelex.core.pipes.pipe_output import PipeOutput
    from pipelex.libraries.method_tree_listing import MethodTreeListing
    from pipelex.pipe_run.delivery_assignment import DeliveryAssignment
    from pipelex.pipe_run.pipe_job import PipeJob
    from pipelex.pipe_run.pipe_run_protocol import PipeRunProtocol
    from pipelex.pipeline.validation_report import PipelexValidationReport
    from pipelex.system.configuration.configs import PipelineExecutionConfig
    from pipelex.system.pipe_run_mode import PipeRunMode


class PipelexModelDeck(MthdsModelDeck):
    """Pipelex's model deck — the protocol base plus this implementation's
    routing metadata (aliases, waterfalls), keyed by model category.

    The routing extensions are category-scoped on purpose: the same alias name
    (e.g. `default-small`) legitimately exists in several categories pointing at
    different models, so a flat map would silently lose entries on collision.
    """

    aliases: dict[str, dict[str, str]] = Field(default_factory=dict)
    waterfalls: dict[str, dict[str, list[str]]] = Field(default_factory=dict)


def _protocol_category_of(*, listing_category: ModelCategory) -> MthdsModelCategory:
    """The protocol's model category a category this runtime serves is listed under in `models`.

    The match is exhaustive on purpose, with no default arm. A runner must never put a value the
    protocol does not define in a deck entry's `type`, so a family this runtime adds that the
    protocol has no category for has no arm to write here, and the type checker stops at this
    function until someone decides where the family goes: its presets would then be reported under
    an extension property `PipelexModelDeck` adds for them, the way its aliases and waterfalls
    already travel under the category-keyed routing extensions, and never under an invented
    category.

    Args:
        listing_category: A category of the model listing.

    Returns:
        The protocol category of the same settings family.
    """
    match listing_category:
        case ModelCategory.LLM:
            return MthdsModelCategory.LLM
        case ModelCategory.EXTRACT:
            return MthdsModelCategory.EXTRACT
        case ModelCategory.IMG_GEN:
            return MthdsModelCategory.IMG_GEN
        case ModelCategory.SEARCH:
            return MthdsModelCategory.SEARCH
        case ModelCategory.JUDGMENT:
            return MthdsModelCategory.JUDGMENT
        case ModelCategory.TRANSCRIPTION:
            return MthdsModelCategory.TRANSCRIPTION
        case ModelCategory.SPEECH_GEN:
            return MthdsModelCategory.SPEECH_GEN


def _listing_category_of(*, protocol_category: MthdsModelCategory) -> ModelCategory:
    """The model listing's category a protocol `?type=` filter selects.

    Exhaustive like its inverse: a category a later protocol release adds stops the type checker
    here when the `mthds` pin moves, rather than surfacing as a `ValueError` on the first request
    that filters on it.

    Args:
        protocol_category: A category of the protocol's model list.

    Returns:
        The model listing's category of the same settings family.
    """
    match protocol_category:
        case MthdsModelCategory.LLM:
            return ModelCategory.LLM
        case MthdsModelCategory.EXTRACT:
            return ModelCategory.EXTRACT
        case MthdsModelCategory.IMG_GEN:
            return ModelCategory.IMG_GEN
        case MthdsModelCategory.SEARCH:
            return ModelCategory.SEARCH
        case MthdsModelCategory.JUDGMENT:
            return ModelCategory.JUDGMENT
        case MthdsModelCategory.TRANSCRIPTION:
            return ModelCategory.TRANSCRIPTION
        case MthdsModelCategory.SPEECH_GEN:
            return ModelCategory.SPEECH_GEN


class PipelexVersionInfo(VersionInfo):
    """Pipelex's version handshake — the protocol base plus this
    implementation's identification.
    """

    implementation: str
    implementation_version: str
    runtime_version: str | None = None
    # Whether this runner keeps a blob store and serves the MTHDS protocol's blob routes, `POST /blobs/missing` and
    # `PUT /blobs/{sha256}`, so a sender may name a file of `files` by its hash. A runtime in process keeps none.
    blob_store: bool = False


_VALIDATE_EXTRA_GRAPH_PIPE_CODE = "graph_pipe_code"


def _extract_validate_graph_pipe_code(extra: dict[str, Any] | None) -> str | None:
    """Parse local Pipelex validate extension args."""
    if not extra:
        return None
    unknown_keys = sorted(key for key in extra if key != _VALIDATE_EXTRA_GRAPH_PIPE_CODE)
    if unknown_keys:
        msg = f"The local runtime defines no extension args for: {unknown_keys}."
        raise PipelexRequestError(msg, field="extra", unsupported_reason="unknown_validate_extension_args")
    graph_pipe_code = extra.get(_VALIDATE_EXTRA_GRAPH_PIPE_CODE)
    if graph_pipe_code is not None and not isinstance(graph_pipe_code, str):
        msg = f"validate extra '{_VALIDATE_EXTRA_GRAPH_PIPE_CODE}' must be a string when provided."
        raise PipelexRequestError(msg, field=f"extra.{_VALIDATE_EXTRA_GRAPH_PIPE_CODE}")
    if graph_pipe_code is not None and not graph_pipe_code.strip():
        msg = f"validate extra '{_VALIDATE_EXTRA_GRAPH_PIPE_CODE}' must not be blank when provided."
        raise PipelexRequestError(msg, field=f"extra.{_VALIDATE_EXTRA_GRAPH_PIPE_CODE}")
    return graph_pipe_code


def refuse_method_files(*, files: MethodFiles | None) -> None:
    """Refuse a method given as the protocol's `files` map, which this runtime does not take yet.

    The protocol's run and validate operations take the method as `files`, a map from tree path to file entry. This
    runtime takes it as `mthds_contents`, the bundles' contents, or as the method trees of its library directories, and
    refuses the map before anything is set up, rather than running something other than what was sent. An empty map is
    no method and is not refused here.

    Raises:
        PipelexRequestError: If `files` holds a file, coded `request.unsupported`.
    """
    if not files:
        return
    msg = "The local runtime takes a method as its bundles' contents (mthds_contents) or as its library directories, not as the protocol's files map."
    raise PipelexRequestError(msg, field="files", unsupported_reason=METHOD_FILES_UNSUPPORTED_REASON)


class PipelexMTHDSProtocol(MTHDSProtocol["PipeOutput"]):
    """Pipelex implementation of the mthds MTHDSProtocol.

    Adapts pipelex pipeline execution to the mthds protocol interface.
    Pipelex-specific configuration (library directories, run mode, etc.)
    is provided at construction time.
    """

    def __init__(
        self,
        *,
        library_id: str | None = None,
        library_dirs: list[str] | None = None,
        bundle_uris: list[str] | None = None,
        pipe_run_mode: PipeRunMode | None = None,
        is_mock_usage: bool = False,
        # A local run has exactly one user and no tenancy, so these say "local"
        # rather than being derived from each other or defaulted deep in the
        # call stack. `pipeline_run_setup` requires both, but this protocol
        # always forwards its own, so a multi-tenant host building it must pass
        # its own identity here, and its read scope below.
        user_id: str = LOCAL_USER_ID,
        storage_scope: str = LOCAL_STORAGE_SCOPE,
        # Unscoped reads, which is the truth on a laptop: the run may read any
        # stored key and any local file. A host that serves more than one tenant
        # passes its own prefix, beside its own storage scope.
        read_scope: str | None = None,
        # Opaque labels the host attaches to every run this protocol starts.
        # No local default: a laptop belongs to no organization, and inventing
        # a label here would put every such run into one shared entity.
        extras: dict[str, str] | None = None,
        # The host's own id of the stored method the runs belong to, the address of the published package they run,
        # and the host's pipe-code setting for them, each None when the host has nothing to say: telemetry sends the
        # method id on every span, the id and the address are the method's identity behind each pipe's `pipe_id`, and
        # the setting overrides the deployment's (`pipeline_run_setup` says what each is). Refused here when malformed.
        method_id: str | None = None,
        method_address: str | None = None,
        capture_pipe_codes: bool | None = None,
        execution_config: PipelineExecutionConfig | None = None,
        # The pipe run to hand each job to instead of the hub's, such as one handing it to an orchestrator outside this
        # process: the job carries no method file's bytes, its crate naming each tree by digest.
        pipe_run: PipeRunProtocol | None = None,
        inputs_base_dir: Path | None = None,
        # Whose `library_dirs` are: the caller's own on a local CLI run, so a refusal while loading
        # them is the caller's invalid bundle; a host's own otherwise, loaded untranslated. See
        # `acquire_library`.
        library_dirs_are_callers: bool = False,
        # Directories laid out like `.mthds/methods/` holding the method packages a caller ships with the contents it
        # runs, searched first for an address-based reference and never written. A run reads them, and so does the
        # validation of a method directory; the validation of contents does not, and resolves such a reference through
        # the installed stores and fetch-on-miss only.
        methods_dirs: list[Path] | None = None,
        # The files a caller submits with the contents it runs or validates that their steps read, such as a
        # PipeDocGen step's `template_file`, keyed by canonical bundle-relative path (`canonical_submitted_files`).
        # A bundle loaded from a directory reads the files of its method tree instead.
        submitted_files: Mapping[str, bytes] | None = None,
        # The most items a method this protocol runs or validates may declare for one slot (`Concept[N]` or a step's
        # `nb_output`), as the host states it, such as a hosted plane from the caller's plan; None keeps the
        # deployment's `[interpreter.method_limits] max_declared_item_count`. Refused here when no runtime may set it.
        max_declared_item_count: int | None = None,
        # The most turns a run this protocol starts may take round one loop of its method, as the host states it, such as
        # a hosted plane from the caller's plan; None keeps the deployment's `[interpreter.pipe_run] max_loop_turns`.
        # Refused here when below one.
        max_loop_turns: int | None = None,
        # The office templates the host binds, for each run, to the template roles its `PipeDocGen` steps name, as
        # `{role_key, format, sha256}` (`pipelex.system.template_bindings`); None binds none. Refused here when malformed.
        template_bindings: list[TemplateBinding] | None = None,
    ):
        self.library_id = library_id
        self.library_dirs = library_dirs
        self.library_dirs_are_callers = library_dirs_are_callers
        self.methods_dirs = methods_dirs
        self.submitted_files = submitted_files
        self.bundle_uris = bundle_uris
        self.pipe_run_mode = pipe_run_mode
        self.is_mock_usage = is_mock_usage
        self.user_id = user_id
        self.storage_scope = storage_scope
        self.read_scope = read_scope
        self.extras = extras
        self.method_id = validate_method_id(value=method_id) if method_id is not None else None
        self.method_address = method_address
        self.capture_pipe_codes = capture_pipe_codes
        self.max_declared_item_count = (
            validate_max_declared_item_count(value=max_declared_item_count) if max_declared_item_count is not None else None
        )
        self.max_loop_turns = validate_max_loop_turns(value=max_loop_turns) if max_loop_turns is not None else None
        self.template_bindings = validate_template_bindings(value=template_bindings or [])
        self.execution_config = execution_config
        self._pipe_run = pipe_run
        # Directory that bare relative local file paths in `inputs` resolve against (Smart Inputs
        # D3). Set by a CLI to the inputs file's parent; None for API/SDK callers (absolute urls).
        self.inputs_base_dir = inputs_base_dir
        self._running_tasks: dict[str, asyncio.Task[PipeOutput]] = {}

    @property
    def caller_identity(self) -> CallerIdentity:
        """The caller this protocol works for: the user and the groups every run it starts states.

        What a validation is attributed to, since a validation is not a run and has no
        `RunMetadata` of its own to carry them. A local runtime states `LOCAL_USER_ID`,
        which telemetry never attributes to a person, so a local validation still reports
        under the stream's fallback.
        """
        return CallerIdentity.make_from_host(user_id=self.user_id, extras=self.extras)

    def _method_source(self, *, mthds_contents: list[str] | None) -> UsageStatsMethodSource:
        """Where the method this runner runs came from, as far as the runner can tell, for the run's usage statistics.

        A caller that knows better, a CLI resolving an installed method or an address, declares it first and wins.
        """
        if mthds_contents:
            return UsageStatsMethodSource.INLINE_SOURCE
        if self.bundle_uris or self.library_dirs:
            return UsageStatsMethodSource.LOCAL_BUNDLE
        return UsageStatsMethodSource.OTHER

    @override
    async def execute(
        self,
        pipe_code: str | None = None,
        files: MethodFiles | None = None,
        inputs: PipelineInputs | WorkingMemoryAbstract[Any] | None = None,
        output_name: str | None = None,
        output_multiplicity: VariableMultiplicity | None = None,
        dynamic_output_concept_ref: str | None = None,
        extra: dict[str, Any] | None = None,
        *,
        mthds_contents: list[str] | None = None,
        delivery_assignment: DeliveryAssignment | None = None,
        request_id: str | None = None,
        tree_listing: MethodTreeListing | None = None,
        pipeline_run_id: str | None = None,
    ) -> PipelexRunResultExecute:
        """Execute a pipeline and wait for its completion.

        This method executes a pipe and returns its output. Unlike ``start``,
        this method waits for the pipe execution to complete before returning.

        Pipelex-specific configuration (library directories, run mode, etc.) is provided
        at construction time via the ``PipelexMTHDSProtocol`` constructor.

        Parameters
        ----------
        pipe_code:
            Code identifying the pipe to execute. Required when ``mthds_contents`` is not
            provided. When both ``mthds_contents`` and ``pipe_code`` are provided, the
            specified pipe from the MTHDS contents will be executed (overriding any
            ``main_pipe`` defined in the contents).
        files:
            The protocol's run source, the method as a map from tree path to file entry,
            which this runtime does not take yet: a map holding a file is refused with a
            ``PipelexRequestError`` coded ``request.unsupported`` (``refuse_method_files``).
        mthds_contents:
            List of MTHDS bundle contents as strings, this runtime's own run source. The pipe
            to execute is determined by ``pipe_code`` (if provided) or the ``main_pipe``
            property in the content. Can be combined with ``library_dirs`` to load additional
            definitions.
        inputs:
            Inputs passed to the pipeline. Can be either a ``PipelineInputs`` dictionary
            or a ``WorkingMemory`` instance.
        output_name:
            Name of the output slot to write to.
        output_multiplicity:
            Output multiplicity specification.
        dynamic_output_concept_ref:
            Override the dynamic output concept ref.
        extra:
            Rejected — the local runtime defines no extension args. Extension
            args are server-specific; pass them to the server that defines them.
        delivery_assignment:
            Internal delivery hook used by the API layer (in-process, not a
            wire extension).
        request_id:
            The inbound request id the host is serving, put on the run's
            ``RunMetadata.request_id`` so every log line of the run, on
            whichever worker runs it, and the run's error reports carry it.
            An in-process host hook, like ``delivery_assignment``, not a wire
            extension. It must be one to 128 ASCII letters, digits, ``_``
            or ``-`` (``validate_request_id``): any other value is the host's
            bug, refused with a ``RunParameterError`` before the run is set up.
        tree_listing:
            The listing of the method trees this run reads, when the caller
            listed them before the run, such as a CLI that resolved the
            folder or the bundle file it runs, or a server that checked the
            requirements of the method it holds: the run loads each tree from
            it rather than listing it again, so one listing serves the whole
            run and the tree whose digest the run records is the tree it
            loaded. A listing serves one run: pass a new one to each
            ``execute``, since the files may change between two runs.
            ``None`` lists the trees for this run.
        pipeline_run_id:
            The run's id, when the host chose it, as ``start`` takes it: the run
            is registered under it with the runner's ``user_id``, and a run of the
            same ``user_id`` still in flight under the same id refuses this one with ``pipelex.run.already_exists``. ``None`` lets
            the runtime generate one. An in-process host hook, like
            ``delivery_assignment``. It must be one to 128 ASCII letters,
            digits, ``_`` or ``-``, and neither ``untitled`` nor
            ``dry_run_untitled`` (``validate_pipeline_run_id``): any other value
            is the host's bug, refused with a ``RunParameterError`` before the
            run is set up.

        Returns:
        -------
        PipelexRunResultExecute
            The pipeline execution response wrapping the pipe output, including
            pipeline run ID, timestamps, and pipeline state. If ``generate_graph``
            was True, the execution graph is available in the pipe output's
            ``graph_spec``.

        """
        refuse_method_files(files=files)
        if extra:
            msg = f"The local runtime defines no extension args; got {sorted(extra)}."
            raise PipelexRequestError(msg, field="extra", unsupported_reason="extension_args_on_local_execute")
        # Refused here, before the `try`: `RunMetadata` would refuse it inside the setup, where the
        # `ValidationError` arm below would report the host's bug as the caller's invalid input.
        if request_id is not None:
            validate_request_id(value=request_id)
        if pipeline_run_id is not None:
            validate_pipeline_run_id(value=pipeline_run_id)

        created_at = datetime.now(UTC).isoformat()

        # Use provided config or get default
        execution_config = self.execution_config or get_config().interpreter.pipeline_execution

        # Cast inputs: the protocol accepts WorkingMemoryAbstract but pipelex expects WorkingMemory
        pipelex_inputs: PipelineInputs | WorkingMemory | None = cast("PipelineInputs | WorkingMemory | None", inputs)

        properties: dict[EventProperty, Any]
        # These variables are set in pipeline_run_setup and needed in finally/except blocks
        resolved_pipeline_run_id: str | None = None
        library_id_resolved: str | None = None
        pipe_job: PipeJob | None = None
        # Capture the caller's outer current-library before pipeline_run_setup overwrites it with the
        # run library, so the finally can restore it instead of clobbering it (mirrors pipeline_run_setup's
        # own error-path restore).
        prev_library_id = get_current_library_id_or_none()
        try:
            pipe_job, resolved_pipeline_run_id, library_id_resolved = await pipeline_run_setup(
                execution_config=execution_config,
                library_id=self.library_id,
                library_dirs=self.library_dirs,
                pipe_code=pipe_code,
                mthds_contents=mthds_contents,
                bundle_uris=self.bundle_uris,
                inputs=pipelex_inputs,
                output_name=output_name,
                output_multiplicity=output_multiplicity,
                dynamic_output_concept_ref=dynamic_output_concept_ref,
                pipe_run_mode=self.pipe_run_mode,
                is_mock_usage=self.is_mock_usage,
                user_id=self.user_id,
                storage_scope=self.storage_scope,
                read_scope=self.read_scope,
                extras=self.extras,
                method_id=self.method_id,
                method_address=self.method_address,
                capture_pipe_codes=self.capture_pipe_codes,
                max_declared_item_count=self.max_declared_item_count,
                max_loop_turns=self.max_loop_turns,
                template_bindings=self.template_bindings,
                inputs_base_dir=self.inputs_base_dir,
                library_dirs_are_callers=self.library_dirs_are_callers,
                methods_dirs=self.methods_dirs,
                submitted_files=self.submitted_files,
                pipeline_run_id=pipeline_run_id,
                request_id=request_id,
                tree_listing=tree_listing,
            )
            effective_pipe_run = self._pipe_run or get_pipe_run()
            with method_source_scope(source=self._method_source(mthds_contents=mthds_contents)):
                pipe_output = await effective_pipe_run.run(pipe_job, delivery_assignment=delivery_assignment)
            # An output a remote orchestrator's worker produced reaches this process without the method's files, which
            # this process loaded.
            set_method_sources_on_output(pipe_output=pipe_output, entry_pipe=pipe_job.pipe)
        except PipelexError as exc:
            # If pipe_job is None, the error occurred during pipeline_run_setup, before the job existed:
            # it is not a run failure, and it propagates untouched. A security refusal raised there, in this
            # process, logs its security event here.
            if pipe_job is None:
                emit_security_event(error=exc, request_id=request_id, extras=self.extras)
                raise
            # A refusal raised during the run is logged in the process that raised it, by whoever saw it first: `PipeRun`
            # logged one its run raised in this process, and a remote orchestrator's worker one raised there, whose
            # failure reaches this process rebuilt from its report and marked by the orchestrator that rebuilt it. Either
            # way it is reported, and this logs nothing. What is left is a refusal raised in this process that the pipe
            # run did not log, such as an input URL the SSRF guard refused while a remote pipe run uploaded the inputs
            # before it dispatched: it is logged here, naming the run, and the handler above logs it no more.
            emit_security_event_for_run(error=exc, run_metadata=pipe_job.job_metadata.run_metadata)
            properties = {
                EventProperty.PIPELINE_RUN_ID: resolved_pipeline_run_id,
                EventProperty.PIPE_TYPE: pipe_job.pipe.pipe_type,
                EventProperty.PIPELINE_OUTCOME: Outcome.FAILURE,
            }
            get_telemetry_manager().track_event(
                event_name=EventName.PIPELINE_COMPLETE,
                properties=properties,
                run_metadata=pipe_job.job_metadata.run_metadata,
            )
            # Every failure of the run, whether a pipe's (located by its router as a PipeRouterError)
            # or one raised around the pipes (a bridge, a delivery), wrapped into the one class hosts
            # catch. The location comes from the failure's cause chain: the live pipe_stack has
            # fully unwound by now.
            raise PipelineExecutionError.make_for_run_failure(
                failure=exc,
                run_mode=pipe_job.pipe_run_params.run_mode,
                entry_pipe_code=pipe_job.pipe.code,
                output_name=pipe_job.output_name,
            ) from exc
        except ValidationError as exc:
            # The run's inputs are the caller's data: the message names why they failed, never their values. Each site
            # that validates an input into a known class refuses it there, located by that class's schema; a refusal
            # that reaches this arm came from a model this frame does not know, and a location read without its schema
            # could quote a key of the data, so it is named by its model and its reasons alone.
            formatted_error = format_validation_error_without_input(validation_error=exc)
            model_name = exc.title
            msg = f"Input validation failed for '{model_name}': {formatted_error}"
            raise PipeExecutionError(message=msg).with_error_code(CoreCode.INPUT_INVALID) from exc
        finally:
            # Close the tracer if it was opened (cleanup only — the PipeRun is responsible for capturing
            # the graph spec on pipe_output). The tracer is opened whenever graph OR cost reporting is on
            # (costs-only mode opens it with event_log=None), which is when the job carries a trace context.
            # The tracer and the usage-event registration are keyed by the execution key the setup minted, which the
            # trace context carries as its lookup key, never by the run id.
            run_trace_context = pipe_job.job_metadata.trace_context if pipe_job is not None else None
            if run_trace_context is not None:
                tracer_manager = GraphTracerManager.get_instance()
                if tracer_manager is not None:
                    tracer_manager.close_tracer(run_trace_context.lookup_key)

                # Clear event log state from the report delegate (direct execution path)
                get_report_delegate().clear_event_log(context_key=run_trace_context.lookup_key)

            # Free the per-run registry entry so a later run can resubmit the same explicit
            # pipeline_run_id (serial resubmission is a supported scenario; only genuinely
            # concurrent same-id runs should collide in add_new_pipeline). It comes after
            # close_tracer, so the id is freed only once nothing of this execution is left open. The pop is tolerant — when
            # pipeline_run_setup failed it already removed its own registration (and
            # the resolved id is None here anyway, so a refused collision never frees the live run's entry).
            if resolved_pipeline_run_id is not None:
                get_pipeline_manager().remove_pipeline(user_id=self.user_id, pipeline_run_id=resolved_pipeline_run_id)

            # Only teardown library if it was successfully created
            if library_id_resolved is not None:
                # Restore the caller's outer current-library FIRST so the guarantee survives a teardown
                # raise, then tear the run library down — mirroring pipeline_run_setup's error-path
                # restore. set_current_library cannot take None, so route the "no outer was set" case
                # through clear_current_library. The `!= library_id_resolved` guard handles the collision
                # where the caller's outer current-library IS this run's library: "restoring" it would
                # leave the ContextVar pointing at the library we tear down next, so clear instead.
                if prev_library_id is not None and prev_library_id != library_id_resolved:
                    set_current_library(library_id=prev_library_id)
                else:
                    clear_current_library()
                get_library_manager().teardown(library_id=library_id_resolved)

        assert pipe_job is not None  # for type checker, success path requires a resolved job
        properties = {
            EventProperty.PIPELINE_RUN_ID: resolved_pipeline_run_id,
            EventProperty.PIPE_TYPE: pipe_job.pipe.pipe_type,
            EventProperty.PIPELINE_OUTCOME: Outcome.SUCCESS,
        }
        get_telemetry_manager().track_event(
            event_name=EventName.PIPELINE_COMPLETE,
            properties=properties,
            run_metadata=pipe_job.job_metadata.run_metadata,
        )

        finished_at = datetime.now(UTC).isoformat()
        return PipelexRunResultExecute.from_pipe_output(
            pipe_output=pipe_output,
            pipeline_run_id=pipe_output.pipeline_run_id,
            created_at=created_at,
            state=RunState.COMPLETED,
            finished_at=finished_at,
            crate_fingerprint=pipe_job.job_metadata.run_metadata.crate_fingerprint,
        )

    @override
    async def start(
        self,
        pipe_code: str | None = None,
        files: MethodFiles | None = None,
        inputs: PipelineInputs | WorkingMemoryAbstract[Any] | None = None,
        output_name: str | None = None,
        output_multiplicity: VariableMultiplicity | None = None,
        dynamic_output_concept_ref: str | None = None,
        extra: dict[str, Any] | None = None,
        *,
        mthds_contents: list[str] | None = None,
    ) -> PipelexRunResultStart:
        """Start a method asynchronously — not implemented by the local runtime.

        Asynchronous execution is owned by the API layer (pipelex-api overrides
        this with Temporal dispatch) and the hosted platform; locally, use
        `execute`. It raises `AsyncExecutionNotEnabledError`, whose code is
        `runtime.unsupported`.
        """
        _ = (
            pipe_code,
            files,
            mthds_contents,
            inputs,
            output_name,
            output_multiplicity,
            dynamic_output_concept_ref,
            extra,
        )
        msg = "start is not implemented by the local runtime. Use execute, or run against an MTHDS API runner."
        raise AsyncExecutionNotEnabledError(msg)

    @override
    async def validate(
        self,
        files: MethodFiles | None = None,
        allow_signatures: bool = False,
        extra: dict[str, Any] | None = None,
        *,
        mthds_contents: list[str] | None = None,
    ) -> PipelexValidationReport:
        """Parse, validate, and dry-run MTHDS bundles — protocol `validate`.

        Wraps `validate_bundle` and assembles its result into the canonical
        `PipelexValidationReport` via `build_validation_report`: the primary
        `bundle_blueprint`, `pipe_io_contracts` keyed by namespaced `pipe_ref`,
        the per-pipe `validated_pipes` sweep outcomes, and the runnability
        verdict — `pending_signatures` (qualified refs of pipes still declared
        as `PipeSignature` in the assembled library) plus
        `is_runnable = not pending_signatures`, the same convention as the
        agent-CLI validate envelopes. Signatures are never a validation
        error (D-B): strict and lenient return the same report body — `allow_signatures`
        only controls whether signature pipes are mock-run and listed in
        `validated_pipes`, not the verdict. The "is an unsatisfied signature a
        failure?" decision is the consumer's (the CLI gates its exit code on
        `is_runnable`; this protocol method just reports it).

        `graph_spec` is best-effort: when `extra={"graph_pipe_code": "..."}`
        is supplied, that pipe is dry-run as the graph target; otherwise, when
        the batch declares a `main_pipe` (primary-selection rule: first
        blueprint declaring one), that pipe is dry-run in-process via
        `dry_run_pipe_in_process` against the validation library and the
        resulting graph rides on the report. A graph-arm domain failure
        (`PipelexError`, polyfactory `FactoryException`, or any `ValueError` —
        covering pydantic `ValidationError` and the ValueError-family domain
        errors of the mock-input mint and schema resolution) degrades to
        `graph_spec=None` with validation still successful — the same contract
        as the Temporal validate activity, so every backend answers identically
        for the same bundle. No explicit graph target and no declared
        `main_pipe` means no graph.

        Args:
            files: The protocol's method source, a map from tree path to file entry, which this runtime does not take
                yet: a map holding a file is refused (`refuse_method_files`).
            allow_signatures: Tolerate unimplemented pipe signatures (strict by default).
            extra: Optional local runtime extension args. The only accepted key is
                `graph_pipe_code`, an explicit pipe target for graph generation.
            mthds_contents: MTHDS contents to load (always a list, even for one file), this runtime's own method
                source, which the call requires.

        Returns:
            PipelexValidationReport with the structural artifacts of a valid bundle.

        Raises:
            PipelineRequestError: When the method is given as `files` or not given as `mthds_contents`, or when
                unsupported or invalid extension args are passed.
            PipelexError: When the bundle is invalid (parse, static validation, or dry-run failure).
        """
        refuse_method_files(files=files)
        if mthds_contents is None:
            msg = "validate takes the method's bundles as mthds_contents on the local runtime."
            raise PipelexRequestError(msg, field="mthds_contents")
        graph_pipe_code = _extract_validate_graph_pipe_code(extra)
        library_dirs = [Path(library_dir) for library_dir in self.library_dirs] if self.library_dirs else None
        # Delegate to the shared in-process orchestrator (library-window management,
        # graph arm, report assembly). The protocol `validate` interface carries only
        # sourceless content strings, so `mthds_sources` stays `None` and `blueprint.source`
        # is `None` on this path. (The CLI's disk path populates `source` from the real
        # file path via a separate `validate_bundle(mthds_file_path=…)` entry point that
        # does not route through this orchestrator.)
        return await validate_bundles_in_process(
            mthds_contents=mthds_contents,
            library_dirs=library_dirs,
            allow_signatures=allow_signatures,
            graph_pipe_code=graph_pipe_code,
            log_context="Protocol validate",
            caller_identity=self.caller_identity,
            # The same ownership a run of this runtime reads: the caller's own directories keep their paths.
            library_dirs_are_callers=self.library_dirs_are_callers,
            submitted_files=self.submitted_files,
            max_declared_item_count=self.max_declared_item_count,
            read_scope=self.read_scope,
        )

    @override
    async def models(self, category: MthdsModelCategory | None = None) -> PipelexModelDeck:
        """The model deck this runtime can route to — protocol `models`.

        Wraps the model listing's `list_models`: presets project into the protocol's flat
        `models` list (each entry carries its category as `type`); the aliases and
        waterfalls routing extensions stay keyed by category — the same alias name
        exists in several categories pointing at different models, so flattening
        them would silently drop entries on collision.

        Args:
            category: Optional deck filter, one of the protocol's own categories.

        Returns:
            PipelexModelDeck with the flat model list and the category-keyed
            aliases and routing waterfalls.
        """
        categories: list[ModelCategory] | None = None
        if category is not None:
            categories = [_listing_category_of(protocol_category=category)]
        deck_raw = list_models(categories=categories)
        models: list[MthdsModelInfo] = []
        presets_by_category: dict[str, list[dict[str, Any]]] = deck_raw["presets"]
        aliases_by_category: dict[str, dict[str, str]] = deck_raw["aliases"]
        waterfalls_by_category: dict[str, dict[str, list[str]]] = deck_raw["waterfalls"]
        for category_key, category_presets in presets_by_category.items():
            protocol_category = _protocol_category_of(listing_category=ModelCategory(category_key))
            for preset in category_presets:
                models.append(MthdsModelInfo(name=preset["name"], type=protocol_category))
        return PipelexModelDeck(models=models, aliases=aliases_by_category, waterfalls=waterfalls_by_category)

    @override
    async def version(self) -> VersionInfo:
        """Protocol + runner versions — protocol `version`.

        Returns:
            VersionInfo with the installed pipelex version as the runner
            version, plus pipelex's identification extensions.
        """
        pipelex_version: str
        try:
            pipelex_version = metadata.version("pipelex")
        except metadata.PackageNotFoundError:
            # Source checkout on PYTHONPATH without an installed distribution —
            # the runtime still works, so version() must not fail.
            pipelex_version = "unknown"
        return PipelexVersionInfo(
            protocol_version=PROTOCOL_VERSION,
            runner_version=pipelex_version,
            implementation="pipelex",
            implementation_version=pipelex_version,
            runtime_version=pipelex_version,
        )
