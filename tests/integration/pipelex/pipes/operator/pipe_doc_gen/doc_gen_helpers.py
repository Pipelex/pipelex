from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from mthds.protocol.problem.registry import CoreCode
from typing_extensions import override

from pipelex.base_exceptions import PipelexError, iter_cause_chain
from pipelex.cogt.doc_gen.doc_gen_format import DocGenFormat, DocGenSource
from pipelex.cogt.doc_gen.doc_gen_worker_abstract import DocGenWorkerAbstract
from pipelex.cogt.doc_gen.exceptions import DocGenEngineMissingError
from pipelex.cogt.doc_gen.render_job import RenderedDocument, RenderJob, RenderResources
from pipelex.cogt.doc_gen.template_check import TemplateCheckRequest, TemplateFinding
from pipelex.cogt.doc_gen.template_field_reads import TemplateFieldReads
from pipelex.cogt.inference.inference_worker_abstract import InferenceWorkerAbstract
from pipelex.cogt.model_backends.backend import InferenceBackend
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.models.model_manager import ModelManager
from pipelex.config import get_config
from pipelex.core.method_trees.method_file_store import MethodFileStoreProtocol
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.errors.problem import ProblemView
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.interpreter_hub import get_current_library, get_library_manager, set_current_library
from pipelex.pipe_run.delivery_assignment import DeliveryAssignment
from pipelex.pipe_run.pipe_job import PipeJob
from pipelex.pipe_run.pipe_run_protocol import PipeRunProtocol
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.validate_bundle import validate_bundle
from pipelex.plugins.contract import PLUGIN_API_VERSION
from pipelex.plugins.inference_backend_registry import InferenceFamily, MakeWorkerFn
from pipelex.plugins.plugin_group import PluginGroup
from pipelex.plugins.plugin_model_declarations import PluginModelDeclarations
from pipelex.plugins.registrar import PluginOrigin, PluginRegistrar
from pipelex.plugins.sdk_client_registry import SdkClientRegistry
from pipelex.reporting.reporting_protocol import ReportingProtocol
from pipelex.runtime_hub import get_inference_backend_registry, get_models_manager, get_runtime_hub, get_secrets_provider
from tests.integration.pipelex.pipes.operator.pipe_doc_gen.cases import PipeDocGenCases

if TYPE_CHECKING:
    from mthds.protocol.problem.models import ProblemItem

    from pipelex.libraries.library_crate import LibraryCrate
    from pipelex.pipe_machinery.pipe_abstract import PipeAbstract

# The engines the stubs stand in for: the built-in pdf from the layout, and two of the document generation plugin's,
# a pdf from HTML and a docx, which the stub plugin declares as the real plugin would.
BUILT_IN_STUB_SDK = "reportlab"
PIPELEX_PDF_SPEC: dict[str, Any] = {
    "model_type": "doc_gen",
    "sdk": "weasyprint",
    "model_id": "print-pdf",
    "inputs": ["html", "layout"],
    "outputs": ["pdf"],
    "costs": {},
}
PIPELEX_DOCX_SPEC: dict[str, Any] = {
    "model_type": "doc_gen",
    "sdk": "docxtpl",
    "model_id": "write-docx",
    "inputs": ["layout", "template_file"],
    "outputs": ["docx"],
    "costs": {},
}

# The plugin's Excel engine, which the stubs declare only when a test asks for it, with the inputs the test gives it:
# `table_append` among them declares that it appends to a Table.
PIPELEX_XLSX_SDK = "openpyxl"


def pipelex_xlsx_spec(*, inputs: list[str]) -> dict[str, Any]:
    return {"model_type": "doc_gen", "sdk": PIPELEX_XLSX_SDK, "model_id": "fill-xlsx", "inputs": inputs, "outputs": ["xlsx"], "costs": {}}


class StubEngine:
    """An engine that prints the job it was handed as its bytes, and remembers it."""

    def __init__(self) -> None:
        self.jobs: list[RenderJob] = []

    def render(self, *, job: RenderJob, resources: RenderResources) -> RenderedDocument:  # ruff: ignore[unused-method-argument]
        self.jobs.append(job)
        return RenderedDocument(data=b"%PDF-stub " + job.model_dump_json().encode())


class StubDocGenWorker(DocGenWorkerAbstract):
    """The worker the stub sdks make: it prints on the test's engine and checks templates with the test's checker."""

    def __init__(self, *, inference_model: InferenceModelSpec, engines: "StubEngines"):
        super().__init__(inference_model=inference_model)
        self._engines = engines

    @override
    def render(self, *, job: RenderJob, resources: RenderResources) -> RenderedDocument:
        return self._engines.engine.render(job=job, resources=resources)

    @override
    def check_template(self, *, request: TemplateCheckRequest) -> list[TemplateFinding]:
        return self._engines.check_template(request=request)

    @override
    def read_template_fields(self, *, request: TemplateCheckRequest) -> TemplateFieldReads | None:
        return self._engines.read_template_fields(request=request)


