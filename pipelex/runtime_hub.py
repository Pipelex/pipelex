"""The kernel layer's dependency hub: process-scoped infrastructure services.

``RuntimeHub`` brokers everything that is configured once at boot and never varies per method:
config, console, secrets, storage, telemetry, the model deck and inference workers, the content
generator, the reporting delegate, and the plugin registries. That is the machinery present at
execution time whatever is loaded — the **kernel layer**, in the language-implementation sense.

**The one rule:** ``interpreter_hub`` imports ``runtime_hub``; ``runtime_hub`` must never import
``interpreter_hub``. Nothing here may name ``libraries``, ``pipe_operators``, ``pipe_controllers``,
``codegen``, ``interpreter_plugins``, ``pipe_machinery``, ``pipe_signature``, ``mthds_parsing``,
``pipeline`` or ``pipe_run`` at module level. That list is the interpreter's
top-level packages — all of them, with no qualification — so the property it buys is stated
outright: **importing the Pipelex kernel layer loads zero interpreter modules.** It used to have to trail
"…or the Pipe-touching modules of ``core.pipes``", because some of what it forbids lived under a
package declared kernel-layer, and it had to leave out ``pipeline`` and ``pipe_run``, because four leaf
models of theirs landed in this module's closure. Both qualifications are gone the same way — the
misfiled code moved. ``pipelex.core`` is *not* on the list at all: the whole package is declared
kernel-layer, and this module's own closure runs straight through it. See
``docs/contribute/hub-layering.md``.
"""

import sys
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Optional, TextIO

from kajson.class_registry_abstract import ClassRegistryAbstract

from pipelex import log
from pipelex.cogt.content_generation.cogt_run_params import check_mock_usage_requires_dry
from pipelex.cogt.content_generation.content_generator_protocol import (
    ContentGeneratorProtocol,
)
from pipelex.cogt.extract.extract_worker_abstract import ExtractWorkerAbstract
from pipelex.cogt.img_gen.img_gen_worker_abstract import ImgGenWorkerAbstract
from pipelex.cogt.inference.inference_manager_protocol import InferenceManagerProtocol
from pipelex.cogt.llm.llm_worker_abstract import LLMWorkerAbstract
from pipelex.cogt.models.model_deck import ModelDeck
from pipelex.cogt.models.model_manager_abstract import ModelManagerAbstract
from pipelex.core.memory.memory_transport import IN_PROCESS_MEMORY_TRANSPORT, MemoryTransportProtocol
from pipelex.core.method_trees.method_file_store import LOCAL_METHOD_FILES, MethodFileStoreProtocol
from pipelex.plugins.sdk_client_manager import SdkClientManager
from pipelex.reporting.reporting_protocol import ReportingProtocol
from pipelex.system.configuration.config_loader import config_manager
from pipelex.system.configuration.config_root import ConfigRoot
from pipelex.system.console_target import ConsoleTarget
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.registries.class_registry_access import get_class_registry as _get_active_class_registry
from pipelex.system.runtime import IntegrationMode
from pipelex.system.telemetry.telemetry_manager_abstract import TelemetryManagerAbstract
from pipelex.tools.audio_conversion.audio_converter_protocol import AudioConverterProtocol
from pipelex.tools.document_conversion.document_converter_protocol import DocumentConverterProtocol
from pipelex.tools.log.log_fields import USER_ACTION_FIELD
from pipelex.tools.misc.pretty import PrettyPrinter, PrettyPrintMode
from pipelex.tools.misc.rich_extra import require_rich
from pipelex.tools.secrets.secrets_provider_abstract import SecretsProviderAbstract
from pipelex.tools.storage.storage_provider_abstract import StorageProviderAbstract

if TYPE_CHECKING:
    # Deferred import: avoid pulling heavy SDK at module-load time
    from opentelemetry.trace import Tracer as OTelTracer

    # Rich is the `cli` extra: the console is built when it is first asked for, never at import or at boot.
    from rich.console import Console

    from pipelex.cogt.doc_gen.template_file_stage import TemplateFileStageProtocol
    from pipelex.cogt.inference.service_error_vocabulary import ServiceErrorVocabulary
    from pipelex.plugins.bundle_validator_registry import BundleValidatorRegistry
    from pipelex.plugins.inference_backend_registry import InferenceBackendRegistry
    from pipelex.plugins.model_lister_registry import ModelListerRegistry
    from pipelex.plugins.orchestrator_registry import OrchestratorRegistry
    from pipelex.plugins.secrets_provider_registry import SecretsProviderRegistry
    from pipelex.plugins.storage_provider_registry import StorageProviderRegistry
    from pipelex.tracing.event_log_protocol import EventLogProtocol


