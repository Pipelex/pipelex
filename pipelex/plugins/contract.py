from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from pipelex.plugins.registrar import PluginRegistrar

# The single coarse plugin-API version. A discovered plugin declares the version
# it targets via ``targets_api``; discovery fails loud on a mismatch (see
# ``PluginApiVersionMismatchError``). Bump this only on a breaking change to the
# registrar menu or the plugin contract.
#
# v2 added the optional ``add_http_error_mapper`` capability (a framework-agnostic
# mapping of a transport fault a host runtime renders into its own HTTP error response).
#
# v3 added ``add_storage_provider`` and ``add_secrets_provider`` — two config-selected,
# process-global provider registries (``runtime.storage.method`` / ``runtime.secrets.method`` pick
# the factory at boot). Both menu additions were batched under this single bump so external plugins
# re-declare ``targets_api`` only once.
#
# v4 split the single ``pipelex.plugins`` entry-point group into the two ``PluginGroup`` groups
# below: a plugin now declares its layer by the group it publishes under, and a kernel-group plugin
# may no longer reach the interpreter tier of the menu.
#
# ``add_log_sink`` — a third config-selected, process-global registry (``runtime.log.sink`` picks the
# factory at boot) — joined the menu under v4 without a bump: a menu addition breaks no plugin that
# targets v4, and a bump would have made every installed plugin re-declare ``targets_api`` for nothing.
#
# ``InferenceFamily.DOC_GEN`` — the document engines a ``PipeDocGen`` step prints with, each a model of the
# ``doc_gen`` family registered through ``add_inference_backend`` — joined under v4 on the same reasoning. What an
# engine uses in ``pipelex.cogt.doc_gen`` is part of the contract, and a breaking change to any of it is a bump: the
# worker (``DocGenWorkerAbstract``), the render job with its resources and rendered document (``render_job``), the
# formats and sources (``doc_gen_format``), ``DocGenRenderError``, the layout tree an engine writes (``layout_tree``),
# and the template check request with its findings (``template_check``) and input shapes (``InputShape`` and
# ``InputShapeKind``). Two modules joined it with v6, as additions that would have needed no bump of their own: the
# rules by which every engine shows the tree's values (``layout_display``: ``display_scalar``, ``is_numeric_column``,
# ``markdown_as_html``) and the environment an engine fills a template of plain data in (``template_environment``).
# More joined under v6 on the same reasoning, as additions: the structure an engine prints a Markdown text from in its
# own format (``formatted_markdown``: ``format_markdown``, and ``FormattedMarkdown`` with its blocks and spans, which
# the module names from ``pipelex/tools/markdown/markdown_formatting.py``), the error it raises when a conversion
# outside a template render overdraws the budget it gets of its own (``MarkdownFormattingBudgetError``), and, in the
# plain-data environment, the ``markdown`` filter, which returns a ``FormattedMarkdown``, and the optional
# ``finalize`` keyword an engine prints one through.
#
# ``add_internal_model`` and ``add_doc_gen_default`` — plain data a plugin declares for the model manager to merge at
# boot: a model of the internal backend, as the table a backend file would hold, and the model deck's default engine for
# one document format and source — joined under v4 without a bump, on the same reasoning as ``add_log_sink``.
#
# v5 changed the log-sink factory contract: boot now resolves the secrets provider before the log sink, and
# a ``LogSinkFactoryFn`` receives it as the ``secrets_provider`` keyword argument, so a sink's settings can
# name a secret. A factory written against v4 would be called with a keyword it does not accept and fail at
# boot with a bare ``TypeError``; the bump turns that into a discovery-time mismatch naming the plugin.
#
# v6 changed the document engine contract: ``RenderResources.load`` returns a ``LoadedResource``, a file's bytes with
# the media type its source gives it, where it returned the bytes alone. An engine written against v5 would receive
# the model where it expects bytes and fail in the middle of a print, with a ``TypeError`` raised deep inside its
# rendering library; the bump turns that into a discovery-time mismatch naming the plugin.
#
# v7 changed what a run hands an orchestration plugin, now that a run's library crate names each method tree by its
# digest and carries no file's bytes. A bundle validator's ``validate_bundles`` receives ``submitted_files``, a mapping
# from the path a step names to the file's bytes, where it received ``bundle_resources``, and ``method_dir`` and
# ``methods_dirs``, a method's tree and its dependency trees written out on the host, in place of ``mthds_contents``,
# which may now be ``None``; a PipeFunc executor's
# transported request names its tree by ``tree_digest`` where it carried the call's ``files``, and the transported
# entrypoint takes the directory the call's files were unpacked into as a required argument; and an orchestrator that
# runs a job out of process copies the trees the job's crate names before its ``execute`` or ``start`` returns
# (``OrchestratorProtocol``). A validator or an executor written against v6 would be called with a keyword it does not
# accept, or read a field that is gone, on its first call; the bump turns that into a discovery-time mismatch naming
# the plugin. ``claim_method_file_store``, the hub slot an activity reads method files through by their tree's digest
# (``MethodFileStoreProtocol`` in ``pipelex.core.method_trees.method_file_store``), joined the menu with it.
#
# Relative URLs in an HTML document joined the document engine contract under v7 without a bump, as additions: the
# render job's ``base_url``, under ``METHOD_FILE_URL_PREFIX`` (``render_job``, with ``is_method_file_url`` to test a URL
# against it), which an engine joins a relative URL of the document to; the method-file arm of
# ``RenderResources.load``, which reads an image, a stylesheet or a font joined under the prefix from the document's
# method tree; and the error that arm raises for a URL naming no such file (``TemplateUrlRefusedError``), which an engine
# lets pass as it came. An engine written before them ignores ``base_url`` and keeps refusing a relative URL, as it did.
#
# v8 changed what a host hands a bundle validator: ``validate_bundles`` takes ``read_scope``, the scope the host named for
# the validation, ``None`` when it named none, so a validator dispatching the validation to another process hands the
# method's trees to its worker through that scope's blob store and the worker reads them under it, as a run's worker
# reads under the run's read scope (``BundleValidatorProtocol``). A validator written against v7 would be called with a
# keyword it does not accept on its first validation; the bump turns that into a discovery-time mismatch naming the
# plugin.
#
# The PipeFunc package-offer factory changed under v8 too, before any release carried v8: a
# ``PipeFuncPackageOfferFactoryFn`` receives a ``PipeFuncPackageOfferRequest``, the pipe_func config and the requirements
# of the one method being judged, where it received the config alone, and may answer a ``PipeFuncPackageRefusal``
# beside an offer or ``None``. A factory written against v7 would read the request as the config it expected.
#
# v9 changed what crosses the plugin contract for a failure, now that every failure is a problem document seen through
# the view of its reader. An HTTP-error mapper (``add_http_error_mapper``) returns the ``PipelexError`` a transport
# exception stands for, whose problem the host builds in the view of whoever asked, where it returned a report; and a
# bundle validator's ``validate_bundles`` returns a ``BundleValidationFailure`` as its invalid arm, the refusal's
# problem in the operator's view with its validation items, where it returned a report. A plugin written against v8
# would hand back a type that is gone; the bump turns that into a discovery-time mismatch naming the plugin.
#
# The error tracker seam joined the menu without a bump of its own, as an addition: ``add_error_tracker`` contributes an
# ``ErrorTrackerFactoryFn`` keyed by an open token that ``runtime.error_tracking.trackers`` selects, and its
# ``ErrorTrackerAbstract`` receives an ``ErrorReport`` (``pipelex.system.error_tracking``). A plugin written before it
# registers no tracker and is served as it was.
#
# v10 changed what a host hands a bundle validator: ``validate_bundles`` takes ``request_id``, the inbound request id the
# host is serving, ``None`` when it serves none, so a validator dispatching the validation to another process carries it
# to its worker, whose log lines then carry it, as a run's worker binds the request id its run's metadata carries
# (``BundleValidatorProtocol``). A validator written against v9 would be called with a keyword it does not accept on its
# first validation; the bump turns that into a discovery-time mismatch naming the plugin.
#
# v11 made two changes, both in the same release.
#
# It changed the document engine contract: a render job carries ``table_fill`` (``TableFill`` in
# ``pipelex.cogt.doc_gen.table_fill``), how the template file's Tables are filled, ``replace`` as engines always did or
# ``append`` after a Table's last row, and its template file may be one a run input supplies, which ``template_name``
# then names as ``the input 'workbook'``. An engine declares a fill other than ``replace`` among its model's ``inputs``,
# ``table_append`` for ``append``, and a step asking for a fill its engine does not declare is refused when the method
# loads. An engine written against v10 would read an ``append`` job, ignore the field it does not know and replace the
# Table's rows, losing the rows the user's workbook held; the bump turns that into a discovery-time mismatch naming the
# plugin, which re-declares v11 once it reads the field.
#
# It also added a leaf to the content generator an orchestrator plugin provides: ``ContentGeneratorProtocol.read_table``,
# which a ``PipeStructure`` step reading a spreadsheet ``Document`` calls to read one table of the file into records,
# returned as plain data (``TableRecords`` in ``pipelex.tools.tabular.table_records``). A content generator written against
# v10 would fall through to the protocol's default body and fail the step with a deployment fault; the bump turns that
# into a discovery-time mismatch naming the plugin, so a host dispatches the leaf before it serves such a step.
#
# The ``update`` fill joined the document engine contract under v11 without a bump, as an addition: ``TableFill.UPDATE``,
# the ``table_update`` capability, ``CellPolicy``, and the render job's and the template check request's ``match_on``,
# ``match_row`` and ``cells``, all optional and absent under every other fill. An engine written before them never
# receives an update: it does not declare ``table_update``, so a step asking it for one is refused when the method loads,
# and every job and request it does receive is one it already reads, the new fields left unset. The capability gate v11
# introduced already stands between an old engine and the new fill, so a bump would only make every plugin re-declare
# ``targets_api`` for nothing.
#
# v12 changed the content generator an orchestrator plugin provides, now that an LLM prompt renders in its leaf, where a
# stored text may be read. ``make_llm_text``, ``make_object`` and ``make_object_list`` take ``unrendered_prompt``, an
# ``UnrenderedLLMPrompt`` (``pipelex.cogt.llm.unrendered_llm_prompt``), where they took a rendered ``LLMPrompt``, and the
# leaf renders it with ``render_llm_prompt``; they return ``LLMTextGeneration``, ``LLMObjectGeneration`` and
# ``LLMObjectListGeneration`` (``pipelex.cogt.llm.llm_generation``), the generated value beside an ``LLMPromptTrace`` of the
# prompt rendered, where they returned the value alone; and ``load_stored_texts``, the leaf that reads the stored texts a
# reader in workflow code needs, is required. A content generator written against v11 would be called with a keyword it
# does not accept and hand back a value the operator no longer reads, on its first LLM step; the bump turns that into a
# discovery-time mismatch naming the plugin. The prompt's memory crosses as a ``TransportedMemory`` and an object
# generation as plain data, so a host passes both across its activity boundary untouched, and ``UriReference`` became a
# frozen model for the same reason.
#
# v13 changed the text entry of the content generator an orchestrator plugin provides, now that a large text is stored
# where it is produced. ``make_llm_text`` takes ``output_mime_type``, ``text/markdown`` for a markdown output and
# ``text/plain`` otherwise, and its ``LLMTextGeneration`` carries ``text_content``, a ``TextContent`` or ``MarkdownContent``
# the leaf stored when it is past ``[runtime.storage] inline_text_max_bytes`` (``GeneratedContentFactory.make_text_content``),
# where it carried the bare ``text``. A content generator written against v12 would be called with a keyword it does not
# accept on its first text step; the bump turns that into a discovery-time mismatch naming the plugin.
#
# v14 changed the table read of the content generator an orchestrator plugin provides, now that a step reads a workbook's
# rows from a named range or a range on a sheet as well as from an Excel Table. ``read_table`` takes ``table_selector``,
# a ``TableSelector`` (``pipelex.tools.tabular.table_selector``), the step's ``table`` or ``sheet_range``, where it took
# ``table_name``, and ``TableReadAssignment`` carries it as ``table_selector``. A content generator written against v13
# would be called with a keyword it does not accept on its first spreadsheet read; the bump turns that into a
# discovery-time mismatch naming the plugin.
#
# The sheet range joined the document engine contract under v14 as an addition, which alone would have needed no bump:
# the render job's and the template check request's ``sheet_range`` (``SheetRangeFill``), set only under ``append`` and
# ``update``, the ``sheet_range`` capability an engine declares among its model's ``inputs``, and the shared range finder
# (``pipelex.cogt.doc_gen.sheet_range``). An engine that does not declare the capability is never handed a sheet range,
# since a step asking it for one is refused when the method loads.
#
# ``claim_workflow_execution_probe`` joined the menu under v14 without a bump, on the reasoning of ``add_log_sink``: a
# boot-orchestrator plugin whose runtime replays its workflow code claims it with a ``WorkflowExecutionProbe``
# (``pipelex.system.telemetry.workflow_execution``), so pipe spans opened there are replay-safe, and a plugin that does
# not claim it keeps every span as before.
#
# v15 made the content generator's audio leaves reachable, now that ``PipeTranscribe`` and ``PipeSpeechGen`` run:
# ``make_transcript`` turns a ``TranscriptionAssignment`` into a ``TranscriptContent``, and ``make_speech_audio`` a
# ``SpeechGenAssignment`` into the stored ``AudioContent`` it speaks. Both joined the protocol with default bodies that
# refuse as ``runtime.misconfigured``, so a content generator written against v14 would pass discovery and fail its
# first audio step with a deployment fault; the bump turns that into a discovery-time mismatch naming the plugin, so an
# orchestrator dispatches both leaves before it serves such a step.
#
# v16 added the content generator's ``check_input_contracts`` leaf, which the entry pipe's input gate now calls for every
# run whose entry pipe declares contract facts or options: it reads the stored texts the check needs, as
# ``load_stored_texts`` does, checks every value against its slot under the run's pattern-search budget, measured in wall
# time, and answers the texts with the verdict. A content generator written against v15 does not serve it, so the bump
# turns its first constrained run into a discovery-time mismatch naming the plugin.
#
# v17 added the content generator's ``read_file_heads`` leaf, which a step calls to judge files against the
# ``file_formats`` of the sites holding them: the files a step produced against its output's, and the files a nested
# step receives against its input slots'. It authorizes every URL against the run's read scope, then answers each file's
# first bytes as a ``FileHead`` (``pipelex.tools.uri.file_heads``), with the type a stored object's provider recorded, the
# type an http(s) response answered with, or why the read failed. A content generator written against v16 would fall
# through to the protocol's default body and fail the step with a deployment fault; the bump turns that into a
# discovery-time mismatch naming the plugin, so a host dispatches the leaf before it serves a method stating
# ``file_formats``.
#
# v18 removed ``extract_gateway_metadata`` from the Inference SPI, with the Portkey backend whose SDK exceptions it
# distilled. A plugin written against v17 that imports it lazily would pass discovery and then fail the first call that
# reached the import; the bump turns that into a discovery-time mismatch naming the plugin.
#
# v19 changed ``OrchestratorProtocol.start``: it takes ``order``, a ``PipeRunOrder``, and ``method``, an ``OrderedMethod``
# (``pipelex.pipeline.pipe_run_order``), where it took the ``PipeJob`` a start set up before it dispatched, and the worker
# sets the run up with ``ordered_run_setup``. An orchestrator written against v18 would pass discovery and fail every
# ``/start`` with a ``TypeError``; the bump turns that into a discovery-time mismatch naming the plugin.
#
# ``claim_work_policy`` joined the menu under v19 without a bump, on the reasoning of ``add_log_sink``: a plugin claims it
# to answer the question costly work asks before it is done (``pipelex.system.work_policy``), and a process where no
# plugin claims it runs as before. What a policy uses there is part of the contract: ``WorkRequest``, ``WorkRefusal``,
# ``WorkPolicyFn`` and the values of ``WorkPlace`` and ``WorkMeasure``. A new place or measure is an addition, so a
# policy lets pass a place it does not know.
# ``scoped_run_work_policy`` joined it as an addition: an orchestrator that replays its workflow code opens it around a run.
# ``claim_process_memory`` joined the menu under v19 without a bump, on the same reasoning: a plugin claims it to say how much
# memory a process started for one piece of work may hold (``pipelex.system.process_memory``), and unclaimed, none has a cap.
PLUGIN_API_VERSION: int = 19