class StubEngines:
    """The stub engines of one test, for the sdks of `reportlab-pdf`, `pipelex-pdf` and `pipelex-docx`, and of `pipelex-xlsx` when asked."""

    def __init__(self, *, xlsx_inputs: list[str] | None = None) -> None:
        self.xlsx_inputs = xlsx_inputs
        self.engine = StubEngine()
        self.nb_builds = 0
        self.findings: list[TemplateFinding] = []
        self.check_requests: list[TemplateCheckRequest] = []
        # The field paths the checker reports for each template, by its bytes; a template it holds none for is unknown.
        self.field_reads: dict[bytes, TemplateFieldReads] = {}
        self.field_read_requests: list[TemplateCheckRequest] = []
        self.models: list[str] = []

    def make_worker(
        self,
        *,
        inference_model: InferenceModelSpec,
        backend: InferenceBackend,  # ruff: ignore[unused-method-argument]
        sdk_clients: SdkClientRegistry,  # ruff: ignore[unused-method-argument]
        reporting_delegate: ReportingProtocol | None,  # ruff: ignore[unused-method-argument]
    ) -> InferenceWorkerAbstract:
        self.nb_builds += 1
        self.models.append(inference_model.name)
        return StubDocGenWorker(inference_model=inference_model, engines=self)

    def check_template(self, *, request: TemplateCheckRequest) -> list[TemplateFinding]:
        self.check_requests.append(request)
        return self.findings

    def read_template_fields(self, *, request: TemplateCheckRequest) -> TemplateFieldReads | None:
        self.field_read_requests.append(request)
        return self.field_reads.get(request.template)

    def register(self, registrar: PluginRegistrar) -> None:
        """Register as the document generation plugin does: a worker per sdk, the plugin's models, and their deck defaults."""
        for sdk in (BUILT_IN_STUB_SDK, PIPELEX_PDF_SPEC["sdk"], PIPELEX_DOCX_SPEC["sdk"]):
            registrar.add_inference_backend(family=InferenceFamily.DOC_GEN, sdk=sdk, make_worker=self.make_worker)
        registrar.add_internal_model(name="pipelex-pdf", spec=PIPELEX_PDF_SPEC)
        registrar.add_internal_model(name="pipelex-docx", spec=PIPELEX_DOCX_SPEC)
        registrar.add_doc_gen_default(doc_gen_format=DocGenFormat.PDF, source=DocGenSource.HTML, model="pipelex-pdf")
        registrar.add_doc_gen_default(doc_gen_format=DocGenFormat.DOCX, source=DocGenSource.LAYOUT, model="pipelex-docx")
        registrar.add_doc_gen_default(doc_gen_format=DocGenFormat.DOCX, source=DocGenSource.TEMPLATE_FILE, model="pipelex-docx")
        if self.xlsx_inputs is not None:
            registrar.add_inference_backend(family=InferenceFamily.DOC_GEN, sdk=PIPELEX_XLSX_SDK, make_worker=self.make_worker)
            registrar.add_internal_model(name="pipelex-xlsx", spec=pipelex_xlsx_spec(inputs=self.xlsx_inputs))
            registrar.add_doc_gen_default(doc_gen_format=DocGenFormat.XLSX, source=DocGenSource.TEMPLATE_FILE, model="pipelex-xlsx")

    def make_registrar(self) -> PluginRegistrar:
        """A registrar holding only the stub plugin's contributions, built the way discovery builds one."""
        registrar = PluginRegistrar(config=get_config())
        registrar.begin_plugin(name="stub-doc-gen", origin=PluginOrigin.EXTERNAL, targets_api=PLUGIN_API_VERSION, group=PluginGroup.KERNEL)
        self.register(registrar)
        return registrar


def make_doc_gen_backends(*, registrar: PluginRegistrar) -> dict[str, MakeWorkerFn]:
    """The document engine workers a registrar holds, keyed by sdk, for `InferenceBackendRegistry.with_family`."""
    backends: dict[str, MakeWorkerFn] = {}
    for (family, sdk), make_worker in registrar.inference_backends.items():
        match family:
            case InferenceFamily.DOC_GEN:
                backends[sdk] = make_worker
            case (
                InferenceFamily.LLM
                | InferenceFamily.IMG_GEN
                | InferenceFamily.EXTRACT
                | InferenceFamily.SEARCH
                | InferenceFamily.JUDGMENT
                | InferenceFamily.TRANSCRIPTION
                | InferenceFamily.SPEECH_GEN
            ):
                pass
    return backends