def _never_in_isolated_execution() -> bool:
    """Core default isolated-execution probe: the in-process orchestrator has no replay/activity
    split, so an emission is never inside an isolated sub-execution. A boot-orchestrator plugin
    whose runtime has such a split (a Temporal worker) replaces this by claiming
    ``HubSlot.ISOLATED_EXECUTION_PROBE``.
    """
    return False


def _make_console(*, file: TextIO | None = None, stderr: bool = False) -> "Console":
    """A Rich console, built on demand because Rich is the ``cli`` extra.

    Raises:
        MissingDependencyError: If Rich is not installed.
    """
    require_rich(message="get_console() hands out the Rich console the CLI prints its tables, panels and banners through.")
    from rich.console import Console

    return Console(file=file, stderr=stderr)


class RuntimeHub:
    """Central dependency manager for process-scoped infrastructure services.

    Provides access to core providers and factories through a singleton instance, allowing
    components to retrieve dependencies based on protocols without direct imports that could
    create cycles. Its counterpart for method-scoped machinery (libraries, router, pipeline) is
    ``pipelex.interpreter_hub.InterpreterHub``.
    """

    _instance: ClassVar[Optional["RuntimeHub"]] = None

    def __init__(self):
        # tools
        self._config: ConfigRoot | None = None
        self._console: Console | None = None
        # The stream boot's console_print_target resolved to, held until the console is first asked for.
        self._console_print_stream: TextIO | None = None
        self._secrets_provider: SecretsProviderAbstract | None = None
        self._storage_provider: StorageProviderAbstract | None = None
        # The converter `[runtime.document_conversion]` names, None when it names none; set at every boot.
        self._document_converter: DocumentConverterProtocol | None = None
        # The converter `[runtime.audio_conversion]` names, None when it names none; set at every boot.
        self._audio_converter: AudioConverterProtocol | None = None
        # Where an activity reads a method file, by its tree's digest: the local store unless a plugin claims
        # HubSlot.METHOD_FILE_STORE for a host whose activities run apart from the process that listed the trees.
        self._method_file_store: MethodFileStoreProtocol = LOCAL_METHOD_FILES
        # What the print stage of a PipeDocGen step needs a loaded method for, installed by the interpreter's boot.
        self._template_file_stage: TemplateFileStageProtocol | None = None
        # How a leaf's working memory crosses into it and is typed again: in-process until the interpreter's boot installs its own.
        self._memory_transport: MemoryTransportProtocol = IN_PROCESS_MEMORY_TRANSPORT
        self._telemetry_manager: TelemetryManagerAbstract | None = None
        # cogt
        self._models_manager: ModelManagerAbstract | None = None
        self._sdk_client_manager: SdkClientManager | None = None
        self._inference_backend_registry: InferenceBackendRegistry | None = None
        self._model_lister_registry: ModelListerRegistry | None = None
        self._orchestrator_registry: OrchestratorRegistry | None = None
        self._bundle_validator_registry: BundleValidatorRegistry | None = None
        self._storage_provider_registry: StorageProviderRegistry | None = None
        self._secrets_provider_registry: SecretsProviderRegistry | None = None
        self._service_error_vocabulary: ServiceErrorVocabulary | None = None
        self._inference_manager: InferenceManagerProtocol
        self._report_delegate: ReportingProtocol
        self._content_generator: ContentGeneratorProtocol | None = None
        # Keyless boot (``Pipelex.make(needs_inference=False)``) forces every run to DRY (eng
        # review D4): the backend still picks inline vs in-workflow on its own; the leaf mocks.
        # Consumed by ``PipeRunParamsFactory.make_run_params`` (the single writer of run_mode).
        self._is_dry_run_forced: bool = False
        # The orchestrator plugin this process booted under, when one was named (CLI ``--orchestrator``
        # / ``Pipelex.setup(boot_orchestrator=...)``). Boot-scoped state rather than a configuration
        # value: it is never written in a TOML, and a boot argument stored on the config object would
        # be a side channel. A boot-orchestrator plugin claims the process-global hub slots in its
        # ``register`` iff this equals its own name; ``None`` leaves execution in-process.
        self._boot_orchestrator: str | None = None
        # How this process was integrated at boot (``Pipelex.make(integration_mode=...)``): a boot argument like the
        # orchestrator, read back where a rule depends on whom the process runs methods for, such as the API server.
        self._integration_mode: IntegrationMode | None = None
        # Ambient probe claimed by a boot-orchestrator plugin (ISOLATED_EXECUTION_PROBE): True when
        # the current call runs inside an isolated sub-execution (a Temporal activity) whose emissions
        # must bypass the parent run's registered buffer. Core default never isolated (see
        # _never_in_isolated_execution); consumed by ReportingManager to route usage emissions.
        self._isolated_execution_probe: Callable[[], bool] = _never_in_isolated_execution
        self._pretty_print_mode_before_boot: PrettyPrintMode | None = None

    ############################################################
    # Class methods for singleton management
    ############################################################

    @classmethod
    def get_optional_instance(cls) -> "RuntimeHub | None":
        return cls._instance

    @classmethod
    def get_instance(cls) -> "RuntimeHub":
        if cls._instance is None:
            msg = "RuntimeHub is not initialized"
            raise RuntimeError(msg)
        return cls._instance

    @classmethod
    def set_instance(cls, runtime_hub: "RuntimeHub") -> None:
        cls._instance = runtime_hub

    ############################################################
    # Setters
    ############################################################

    # tools

    def setup_config(self, config_cls: type[ConfigRoot], *, config_overrides: dict[str, Any] | None = None, config_dir: Path | None = None):
        """Set the global configuration instance.

        Args:
            config_cls: The config root class to validate against.
            config_overrides: Optional dict deep-merged on top of all TOML layers
                as the highest-priority override. Useful for tests that need
                specific config without editing TOML files.
            config_dir: Optional explicit config dir. When provided, project/global
                layering is bypassed and the load becomes package defaults + this
                directory (the package layer always applies — it is what the TOML
                overrides *are* overrides of). Used by the doctor ``--global`` path
                so the hub reflects exactly the directory being reported on.
        """
        # ``load_config_validated`` rather than a load followed by a validate here, and the
        # difference is boot tolerance: a configuration a schema change left behind is replayed
        # through its ledger in memory and re-validated before this raises, so a stale file warns
        # instead of stopping the boot. See ``docs/migration-ledger.md`` → "Boot tolerance".
        self.set_config(config=config_manager.load_config_validated(config_cls=config_cls, extra_overrides=config_overrides, config_dir=config_dir))

    def set_config(self, config: ConfigRoot):
        if self._config is not None:
            log.warning("A second configuration was ignored, since one is already set")
            return
        self._config = config

    def reset_boot_state(self) -> None:
        """Release the process-global state a boot established: the config, the logs, and the boot-scoped flags.

        Called from both teardown paths — the normal ``_teardown_runtime`` and ``_release_after_failed_boot``
        — which is why the boot-scoped flags are cleared *here* rather than at either call site: a second
        hand-maintained release list is exactly what drifts.

        The flags are boot arguments, not configuration, so nothing reloads them: ``setup()`` writes both
        unconditionally on the way up, and without this a torn-down process answers ``get_boot_orchestrator()``
        with the previous boot's orchestrator (and ``is_dry_run_forced()`` with the previous boot's keyless
        verdict) while no boot is active at all.

        The isolated-execution probe is released for the same reason and needs it slightly more, because
        it is the one of the three a boot writes **conditionally** — only when a plugin claims
        ``HubSlot.ISOLATED_EXECUTION_PROBE`` in ``RuntimeBoot.setup``. A boot that claims nothing
        therefore *inherits* rather than overwrites, so the release is what a fresh ``RuntimeHub`` per
        boot would otherwise be the only thing providing. What this closes is the window both teardown
        paths open: between teardown and the next boot ``get_runtime_hub()`` still hands out the dead
        hub, and ``is_in_isolated_execution()`` is a module-level accessor (``ReportingManager`` reads
        it) that would answer with the torn-down boot's runtime split.

        The pretty-print mode is released for the same reason as the flags — boot writes it from
        ``[runtime.log]``, and a torn-down ``silent`` boot would otherwise keep silencing
        ``pretty_print(...)`` for everything else in the process — but it goes back to whatever the mode
        was *before* that boot wrote it, not to the class default. The two differ when a process sets the
        mode itself before booting: it gets that mode back, a boot that fails part-way included, rather
        than a ``RICH`` it never asked for. A mode assigned after boot is released too, since teardown
        restores the pre-boot mode whatever happened in between.
        """
        self._config = None
        self._is_dry_run_forced = False
        self._boot_orchestrator = None
        self._integration_mode = None
        self._method_file_store = LOCAL_METHOD_FILES
        self._template_file_stage = None
        self._memory_transport = IN_PROCESS_MEMORY_TRANSPORT
        self._isolated_execution_probe = _never_in_isolated_execution
        if self._pretty_print_mode_before_boot is not None:
            PrettyPrinter.mode = self._pretty_print_mode_before_boot
            self._pretty_print_mode_before_boot = None
        log.reset()

    def set_pretty_print_mode(self, *, mode: PrettyPrintMode) -> None:
        """Write the boot's pretty-print mode, remembering what it displaced so ``reset_boot_state`` can put it back.

        Only the first write of a boot is remembered, so a boot that writes the mode more than once still
        releases to the mode the process held before any of it happened.
        """
        if self._pretty_print_mode_before_boot is None:
            self._pretty_print_mode_before_boot = PrettyPrinter.mode
        PrettyPrinter.mode = mode

    def set_console_print_target(self, target: ConsoleTarget):
        """Resolve the stream ``get_console()`` prints to, and drop any console built or set before.

        The stream is the one current now, as the console built here used to capture it; the console
        itself is built when first asked for, because Rich is the ``cli`` extra and a process that never
        prints a table must not need it.
        """
        match target:
            case ConsoleTarget.STDOUT:
                self._console_print_stream = sys.stdout
            case ConsoleTarget.STDERR:
                self._console_print_stream = sys.stderr
            case _:
                msg = f"Invalid console target: {target}"
                raise ValueError(msg)
        self._console = None

    def set_console(self, console: "Console"):
        self._console = console

    def set_secrets_provider(self, secrets_provider: SecretsProviderAbstract):
        self._secrets_provider = secrets_provider

    def set_storage_provider(self, storage_provider: StorageProviderAbstract | None):
        self._storage_provider = storage_provider

    def set_document_converter(self, *, document_converter: DocumentConverterProtocol | None) -> None:
        self._document_converter = document_converter

    def set_audio_converter(self, *, audio_converter: AudioConverterProtocol | None) -> None:
        self._audio_converter = audio_converter

    def set_method_file_store(self, *, method_file_store: MethodFileStoreProtocol) -> None:
        self._method_file_store = method_file_store

    def set_template_file_stage(self, *, template_file_stage: "TemplateFileStageProtocol | None") -> None:
        self._template_file_stage = template_file_stage

    def set_memory_transport(self, *, memory_transport: MemoryTransportProtocol) -> None:
        self._memory_transport = memory_transport

    def set_telemetry_manager(self, telemetry_manager: TelemetryManagerAbstract):
        self._telemetry_manager = telemetry_manager

    # cogt

    def set_models_manager(self, models_manager: ModelManagerAbstract):
        self._models_manager = models_manager

    def set_sdk_client_manager(self, sdk_client_manager: SdkClientManager):
        self._sdk_client_manager = sdk_client_manager

    def set_inference_backend_registry(self, inference_backend_registry: "InferenceBackendRegistry"):
        self._inference_backend_registry = inference_backend_registry

    def set_model_lister_registry(self, model_lister_registry: "ModelListerRegistry"):
        self._model_lister_registry = model_lister_registry

    def set_orchestrator_registry(self, orchestrator_registry: "OrchestratorRegistry"):
        self._orchestrator_registry = orchestrator_registry

    def set_bundle_validator_registry(self, bundle_validator_registry: "BundleValidatorRegistry"):
        self._bundle_validator_registry = bundle_validator_registry

    def set_storage_provider_registry(self, storage_provider_registry: "StorageProviderRegistry"):
        self._storage_provider_registry = storage_provider_registry

    def set_secrets_provider_registry(self, secrets_provider_registry: "SecretsProviderRegistry"):
        self._secrets_provider_registry = secrets_provider_registry

    def set_service_error_vocabulary(self, *, service_error_vocabulary: "ServiceErrorVocabulary"):
        self._service_error_vocabulary = service_error_vocabulary

    def set_inference_manager(self, inference_manager: InferenceManagerProtocol):
        self._inference_manager = inference_manager

    def set_report_delegate(self, reporting_delegate: ReportingProtocol):
        self._report_delegate = reporting_delegate

    def set_content_generator(self, content_generator: ContentGeneratorProtocol):
        self._content_generator = content_generator

    def set_dry_run_forced(self, *, is_forced: bool) -> None:
        self._is_dry_run_forced = is_forced

    def is_dry_run_forced(self) -> bool:
        return self._is_dry_run_forced

    def set_boot_orchestrator(self, *, boot_orchestrator: str | None) -> None:
        self._boot_orchestrator = boot_orchestrator

    def get_boot_orchestrator(self) -> str | None:
        return self._boot_orchestrator

    def set_integration_mode(self, *, integration_mode: IntegrationMode | None) -> None:
        self._integration_mode = integration_mode

    def get_integration_mode(self) -> IntegrationMode | None:
        return self._integration_mode

    def set_isolated_execution_probe(self, probe: Callable[[], bool]) -> None:
        self._isolated_execution_probe = probe

    ############################################################
    # Getters
    ############################################################

    # tools

    def get_required_config(self) -> ConfigRoot:
        """Get the current configuration instance as an instance of a particular subclass of ConfigRoot. This should be used only from pipelex.tools.
            when getting the config from other projects, use their own project.get_config() method to get the Config
            with the proper subclass which is required for proper type checking.

        Returns:
            Config: The current configuration instance.

        Raises:
            RuntimeError: If the configuration has not been set.

        """
        if self._config is None:
            msg = "Config instance is not set. You must initialize Pipelex first."
            raise RuntimeError(msg)
        return self._config

    def get_optional_config(self) -> ConfigRoot | None:
        """Get the current configuration if it has been set, otherwise None.

        Non-raising counterpart to ``get_required_config``. Used by callers that must
        run before/around bootstrap (e.g. ``report_validation_error`` invoked from the
        doctor's setup helper when ``setup_config`` itself failed).
        """
        return self._config

    def get_console(self) -> "Console":
        """The console set, or the one on boot's print target, built on first use; a stderr console before boot.

        Raises:
            MissingDependencyError: If a console has to be built and Rich is not installed.
        """
        if self._console:
            return self._console
        if self._console_print_stream is not None:
            self._console = _make_console(file=self._console_print_stream)
            return self._console
        return _make_console(stderr=True)

    def get_required_secrets_provider(self) -> SecretsProviderAbstract:
        if self._secrets_provider is None:
            msg = "Secrets provider is not set. You must initialize Pipelex first."
            raise RuntimeError(msg)
        return self._secrets_provider

    def get_storage_provider(self) -> StorageProviderAbstract:
        if self._storage_provider is None:
            msg = "StorageProvider is not initialized"
            raise RuntimeError(msg)
        return self._storage_provider

    def get_optional_document_converter(self) -> DocumentConverterProtocol | None:
        return self._document_converter

    def get_optional_audio_converter(self) -> AudioConverterProtocol | None:
        return self._audio_converter

    def get_method_file_store(self) -> MethodFileStoreProtocol:
        return self._method_file_store

    def get_template_file_stage(self) -> "TemplateFileStageProtocol":
        if self._template_file_stage is None:
            msg = "The template file stage is not installed: a process booted with the kernel layer alone prints no template file"
            raise RuntimeError(msg)
        return self._template_file_stage

    def get_memory_transport(self) -> MemoryTransportProtocol:
        return self._memory_transport

    def get_telemetry_manager(self) -> TelemetryManagerAbstract:
        if self._telemetry_manager is None:
            msg = "TelemetryManager is not initialized"
            raise RuntimeError(msg)
        return self._telemetry_manager

    # cogt

    def get_required_models_manager(self) -> ModelManagerAbstract:
        if self._models_manager is None:
            msg = "ModelsManager is not initialized"
            raise RuntimeError(msg)
        return self._models_manager

    def get_sdk_client_manager(self) -> SdkClientManager:
        if self._sdk_client_manager is None:
            msg = "SdkClientManager is not initialized"
            raise RuntimeError(msg)
        return self._sdk_client_manager

    def get_inference_backend_registry(self) -> "InferenceBackendRegistry":
        if self._inference_backend_registry is None:
            msg = "InferenceBackendRegistry is not initialized"
            raise RuntimeError(msg)
        return self._inference_backend_registry

    def get_model_lister_registry(self) -> "ModelListerRegistry":
        if self._model_lister_registry is None:
            msg = "ModelListerRegistry is not initialized"
            raise RuntimeError(msg)
        return self._model_lister_registry

    def get_orchestrator_registry(self) -> "OrchestratorRegistry":
        if self._orchestrator_registry is None:
            msg = "OrchestratorRegistry is not initialized"
            raise RuntimeError(msg)
        return self._orchestrator_registry

    def get_bundle_validator_registry(self) -> "BundleValidatorRegistry":
        if self._bundle_validator_registry is None:
            msg = "BundleValidatorRegistry is not initialized"
            raise RuntimeError(msg)
        return self._bundle_validator_registry

    def get_storage_provider_registry(self) -> "StorageProviderRegistry":
        if self._storage_provider_registry is None:
            msg = "StorageProviderRegistry is not initialized"
            raise RuntimeError(msg)
        return self._storage_provider_registry

    def get_secrets_provider_registry(self) -> "SecretsProviderRegistry":
        if self._secrets_provider_registry is None:
            msg = "SecretsProviderRegistry is not initialized"
            raise RuntimeError(msg)
        return self._secrets_provider_registry

    def get_optional_service_error_vocabulary(self) -> "ServiceErrorVocabulary | None":
        return self._service_error_vocabulary

    def get_inference_manager(self) -> InferenceManagerProtocol:
        return self._inference_manager

    def get_report_delegate(self) -> ReportingProtocol:
        return self._report_delegate

    def get_required_content_generator(self) -> ContentGeneratorProtocol:
        if self._content_generator is None:
            msg = "ContentGenerator is not initialized"
            raise RuntimeError(msg)
        return self._content_generator

    def is_in_isolated_execution(self) -> bool:
        """True when the current call runs inside an isolated sub-execution whose side-effecting
        emissions must not be written into the parent run's registered (replay-deterministic) buffer.

        Delegates to the boot-orchestrator's claimed probe (a Temporal worker reports True while a
        call executes inside an activity); the core default is always False.
        """
        return self._isolated_execution_probe()