@runtime_checkable
class PipelexPlugin(Protocol):
    """A unit of optional capability discovered at startup.

    A plugin contributes inference backends, internal models and model deck defaults, model listers,
    orchestrators, hub-slot claims, HTTP-error mappers and teardown callbacks by calling the menu
    methods on the ``PluginRegistrar`` it is handed.

    **Invariant — a plugin belongs to exactly one layer, and it is the highest tier it contributes
    to.** A plugin that contributes *any* interpreter-layer capability — anything constructing a
    `Pipe`-aware object: an orchestrator, a bundle validator, a PipeFunc executor — is an
    interpreter-layer plugin and publishes under ``PluginGroup.INTERPRETER``. It may contribute
    kernel-tier capabilities alongside them, and ours does: it registers an orchestrator
    (interpreter-tier) *and* an HTTP-error mapper (kernel-tier). Do not split such a plugin in two.
    A plugin contributing only kernel-tier capabilities — an inference backend, an internal model or a
    model deck default, a model lister, a storage or secrets provider, an HTTP-error mapper — is a
    kernel-layer plugin and publishes under
    ``PluginGroup.KERNEL``.

    An external plugin declares its layer by the group it publishes under, and the registrar enforces
    the declaration in the one direction that matters: a kernel-group plugin registering an
    interpreter-layer capability fails loud at register time (``PluginLayerViolationError``), because
    a kernel-only boot reads the kernel group and must never end up constructing a `Pipe`-aware
    object. The reverse needs no rule — a kernel-only boot never reads the interpreter group at all.
    Publishing the same plugin under *both* groups is its own error
    (``PluginDeclaredInMultipleGroupsError``): the group is the declaration, so declaring two says
    nothing. Built-ins carry no group and are filed by layer in-tree instead — ``pipelex.providers``
    for the kernel half, ``pipelex.interpreter_plugins`` for the interpreter half — where the
    hub-layering guard polices the same boundary statically.

    Note that ``pipelex.providers`` is where the built-in *adapters* live, while this module and the
    rest of ``pipelex.plugins`` are the *mechanism* they register through. Both packages are
    kernel-layer; the split is about direction, not about layers — adapters depend on the mechanism
    and never the reverse. An external plugin imports ``pipelex.plugins.contract`` and
    ``pipelex.plugins.registrar``, so it is unaffected by where the built-in adapters are filed.

    **Invariant — ``register`` is side-effect-free.** It may *only* call
    registrar menu methods: no hub access, no I/O, no SDK/client construction.
    This is what makes ``build_registrar`` safe to run more than once (it runs at
    boot *and* again in the ``pipelex plugins list`` diagnostic command). Anything heavy — importing
    a backend SDK, constructing a client, importing ``temporalio`` — happens lazily
    inside the ``make_worker`` closures and the hub-slot-claim thunks, never in
    ``register`` itself.
    """

    name: str
    targets_api: int

    def register(self, registrar: "PluginRegistrar") -> None: ...