@contextmanager
def stub_engines_installed(*, engines: StubEngines) -> Generator[StubEngines, None, None]:
    """Install a stub document generation plugin, and put the booted engines and model deck back on the way out.

    The stub registers as the real plugin does: a worker per sdk, which replaces the runtime's document engines, and
    the plugin's models and deck defaults, which a model manager set up with its declarations merges.
    """
    booted_registry = get_inference_backend_registry()
    booted_models_manager = get_models_manager()
    registrar = engines.make_registrar()
    get_runtime_hub().set_inference_backend_registry(
        booted_registry.with_family(family=InferenceFamily.DOC_GEN, backends=make_doc_gen_backends(registrar=registrar))
    )
    get_runtime_hub().set_models_manager(models_manager=make_models_manager(plugin_model_declarations=registrar.make_model_declarations()))
    try:
        yield engines
    finally:
        get_runtime_hub().set_inference_backend_registry(booted_registry)
        get_runtime_hub().set_models_manager(models_manager=booted_models_manager)


def make_models_manager(*, plugin_model_declarations: PluginModelDeclarations, backends_dir_path: Path | None = None) -> ModelManager:
    """A model manager set up from this runtime's configuration with the given plugins' declarations.

    Set up the way a boot that needs no inference is: the internal models, the plugins' included, resolve through the
    internal backend. A test that needs other backend files hands their directory in.
    """
    models_manager = ModelManager()
    models_manager.setup(
        secrets_provider=get_secrets_provider(),
        plugin_model_declarations=plugin_model_declarations,
        needs_inference=False,
        backends_dir_path=str(backends_dir_path) if backends_dir_path is not None else None,
    )
    return models_manager


async def engine_unavailable_report(*, step_fields: str) -> str:
    """The operator's problem, as text, of validating the test bundle with a PipeDocGen step no engine of this runtime prints.

    The bundle is not at fault: the runtime lacks the engine, which is the operator's to install or enable, so validation
    gives no verdict and the load's `DocGenEngineMissingError` propagates as `pipelex.docgen.engine_unavailable`. Its
    message, which names the remedy, rides the operator's diagnostics; the caller reads the code's sentence over the format.
    """
    with pytest.raises(DocGenEngineMissingError) as exc_info:
        await validate_bundle(mthds_contents=[PipeDocGenCases.bundle(step_fields=step_fields)])
    caller_problem = exc_info.value.to_problem(view=ProblemView.CALLER)
    assert caller_problem.code == PipelexErrorCode.DOCGEN_ENGINE_UNAVAILABLE
    assert caller_problem.diagnostics is None
    operator_problem = exc_info.value.to_problem(view=ProblemView.OPERATOR)
    assert operator_problem.diagnostics is not None
    assert operator_problem.diagnostics.message == exc_info.value.message
    return str(operator_problem.to_wire())


def verdict_items_text(error: ValidateBundleError) -> str:
    """An invalid verdict's items, as text: what `/validate` and the CLI show a caller."""
    return str([item.model_dump(mode="json", exclude_none=True) for item in error.validation_error_items()])


def caller_text(error: PipelexError) -> str:
    """What a caller reads of a refusal, as text: an invalid verdict's items, and the caller's problem, in its code's sentences."""
    problem_text = str(error.to_problem(view=ProblemView.CALLER).to_wire())
    if isinstance(error, ValidateBundleError):
        return verdict_items_text(error) + problem_text
    return problem_text


def refusal_messages(error: BaseException) -> str:
    """The messages along a refusal's cause chain, as text: what each raise site found, which only the operator reads.

    No problem a caller reads quotes them: a verdict's items read the sentences of their codes. They reach the operator
    as the diagnostics of the problem and in the run's log.
    """
    return "\n".join(str(node) for node in iter_cause_chain(error))


def diagnosed_error_classes(error: PipelexError) -> list[str]:
    """The classes the operator's diagnostics name: the error's own, then those along its cause chain."""
    diagnostics = error.to_problem(view=ProblemView.OPERATOR).diagnostics
    assert diagnostics is not None
    return [diagnostics.error_class, *(cause.error_class for cause in diagnostics.causes or [])]


def only_problem_item(error: ValidateBundleError) -> "ProblemItem":
    """The one item of an invalid verdict, as the caller's problem lists it."""
    problem = error.to_problem(view=ProblemView.CALLER)
    assert problem.code == CoreCode.METHOD_INVALID
    assert problem.errors is not None
    (item,) = problem.errors
    return item