# Shorthand functions for accessing the singleton


def get_runtime_hub() -> RuntimeHub:
    return RuntimeHub.get_instance()


def set_runtime_hub(runtime_hub: RuntimeHub):
    RuntimeHub.set_instance(runtime_hub)


# root convenience functions

# tools


def get_required_config() -> ConfigRoot:
    return get_runtime_hub().get_required_config()


def get_optional_config() -> ConfigRoot | None:
    """Non-raising by contract: also covers the no-hub-at-all state, not just hub-without-config."""
    runtime_hub = RuntimeHub.get_optional_instance()
    return runtime_hub.get_optional_config() if runtime_hub is not None else None


def get_secrets_provider() -> SecretsProviderAbstract:
    return get_runtime_hub().get_required_secrets_provider()


def get_storage_provider() -> StorageProviderAbstract:
    return get_runtime_hub().get_storage_provider()


def get_optional_document_converter() -> DocumentConverterProtocol | None:
    """The converter that makes the PDF of an Office file a step reads, None when `[runtime.document_conversion]` names none."""
    return get_runtime_hub().get_optional_document_converter()


def get_optional_audio_converter() -> AudioConverterProtocol | None:
    """The converter that converts a recording a model cannot read or write, None when `[runtime.audio_conversion]` names none."""
    return get_runtime_hub().get_optional_audio_converter()


def get_method_file_store() -> MethodFileStoreProtocol:
    """The store activities read method files through, by their tree's digest (`pipelex.core.method_trees.method_files`)."""
    return get_runtime_hub().get_method_file_store()


def get_template_file_stage() -> "TemplateFileStageProtocol":
    """What the print stage of a `PipeDocGen` step needs a loaded method for, as the interpreter installed it."""
    return get_runtime_hub().get_template_file_stage()


def get_memory_transport() -> MemoryTransportProtocol:
    """How a leaf's working memory crosses into it and is typed again (`pipelex.core.memory.memory_transport`)."""
    return get_runtime_hub().get_memory_transport()


def get_class_registry() -> ClassRegistryAbstract:
    """Return the active class registry, respecting per-workflow library scoping.

    When a library_id is set in the current async context (e.g. inside a Temporal workflow),
    returns the library's scoped ClassRegistry. Otherwise, returns the global registry.

    Delegates to ``pipelex.system.registries.class_registry_access``, which sits below this module
    so that ``core.concepts`` — inside this module's own import closure — can reach the same
    accessor without a cycle. This is the public entry point; prefer it.
    """
    return _get_active_class_registry()


def get_telemetry_manager() -> TelemetryManagerAbstract:
    return get_runtime_hub().get_telemetry_manager()