async def refusal_report(*, step_fields: str) -> ValidateBundleError:
    """The invalid verdict of validating the test bundle with the given PipeDocGen step, which must be refused."""
    with pytest.raises(ValidateBundleError) as exc_info:
        await validate_bundle(mthds_contents=[PipeDocGenCases.bundle(step_fields=step_fields)])
    return exc_info.value


class RecordingMethodFileStore(MethodFileStoreProtocol):
    """A method file store serving what another serves, recording the read scope of every read, and refusing all when told to."""

    def __init__(self, *, served_by: MethodFileStoreProtocol) -> None:
        self._served_by = served_by
        self.read_scopes: list[str | None] = []
        self.refuses = False

    @override
    async def read_tree_listing(self, *, tree_digest: str, read_scope: str | None) -> bytes | None:
        self.read_scopes.append(read_scope)
        if self.refuses:
            return None
        return await self._served_by.read_tree_listing(tree_digest=tree_digest, read_scope=read_scope)

    @override
    async def read_blob(self, *, sha256: str, read_scope: str | None) -> bytes | None:
        self.read_scopes.append(read_scope)
        if self.refuses:
            return None
        return await self._served_by.read_blob(sha256=sha256, read_scope=read_scope)


METHOD_MANIFEST = """[package]
address = "github.com/pipelex-tests/invoice-printer"
version = "1.0.0"
description = "Prints an invoice from a template file"
"""


def write_bundle(*, directory: Path, step_fields: str, as_method: bool = True) -> Path:
    """Write the test bundle with the given PipeDocGen step into a directory, for a step that names a template file.

    With `as_method`, the directory also holds a `METHODS.toml`, so the bundle file named alone is rooted at the
    directory and its step finds the files beside it in its method tree. Without one, the file named alone is the
    one-file tree of that file, from which a reference to any other file is refused.
    """
    bundle_path = directory / "invoice.mthds"
    bundle_path.write_text(PipeDocGenCases.bundle(step_fields=step_fields), encoding="utf-8")
    if as_method:
        (directory / "METHODS.toml").write_text(METHOD_MANIFEST, encoding="utf-8")
    return bundle_path


class WorkerLikePipeRun(PipeRunProtocol):
    """Runs a job the way a remote worker does: loads the crate it was handed into a library of its own and runs its own pipe.

    Installed as the hub's pipe run, as a boot orchestrator's plugin installs its own (the `remote_worker` fixture). Its
    pipe, rebuilt from the crate, which names the step's tree by digest and carries none of its files, reads nothing as it
    is built, and its print stage reads the template file through the method file store, as a Temporal activity does.
    `worker_read_scope`, when given, replaces the run's read scope on the worker.
    """

    def __init__(self, *, in_process_pipe_run: PipeRunProtocol, worker_read_scope: str | None = None) -> None:
        self._in_process_pipe_run = in_process_pipe_run
        self.worker_read_scope = worker_read_scope
        self.received_crates: list[LibraryCrate] = []
        self.worker_pipes: list[PipeAbstract] = []

    @override
    async def run(self, pipe_job: PipeJob, *, delivery_assignment: DeliveryAssignment | None = None) -> PipeOutput:
        crate = pipe_job.library_crate
        assert crate is not None
        self.received_crates.append(crate)
        library_manager = get_library_manager()
        submitter_library_id = get_current_library()
        worker_library_id = f"worker-{pipe_job.job_metadata.run_metadata.pipeline_run_id}"
        worker_library = library_manager.open_fresh_library(library_id=worker_library_id)
        submitter_class_registry = library_manager.get_library(library_id=submitter_library_id).get_class_registry()
        if submitter_class_registry is not None:
            worker_library.set_class_registry(submitter_class_registry)
        set_current_library(library_id=worker_library_id)
        try:
            library_manager.load_from_crate(library_id=worker_library_id, crate=crate, is_crate_prevalidated=True)
            worker_pipe = library_manager.get_library(library_id=worker_library_id).pipe_library.get_required_pipe(pipe_code=pipe_job.pipe.pipe_ref)
            self.worker_pipes.append(worker_pipe)
            job_metadata = pipe_job.job_metadata
            if self.worker_read_scope is not None:
                run_metadata = job_metadata.run_metadata.model_copy(update={"read_scope": self.worker_read_scope})
                job_metadata = job_metadata.model_copy(update={"run_metadata": run_metadata})
            worker_job = pipe_job.model_copy(update={"pipe": worker_pipe, "job_metadata": job_metadata})
            return await self._in_process_pipe_run.run(worker_job, delivery_assignment=delivery_assignment)
        finally:
            set_current_library(library_id=submitter_library_id)
            library_manager.teardown(library_id=worker_library_id)