def get_otel_tracer() -> "OTelTracer | None":
    return get_telemetry_manager().get_otel_tracer()


# cogt


def get_models_manager() -> ModelManagerAbstract:
    return get_runtime_hub().get_required_models_manager()


def get_model_deck() -> ModelDeck:
    return get_models_manager().get_model_deck()


def get_sdk_client_manager() -> SdkClientManager:
    return get_runtime_hub().get_sdk_client_manager()


def get_inference_backend_registry() -> "InferenceBackendRegistry":
    return get_runtime_hub().get_inference_backend_registry()


def get_model_lister_registry() -> "ModelListerRegistry":
    return get_runtime_hub().get_model_lister_registry()


def get_orchestrator_registry() -> "OrchestratorRegistry":
    return get_runtime_hub().get_orchestrator_registry()


def get_bundle_validator_registry() -> "BundleValidatorRegistry":
    return get_runtime_hub().get_bundle_validator_registry()


def get_optional_service_error_vocabulary() -> "ServiceErrorVocabulary | None":
    """Non-raising by contract: the error classifier runs on paths that may precede a boot, or follow a partial one.

    Covers the no-hub-at-all state and the hub booted without the plugins' contributions alike; the
    classifier then reads every error on the status ladder alone.
    """
    runtime_hub = RuntimeHub.get_optional_instance()
    return runtime_hub.get_optional_service_error_vocabulary() if runtime_hub is not None else None


def get_storage_provider_registry() -> "StorageProviderRegistry":
    return get_runtime_hub().get_storage_provider_registry()


def get_secrets_provider_registry() -> "SecretsProviderRegistry":
    return get_runtime_hub().get_secrets_provider_registry()


def get_inference_manager() -> InferenceManagerProtocol:
    return get_runtime_hub().get_inference_manager()


def get_llm_worker(
    llm_handle: str,
) -> LLMWorkerAbstract:
    return get_inference_manager().get_llm_worker(llm_handle=llm_handle)


def get_img_gen_worker(
    img_gen_handle: str,
) -> ImgGenWorkerAbstract:
    return get_inference_manager().get_img_gen_worker(img_gen_handle=img_gen_handle)


def get_extract_worker(
    extract_handle: str,
) -> ExtractWorkerAbstract:
    return get_inference_manager().get_extract_worker(extract_handle=extract_handle)


def get_report_delegate() -> ReportingProtocol:
    return get_runtime_hub().get_report_delegate()


def is_in_isolated_execution() -> bool:
    """Module-level accessor — see :meth:`RuntimeHub.is_in_isolated_execution`."""
    return get_runtime_hub().is_in_isolated_execution()


_content_generator_override: ContextVar[ContentGeneratorProtocol | None] = ContextVar("content_generator_override", default=None)


@contextmanager
def scoped_content_generator(content_generator: ContentGeneratorProtocol) -> Generator[None, None, None]:
    """Set ``content_generator`` as the active generator for the scope, then restore the prior value on exit.

    Inference operators (PipeLLM / PipeImgGen / PipeExtract / PipeSearch / PipeJudge / PipeStructure) resolve
    :func:`get_content_generator`; under a Temporal-enabled hub that default is
    ``ContentGeneratorInWorkflow``, which dispatches activities. An in-process run (e.g. the
    dry-run/validation activity body) wraps itself in this scope with an inline generator so its
    leaves never dispatch — the DRY mock lives at the cogt leaf, so the inline generator's leaves
    mock without dispatching and read storage only to load a stored text a prompt or a condition reads. ContextVar-scoped like
    :func:`pipelex.interpreter_hub.scoped_pipe_router`, so concurrent runs don't cross-contaminate.
    """
    prev = _content_generator_override.get()
    _content_generator_override.set(content_generator)
    try:
        yield
    finally:
        _content_generator_override.set(prev)


def is_dry_run_forced() -> bool:
    """True when the boot was keyless (``needs_inference=False``): every run is forced to DRY (D4)."""
    return get_runtime_hub().is_dry_run_forced()


def get_boot_orchestrator() -> str | None:
    """The orchestrator plugin this process booted under, or ``None`` for in-process execution.

    The read side of a boot argument, not of a setting: nothing in a ``pipelex.toml`` names it.
    A boot-orchestrator plugin gates its slot claim on ``boot_orchestrator == its own name``, and
    reads it back here at run time when it needs to know whether it owns the process.
    """
    return get_runtime_hub().get_boot_orchestrator()


def get_optional_integration_mode() -> IntegrationMode | None:
    """How this process was integrated at boot, or ``None`` when no boot is active (non-raising).

    The read side of a boot argument, as ``get_boot_orchestrator`` is: nothing in a ``pipelex.toml`` names it.
    """
    runtime_hub = RuntimeHub.get_optional_instance()
    return runtime_hub.get_integration_mode() if runtime_hub is not None else None


def resolve_run_mode_for_boot(*, requested: PipeRunMode) -> PipeRunMode:
    """Apply the keyless-boot forced-DRY flag to a requested run mode (eng review D4).

    The one place the flag is *applied*, sitting beside the accessor that reads it. Every factory
    that mints run params for a run **this process initiates** calls it — the pipe tier's
    ``PipeRunParamsFactory.make_run_params`` and the kernel tier's ``PipelexKernel.make`` — so
    ``needs_inference=False`` stays a property of the boot rather than of whichever entry point a
    caller happened to reach for. A second copy of the rule at a second factory is exactly how the
    two would drift apart.

    Note what this does NOT cover, deliberately: constructing a ``PipeRunParams`` or a
    ``CogtRunParams`` directly bypasses it, just as it bypasses every other factory-level default.
    Params handed to a worker over the wire are likewise untouched — the flag is a submitter-side
    contract, not a constraint on work this process executes for someone else.
    """
    if is_dry_run_forced() and requested.is_live:
        log.warning(
            "A live run was forced dry because this boot has no inference",
            fields={USER_ACTION_FIELD: "Boot with inference to get real outputs rather than synthetic mocks"},
        )
        return PipeRunMode.DRY
    return requested


def resolve_effective_run_mode(*, requested: PipeRunMode, is_mock_usage: bool) -> PipeRunMode:
    """The mode a run this process initiates takes on this boot: the requested mode, validated, then forced DRY when keyless.

    The REQUESTED mode is validated before the keyless-boot coercion (eng review D4), so a contract violation
    (``is_mock_usage`` on a LIVE request) fails loud on every boot: the coercion must not silently turn an illegal
    request into a legal one. Every entry point resolves its mode through it: the pipe tier's
    ``PipeRunParamsFactory.make_run_params``, ``pipeline_run_setup``, which needs the effective mode before it opens
    the run's tracer so that the trace states the mode the pipes run in, and the kernel tier's ``PipelexKernel.make``.
    It lives here, beside the flag it applies, so the kernel layer reaches it without importing the interpreter. A
    caller that opens a trace for a kernel run states this mode on its ``TraceContext``.

    Args:
        requested: The run mode the caller asked for.
        is_mock_usage: Whether the caller asked for the dry sub-flag that reports synthetic usage.

    Returns:
        The requested mode, or DRY when a keyless boot forces a LIVE request dry.

    Raises:
        ValueError: When ``is_mock_usage`` is set on a LIVE request.
    """
    check_mock_usage_requires_dry(run_mode=requested, is_mock_usage=is_mock_usage)
    return resolve_run_mode_for_boot(requested=requested)


def get_content_generator() -> ContentGeneratorProtocol:
    override = _content_generator_override.get()
    if override is not None:
        return override
    return get_runtime_hub().get_required_content_generator()


def get_secret(secret_id: str) -> str:
    return get_secrets_provider().get_secret(secret_id=secret_id)


_event_log_override: ContextVar["EventLogProtocol | None"] = ContextVar("event_log_override", default=None)


@contextmanager
def scoped_event_log(event_log: "EventLogProtocol") -> Generator[None, None, None]:
    """Pin ``event_log`` as the trace-event transport for the scope, then restore the prior value on exit.

    Both the write side (tracer emission, set up in ``pipeline_run_setup``) and the read
    side (``tracing_assembly.assemble_tracing``) prefer this override over building a new
    backend via ``make_event_log``, so emit and assemble share the SAME instance — which
    is what makes a plain in-memory event log usable for graph assembly (no external
    store bridges the two sides). A set override implies tracing-enabled: it is honored
    even when ``runtime.tracing.is_enabled`` is False.

    Usage events honor it too, ahead of everything else: ``ReportingManager`` writes a
    usage event emitted in the scope into this instance and nowhere else — not into an
    event log registered with ``set_event_log``, not into the per-process runner fallback —
    including inside an isolated sub-execution (``is_in_isolated_execution()`` true). So
    code running a leaf inside an activity can scope a fresh log around it, read the
    leaf's usage events back and return them with its result (each leaf's log with a
    ``writer_id`` of its own, since the leaves of one workflow attempt share its chain and
    would otherwise collide on the store key once gathered), which is how a backend
    with no shared tracing store, such as Mistral Workflows, gets a run's usage into the
    run's own log, where a replay rebuilds it from the recorded results. Being a
    ContextVar, the override reaches only code running in the context that set it and the
    tasks started from it, so an activity sees one only when its own code scoped it.

    Lifecycle: the machinery never calls ``cleanup`` on the instance and the read side does
    not ``close`` it — but the write-side tracer DOES call ``close()`` on its event log at
    teardown (``GraphTracer._reset``), which happens BEFORE the read side assembles. A scoped
    event log's ``close()`` must therefore be safe to call mid-lifecycle — idempotent or a
    no-op, as ``InMemoryEventLog``'s is. Scoping a backend whose ``close()`` releases a real
    resource (NDJSON file handle, DynamoDB client) would break its own assembly read. Mirrors
    :func:`pipelex.interpreter_hub.scoped_pipe_router`.
    """
    prev = _event_log_override.get()
    _event_log_override.set(event_log)
    try:
        yield
    finally:
        _event_log_override.set(prev)


def get_event_log_override() -> "EventLogProtocol | None":
    """Return the contextvar-scoped event-log override set by :func:`scoped_event_log`, or None."""
    return _event_log_override.get()


def get_console() -> "Console":
    """The Rich console the CLI prints its tables, panels and banners through.

    Raises:
        MissingDependencyError: If Rich is not installed.
    """
    runtime_hub = RuntimeHub.get_optional_instance()
    if runtime_hub:
        return runtime_hub.get_console()
    else:
        return _make_console(stderr=True)


def get_error_console() -> "Console":
    """The Rich console the CLI prints a failure's report through: always stderr, whatever boot's print target.

    ``get_console()`` prints to stdout by default, the stream a person pipes a command's data from, so a failure printed
    there would be read as the command's output; its report, and the traceback ``--traceback`` asks for, go to stderr.

    Raises:
        MissingDependencyError: If Rich is not installed.
    """
    return _make_console(stderr=True)
