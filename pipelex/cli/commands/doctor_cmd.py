"""Doctor command for checking Pipelex configuration health."""

from __future__ import annotations

import contextlib
import io
import sys
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from rich.markup import escape
from rich.panel import Panel
from rich.prompt import Confirm
from rich.text import Text

from pipelex import log
from pipelex.base_exceptions import PipelexConfigError
from pipelex.cli.commands.init.command import init_cmd
from pipelex.cli.commands.init.config_files import init_config
from pipelex.cli.commands.init.ui.types import InitFocus
from pipelex.cli.commands.login.api_key_store import find_pipelex_api_key
from pipelex.cli.commands.login.command import LOGIN_PASTE_COMMAND
from pipelex.cli.commands.migrate_cmd import apply_former_release_cleanup, apply_pending_migrations
from pipelex.cli.commands.update_cmd import update_cmd
from pipelex.cli.exceptions import PipelexCLIError
from pipelex.cli.project_trust import trust_command
from pipelex.cogt.exceptions import (
    CogtError,
    InferenceBackendCredentialsError,
    InferenceBackendLibraryError,
    InferenceBackendLibraryNotFoundError,
    InferenceBackendLibraryValidationError,
    ModelDeckNotFoundError,
    ModelDeckValidationError,
    PluginModelDeclarationError,
    RoutingProfileDisabledBackendError,
    RoutingProfileLibraryError,
    RoutingProfileLibraryNotFoundError,
)
from pipelex.cogt.model_backends.backend_credentials import BackendCredentialsErrorMsgFactory, BackendCredentialsReport
from pipelex.cogt.model_backends.backend_library import InferenceBackendLibrary
from pipelex.cogt.model_backends.credential_resolution import CredentialResolution
from pipelex.cogt.models.deck_manifest import (
    MANAGED_BACKEND_FILENAME,
    DeckFileStatus,
    DeckSyncReport,
    KitManagedArea,
    compute_sync_report,
    status_rich_label,
)
from pipelex.cogt.models.model_manager import ModelManager
from pipelex.config import get_config
from pipelex.core.validation import MIGRATE_COMMAND, raise_config_setup_error, report_validation_error
from pipelex.hosted.api_key_check import PIPELEX_API_KEY_PREFIX, is_well_formed_pipelex_api_key
from pipelex.hosted.client_factory import PIPELEX_API_KEY_ENV_KEY
from pipelex.hosted.error_rendering import PIPELEX_LOGIN_COMMAND
from pipelex.hosted.execution import configured_run_execution
from pipelex.hosted.run_config import RunExecution
from pipelex.interpreter_plugins.builtins import BUILTIN_PLUGINS, CORE_UNCONDITIONAL_PLUGIN_NAMES, ENTRY_POINT_GROUPS
from pipelex.kit.paths import get_kit_configs_dir
from pipelex.migration.exceptions import FormerReleaseConfigError, MigrationError
from pipelex.migration.former_release import RETIRED_BACKEND_NAMES, former_release_boot_blockers
from pipelex.migration.former_release_cleanup import clean_former_release
from pipelex.migration.run import config_directories_to_migrate, migrate_config_directories, scan_config_surface
from pipelex.plugins.discovery import build_registrar
from pipelex.plugins.exceptions import PluginError
from pipelex.plugins.inference_backend_registry import InferenceBackendRegistry
from pipelex.plugins.log_sink_registry import LogSinkRegistry
from pipelex.plugins.secrets_provider_registry import SecretsProviderRegistry
from pipelex.runtime_hub import RuntimeHub, get_console, set_runtime_hub
from pipelex.system.configuration.config_loader import CONFIG_REFUSED, config_manager, pydantic_error_behind
from pipelex.system.configuration.config_surface import PIPELEX_CONFIG_SURFACE_ID, TELEMETRY_CONFIG_SURFACE_ID, strip_reserved_meta
from pipelex.system.configuration.configs import PipelexConfig
from pipelex.system.console_target import ConsoleTarget
from pipelex.system.environment import get_optional_env
from pipelex.system.telemetry.telemetry_config import TELEMETRY_CONFIG_FILE_NAME, TelemetryConfig, telemetry_file_shape_context
from pipelex.tools.log.console_log_sink import ConsoleLogSink
from pipelex.tools.log.log_config import LogConfig
from pipelex.tools.log.log_redaction import redaction_patterns, scrub_secrets
from pipelex.tools.log.log_sink import LogSinkMethod
from pipelex.tools.misc.dict_utils import extract_vars_from_strings_recursive
from pipelex.tools.misc.exceptions import TomlError
from pipelex.tools.misc.json_utils import deep_update
from pipelex.tools.misc.placeholder import value_is_placeholder
from pipelex.tools.misc.toml_utils import load_toml_from_base_and_overrides, load_toml_from_path

if TYPE_CHECKING:
    from collections.abc import Mapping

    from pipelex.plugins.registrar import PluginRegistrar
    from pipelex.tools.secrets.secrets_provider_abstract import SecretsProviderAbstract


class ConfigLocationInfo(BaseModel):
    """Information about the resolved configuration location."""

    config_dir: str
    is_project_local: bool
    project_root: str | None = None
    global_config_dir: str
    #: The project's `.pipelex/` when it exists and is left unread because its folder is not trusted.
    ignored_project_config_dir: str | None = None


def gather_config_location() -> ConfigLocationInfo:
    """Gather information about the current configuration location.

    Returns:
        ConfigLocationInfo with resolved paths and location type.
    """
    effective_config_dir = config_manager.pipelex_config_dir
    project_root = config_manager.project_root
    project_config_dir = config_manager.project_config_dir
    global_config_dir = config_manager.global_config_dir
    ignored_project_config_dir = config_manager.ignored_project_config_dir

    return ConfigLocationInfo(
        config_dir=str(effective_config_dir),
        is_project_local=project_config_dir is not None,
        project_root=str(project_root) if project_root is not None else None,
        global_config_dir=str(global_config_dir),
        ignored_project_config_dir=str(ignored_project_config_dir) if ignored_project_config_dir is not None else None,
    )


class BackendFileReport(BaseModel):
    """Report on the health of an individual backend configuration file."""

    backend_name: str
    file_path: str
    is_valid: bool
    error_message: str | None = None
    has_kit_template: bool = False


def check_config_files(*, config_dir: Path | None = None) -> tuple[bool, int, str]:
    """Check if configuration files are present and main config is valid.

    Args:
        config_dir: Explicit config directory override (e.g. for --global).
            If None, uses layered resolution (project .pipelex/ → global ~/.pipelex/).

    Returns:
        Tuple of (is_healthy, missing_count, message)
    """
    effective_config_dir = config_dir or config_manager.pipelex_config_dir

    # Check for missing files
    try:
        missing_count = init_config(reset=False, dry_run=True, target_dir=effective_config_dir)
    except (PipelexCLIError, OSError) as exc:
        return False, 0, f"Error checking config files: {exc}"

    # Validate the merged config against the same scope the diagnostic is reporting on.
    # Threading config_dir through:
    #   - matches what setup_doctor_runtime will load (no silent shape disagreement),
    #   - and skips ensure_global_config_exists when --global is set, so this probe
    #     stays a check and never silently materializes ~/.pipelex/ on a fresh machine.
    pipelex_config_path = config_manager.resolve_config_file("pipelex.toml", config_dir=config_dir)
    if pipelex_config_path.exists():
        try:
            # Suppress stderr and stdout to prevent tracebacks from being printed
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                config = config_manager.load_config(config_dir=config_dir)
                PipelexConfig.model_validate(config)
        except CONFIG_REFUSED as config_error:
            # Both shapes a refusal takes: `ConfigRoot.__init__` translates pydantic's error into
            # `ConfigValidationError`, and `pydantic_error_behind` reaches back through it for the
            # field-level analysis. A refusal carrying no pydantic error at all keeps its own
            # message, which is then the whole account.
            validation_error = pydantic_error_behind(config_error=config_error)
            if validation_error is None:
                return False, 0, f"Configuration validation failed: {config_error}"
            report = report_validation_error(
                validation_error=validation_error,
                surface_id=PIPELEX_CONFIG_SURFACE_ID,
                config_dirs=[config_dir] if config_dir is not None else None,
            )
            return False, 0, f"Configuration validation failed:\n{report.message}"
        except (TomlError, OSError) as exc:
            return False, 0, f"Error loading pipelex.toml: {exc}"

    # Report results
    if missing_count == 0:
        return True, 0, "All configuration files present and valid"
    return False, missing_count, f"{missing_count} configuration file(s) missing"


class TelemetryConfigFinding(StrEnum):
    """What the telemetry probe found — the thing every caller branches on.

    A verdict rather than a sentence, and the reason is a bug this replaced: the fix machinery
    used to decide what it could repair by searching the *message* for `"format has changed"`,
    so rewording the row would have switched the whole `--fix` path off in silence.
    """

    HEALTHY = "healthy"
    NOT_FOUND = "not_found"
    UNPARSEABLE = "unparseable"
    OUT_OF_DATE = "out_of_date"
    INVALID = "invalid"

    @property
    def is_healthy(self) -> bool:
        return self is TelemetryConfigFinding.HEALTHY

    @property
    def is_out_of_date(self) -> bool:
        """Whether `pipelex migrate` is the remedy — the ledger explains this file."""
        return self is TelemetryConfigFinding.OUT_OF_DATE

    @property
    def is_repaired_by_initializing(self) -> bool:
        """Whether writing a fresh file is a repair here rather than a loss.

        True for exactly one finding. There is nothing in a file that is not there to preserve,
        while every other unhealthy state has the user's own settings in it — which is why an
        out-of-date file gets `pipelex migrate` and a broken one gets a person, not a reset.
        """
        return self is TelemetryConfigFinding.NOT_FOUND


class TelemetryConfigCheck(BaseModel):
    """The telemetry row of the health report: what was found, and how to say it."""

    model_config = ConfigDict(frozen=True)

    finding: TelemetryConfigFinding
    message: str

    @property
    def is_healthy(self) -> bool:
        return self.finding.is_healthy


def check_telemetry_config(*, config_dir: Path | None = None) -> TelemetryConfigCheck:
    """Check if telemetry configuration is valid, and if not, whether it is out of date or wrong.

    The second half is what keeps the remedy honest. A telemetry file the ledger can carry
    forward is migrated by `pipelex migrate`, which keeps every setting in it; telling that user
    to re-initialize would throw away their PostHog keys and their exporters to fix a file that
    was never broken.

    Args:
        config_dir: Explicit config directory override (e.g. for --global).
            If None, uses layered resolution (project .pipelex/ → global ~/.pipelex/).

    Returns:
        The finding and the message describing it.
    """
    telemetry_config_path = config_manager.resolve_config_file(TELEMETRY_CONFIG_FILE_NAME, config_dir=config_dir)

    try:
        toml_doc = load_toml_from_path(telemetry_config_path)
    except FileNotFoundError:
        return TelemetryConfigCheck(finding=TelemetryConfigFinding.NOT_FOUND, message="Telemetry configuration file not found")
    except TomlError as exc:
        return TelemetryConfigCheck(finding=TelemetryConfigFinding.UNPARSEABLE, message=f"TOML syntax error: {exc}")

    # Exactly as the loader reads it: `[meta]` is reserved for the migration machinery and is
    # stripped before validation, so a file carrying one must not be reported as invalid here
    # while booting perfectly well.
    strip_reserved_meta(config_dict=toml_doc)

    # The file is read as written, with no variable substituted: this row reports on its shape, so a secret named
    # through a placeholder is well formed here, and whether it reaches the process is the boot's to say.
    try:
        telemetry_config = TelemetryConfig.model_validate(toml_doc, context=telemetry_file_shape_context())
    except ValidationError as exc:
        return _telemetry_is_out_of_date_or_wrong(validation_error=exc, config_path=telemetry_config_path)
    # The PostHog mode alone would read "off" for a file whose spans still reach an [[otlp]] exporter or Langfuse, so
    # the destinations of Pipelex's spans are named beside it.
    span_destinations = ", ".join(telemetry_config.operator_span_destinations()) or "none"
    return TelemetryConfigCheck(
        finding=TelemetryConfigFinding.HEALTHY,
        message=f"Telemetry configured (mode: {telemetry_config.custom_posthog.mode}; span destinations: {span_destinations})",
    )


def _telemetry_is_out_of_date_or_wrong(*, validation_error: ValidationError, config_path: Path) -> TelemetryConfigCheck:
    """Ask the ledger which of the two this is, and say so.

    The scan is aimed at the directory the probe actually read, not at the directories a real
    migration walks, and the answer is read off the plan for the file the probe read: this row
    reports on one file, and answering it with a finding about the other tier — or about the
    `telemetry_*.toml` tier file beside it in the same directory — would name a file the reader
    is not looking at, and send them to a migration that leaves the error on this one behind.

    **A failure inside the scan never takes the health report down with it.** The same rule the
    boot retry and `report_validation_error` follow, and it costs more here than anywhere else: an
    exception escaping this probe reaches the doctor's own outer handler, which prints one line
    and exits — so a packaging problem of ours would replace every row the user came for. Falling
    back to `INVALID` under-reports at worst, and the field-level analysis it carries is what the
    reader needs either way. The catch stays narrow, so a bug in our applier surfaces as itself.
    """
    try:
        report = scan_config_surface(surface_id=TELEMETRY_CONFIG_SURFACE_ID, config_dirs=[config_path.parent])
    except (MigrationError, OSError):
        report = None
    own_plan = next((plan for plan in report.plans if plan.file_path == config_path), None) if report is not None else None
    if own_plan is not None and own_plan.did_change:
        return TelemetryConfigCheck(
            finding=TelemetryConfigFinding.OUT_OF_DATE,
            message=f"Configuration is out of date — run '{MIGRATE_COMMAND}' to bring it up to date",
        )
    message = f"Invalid configuration:\n{report_validation_error(validation_error=validation_error).message}"
    if own_plan is not None and not own_plan.is_clean:
        message += f"\nThe migration found something here it will not do on its own — run '{MIGRATE_COMMAND} --dry-run' for the detail."
    return TelemetryConfigCheck(finding=TelemetryConfigFinding.INVALID, message=message)


class PendingMigrationsFinding(StrEnum):
    """What a dry run of `pipelex migrate` found on this machine.

    One member per *next move*, which is the only thing they disagree about: nothing to do, run the
    command, read the notes, or we could not look. The last one is deliberately not folded into the
    others — a packaging problem of ours must not be reported as a finding about the user's files.
    """

    UP_TO_DATE = "up_to_date"
    PENDING = "pending"
    NEEDS_ATTENTION = "needs_attention"
    UNAVAILABLE = "unavailable"

    @property
    def is_healthy(self) -> bool:
        return self is PendingMigrationsFinding.UP_TO_DATE

    @property
    def is_repaired_by_migrating(self) -> bool:
        """Whether `pipelex migrate` has something to write here.

        True for `PENDING` alone, and it stays true when that same run also leaves something for a
        person: the command migrates the files it can either way, and the notes are read after.
        """
        return self is PendingMigrationsFinding.PENDING

    @property
    def is_uncheckable(self) -> bool:
        """Whether the question went unanswered, which is neither a yes nor a no."""
        return self is PendingMigrationsFinding.UNAVAILABLE


class PendingMigrationsCheck(BaseModel):
    """The configuration-migration row: what a dry run found, and which files it was about."""

    model_config = ConfigDict(frozen=True)

    finding: PendingMigrationsFinding
    message: str

    migratable_files: list[str] = Field(default_factory=list[str])
    """The files `pipelex migrate` would rewrite, each backed up first."""

    attention_files: list[str] = Field(default_factory=list[str])
    """The files carrying something the command will not do on its own.

    A file can be on both lists: an entry that conflicts partway through is blocked, and the
    operations of it that applied before the conflict are still written."""

    former_release_files: list[str] = Field(default_factory=list[str])
    """The files the command cleans up first: what a release that ran on the Pipelex Gateway left, each
    rewritten without it or removed, a copy of each kept."""

    former_release_blocks_boot: bool = False
    """Whether what that release left stops this machine's boot until it is cleaned up: read off the files that boot
    merges, the project's own bases included, never off one directory alone."""

    boot_still_blocked: bool = False
    """Whether a boot of this machine would still be refused once the command has run: the cleanup's own check, on the
    files as it would leave them. The command cannot fix this, so its dry run, which says why, is the remedy."""

    @property
    def is_healthy(self) -> bool:
        return self.finding.is_healthy


def check_pending_migrations() -> PendingMigrationsCheck:
    """Whether `pipelex migrate` has anything to do on this machine, and to which files.

    A boot does not tell anyone this. A stale configuration the ledger can explain boots with a
    warning, and the agent CLI silences its own logging before anything can emit one — so asking
    is the only way a machine consumer ever learns that a migration is pending. This row is the
    asking.

    **It takes no directory, and that is the decision rather than an omission.** Every other check
    reports on a *file* and is scoped to the directory the doctor was pointed at, `--global`
    included. This one reports on a *command*, and `pipelex migrate` has no `--global`: it walks
    the global `~/.pipelex/` and the project `.pipelex/` both. A row scoped narrower would name a
    command that then rewrites a file the row never mentioned, which is the one surprise a tool
    that writes to a user's files must not spring. Over-reporting is legible instead — every file
    is named with its full path, so a reader sees which directory each one is in.

    The dry run is the command's own, so this is not an approximation of what `pipelex migrate`
    would do. It is that run, with the writing switched off.

    **A failure inside the scan is reported as a failure to check**, never as a finding about the
    user's files and never as an exception — an exception here reaches `doctor_cmd`'s outer
    handler, which prints one line and exits, so a broken packaged ledger would replace every row
    the user came for. The catch stays narrow, so a bug in our applier still surfaces as itself.

    **The command's first step is the cleanup of a former release**, and the row reports it too: the
    files a release that ran on the Pipelex Gateway left, which the command
    removes or rewrites, and whether what is in them stops the boot. That verdict is the boot's own
    check over the files it merges, home and project together: a project booting on bases of its own
    is not told it cannot start because of the home's, and a profile one directory activates from
    the other is not missed. The replay leaves the files the cleanup removes out of its walk, as the
    command does.
    """
    config_dirs = config_directories_to_migrate()
    try:
        cleanup = clean_former_release(config_dirs=config_dirs, dry_run=True)
        report = migrate_config_directories(config_dirs=config_dirs, dry_run=True, skipped_paths=cleanup.removed_paths)
        former_release_blocks_boot = bool(
            former_release_boot_blockers(
                backends_library_paths=config_manager.backends_file_paths(),
                routing_profile_library_paths=config_manager.routing_profiles_file_paths(),
            )
        )
    except (MigrationError, OSError) as exc:
        return PendingMigrationsCheck(
            finding=PendingMigrationsFinding.UNAVAILABLE,
            message=f"Could not check for pending migrations: {exc}",
        )

    if report.is_clean and cleanup.is_clean:
        return PendingMigrationsCheck(
            finding=PendingMigrationsFinding.UP_TO_DATE,
            message="Every configuration file is at the current schema",
        )

    former_release_files = [str(file.file_path) for file in cleanup.files if not file.is_blocked]
    migratable_files = [str(plan.file_path) for plan in report.changed_plans]
    # In the order the run visited them, and deduplicated: one file can be both blocked and
    # carrying a path the schema cannot explain.
    attention_paths = {plan.file_path for plan in report.blocked_plans} | {plan.file_path for plan in report.unexplained_plans}
    attention_files = [str(file.file_path) for file in cleanup.blocked_files]
    attention_files += [str(plan.file_path) for plan in report.plans if plan.file_path in attention_paths]

    sentences: list[str] = []
    if former_release_files:
        sentence = (
            f"{len(former_release_files)} file(s) carry what a former release left for the Pipelex Gateway, which '{MIGRATE_COMMAND}' cleans up"
        )
        if former_release_blocks_boot:
            sentence += " — Pipelex cannot start until it does"
        sentences.append(sentence)
    if migratable_files:
        sentences.append(f"{len(migratable_files)} configuration file(s) can be brought up to date by '{MIGRATE_COMMAND}'")
    if attention_files:
        sentences.append(f"{len(attention_files)} configuration file(s) need a look — run '{MIGRATE_COMMAND} --dry-run' for the detail")
    if cleanup.still_blocking:
        # The cleanup's own check, run on the files as it would leave them: what a cleanup run from another project
        # left half done, above all, which no file here carries any more.
        sentences.append(f"Pipelex would still not start once '{MIGRATE_COMMAND}' has run — '{MIGRATE_COMMAND} --dry-run' says why")
    has_work = bool(migratable_files or former_release_files)
    return PendingMigrationsCheck(
        finding=PendingMigrationsFinding.PENDING if has_work else PendingMigrationsFinding.NEEDS_ATTENTION,
        message="; ".join(sentences),
        migratable_files=migratable_files,
        attention_files=attention_files,
        former_release_files=former_release_files,
        former_release_blocks_boot=former_release_blocks_boot,
        boot_still_blocked=bool(cleanup.still_blocking),
    )


class PipelexApiKeyFinding(StrEnum):
    """What the Pipelex API key row found, for a setup whose runs execute on the hosted Pipelex API."""

    SET = "set"
    NOT_A_PIPELEX_KEY = "not_a_pipelex_key"
    MISSING = "missing"

    @property
    def is_healthy(self) -> bool:
        match self:
            case PipelexApiKeyFinding.SET:
                return True
            case PipelexApiKeyFinding.NOT_A_PIPELEX_KEY | PipelexApiKeyFinding.MISSING:
                return False


class PipelexApiKeyCheck(BaseModel):
    """The Pipelex API key row of the health report: whether hosted runs have a key to send, never the key itself."""

    model_config = ConfigDict(frozen=True)

    finding: PipelexApiKeyFinding
    message: str

    @property
    def is_healthy(self) -> bool:
        return self.finding.is_healthy


def check_pipelex_api_key_set() -> PipelexApiKeyCheck:
    """Whether a Pipelex API key is set where a hosted run reads it: `PIPELEX_API_KEY`, else the one saved in the home `.env`.

    Only its presence and its shape are checked, with no call to the hosted API, and the key is never quoted.
    """
    api_key = find_pipelex_api_key()
    if api_key is None:
        return PipelexApiKeyCheck(
            finding=PipelexApiKeyFinding.MISSING,
            message=f"No Pipelex API key is set ({PIPELEX_API_KEY_ENV_KEY}): run '{PIPELEX_LOGIN_COMMAND}' to get one",
        )
    if not is_well_formed_pipelex_api_key(api_key=api_key):
        return PipelexApiKeyCheck(
            finding=PipelexApiKeyFinding.NOT_A_PIPELEX_KEY,
            message=(
                f"{PIPELEX_API_KEY_ENV_KEY} does not look like a Pipelex API key, which starts with {PIPELEX_API_KEY_PREFIX}: "
                f"run '{PIPELEX_LOGIN_COMMAND}' to replace it"
            ),
        )
    return PipelexApiKeyCheck(
        finding=PipelexApiKeyFinding.SET,
        message=f"A Pipelex API key is set ({PIPELEX_API_KEY_ENV_KEY}); the hosted API checks it when a run sends it",
    )


def resolve_doctor_run_execution() -> RunExecution:
    """Where runs execute by default, which decides what this setup needs; local when the configuration does not load.

    A hosted run boots nothing on this machine, so a hosted setup needs a Pipelex API key and no provider key.
    """
    try:
        return configured_run_execution()
    except PipelexConfigError:
        return RunExecution.LOCAL


#: The setting that makes runs execute on the hosted Pipelex API, as the report quotes it.
HOSTED_EXECUTION_SETTING = '[run] execution = "hosted"'
#: How the report says that a row only matters for runs on this machine.
LOCAL_RUNS_ONLY_NOTE = "Needed only for --local runs: runs execute on the hosted Pipelex API by default"


def check_backend_credentials(*, config_dir: Path | None = None) -> tuple[bool, dict[str, BackendCredentialsReport], str]:
    """Check if backend credentials are properly configured.

    Args:
        config_dir: Explicit config directory override (e.g. for --global).
            If None, uses layered resolution (project .pipelex/ → global ~/.pipelex/).

    Returns:
        Tuple of (is_healthy, backend_reports_dict, summary_message)
    """
    backends_file_paths = config_manager.backends_file_paths(config_dir=config_dir)

    if not backends_file_paths[0].exists():
        return False, {}, "Backend configuration file not found"

    try:
        backends_dict = load_toml_from_base_and_overrides(paths=backends_file_paths)
        backend_reports: dict[str, BackendCredentialsReport] = {}
        all_backends_valid = True

        for backend_name, backend_dict in backends_dict.items():
            # Skip internal backend, and a retired one: its table is what a former release left, which the migrations
            # row names the cleanup for, and its key is no remedy, since this release has no such backend to reach.
            if backend_name == "internal" or backend_name in RETIRED_BACKEND_NAMES:
                continue

            # Only check enabled backends
            if isinstance(backend_dict, dict):
                enabled = backend_dict.get("enabled", True)  # type: ignore[union-attr]
            else:
                enabled = True
            if not enabled:
                continue

            # Extract all variable placeholders from the backend config
            required_vars_set = extract_vars_from_strings_recursive(backend_dict)
            required_vars = sorted(required_vars_set)

            # Check status of each variable
            missing_vars: list[str] = []
            placeholder_vars: list[str] = []

            for var_name in required_vars:
                var_value = get_optional_env(var_name)
                if var_value is None:
                    missing_vars.append(var_name)
                elif value_is_placeholder(var_value):
                    placeholder_vars.append(var_name)

            # Determine if all credentials are valid for this backend
            backend_valid = len(missing_vars) == 0 and len(placeholder_vars) == 0

            # Create report for this backend
            backend_report = BackendCredentialsReport(
                backend_name=backend_name,
                required_vars=required_vars,
                missing_vars=missing_vars,
                placeholder_vars=placeholder_vars,
                all_credentials_valid=backend_valid,
            )
            backend_reports[backend_name] = backend_report

            if not backend_valid:
                all_backends_valid = False

        if all_backends_valid:
            backend_count = len(backend_reports)
            return True, backend_reports, f"All {backend_count} enabled backend(s) have valid credentials"

        # Count backends with issues
        backends_with_issues = sum(1 for r in backend_reports.values() if not r.all_credentials_valid)
        return False, backend_reports, f"{backends_with_issues} backend(s) have missing or invalid credentials"

    except Exception as exc:  # ruff: ignore[blind-except]
        # Doctor probe: the credential scan spans TOML load, env lookups and placeholder checks; any failure is reported as a finding.
        return False, {}, f"Error checking backend credentials: {exc}"


def check_kit_template_exists(backend_name: str) -> bool:
    """Check if a kit template exists for the given backend.

    Args:
        backend_name: Name of the backend to check

    Returns:
        True if a template exists in the kit, False otherwise
    """
    try:
        kit_configs_dir = get_kit_configs_dir()
        # The kit configs are in a Traversable (from importlib.resources)
        # We need to check if the backend file exists
        backends_dir = kit_configs_dir / "inference" / "backends"
        backend_file = backends_dir / f"{backend_name}.toml"

        # For Traversable, we check if it's a file
        return backend_file.is_file()
    except Exception:  # ruff: ignore[blind-except]
        # Doctor probe: kit-template existence is a best-effort bool check; any lookup failure means "no template".
        return False


def replace_backend_file(backend_name: str, *, dry_run: bool = False, config_dir: Path | None = None) -> bool:
    """Replace a backend configuration file with the kit template.

    Args:
        backend_name: Name of the backend to replace
        dry_run: If True, only report what would be done without actually doing it
        config_dir: Explicit config directory path. If None, uses config_manager.pipelex_config_dir.

    Returns:
        True if successful, False otherwise
    """
    try:
        # Get kit template path
        kit_configs_dir = get_kit_configs_dir()
        template_file = kit_configs_dir / "inference" / "backends" / f"{backend_name}.toml"

        if not template_file.is_file():
            return False

        # Read template content
        template_content = template_file.read_text(encoding="utf-8")

        # Determine target path
        resolved_config_dir = config_dir or config_manager.pipelex_config_dir
        target_dir = resolved_config_dir / "inference" / "backends"
        target_file = target_dir / f"{backend_name}.toml"

        if dry_run:
            return True

        # Ensure target directory exists
        target_dir.mkdir(parents=True, exist_ok=True)

        # Write the file
        target_file.write_text(template_content, encoding="utf-8")
        return True

    except Exception:  # ruff: ignore[blind-except]
        # Doctor --fix helper: the kit-template copy is best-effort; any failure means "could not replace" (returns False).
        return False


def _is_error_about_backend(*, exc: BaseException, backend_name: str, backend_file_path: str) -> bool:
    """Charge a load failure to the backend it declares, never to one whose name merely appears in its prose.

    The loader stamps ``backend_name`` on every error it raises about one backend. An error that
    declares none — a TOML syntax error from the file reader, say — is charged by the file it names.
    A bare name match is not enough: the loader's explanations name other backends in passing.
    """
    if isinstance(exc, CogtError) and exc.backend_name is not None:
        return exc.backend_name == backend_name
    return backend_file_path in str(exc)


def check_backend_files(
    *, secrets_provider: SecretsProviderAbstract, config_dir: Path | None = None
) -> tuple[bool, dict[str, BackendFileReport], str]:
    """Check individual backend configuration files for validity.

    Args:
        secrets_provider: The provider the configuration selects. The probe resolves no credential, so it
            never asks it anything; the load takes it all the same.
        config_dir: Explicit config directory override (e.g. for --global).
            If None, uses layered resolution (project .pipelex/ → global ~/.pipelex/).

    Returns:
        Tuple of (is_healthy, backend_file_reports_dict, summary_message)
    """
    backends_dir_path = config_manager.resolve_config_file("inference/backends", config_dir=config_dir)

    if not backends_dir_path.exists():
        return True, {}, "No backend files to check"

    # Get list of enabled backends from the backends document (base plus the personal overrides)
    backends_file_paths = config_manager.backends_file_paths(config_dir=config_dir)
    if not backends_file_paths[0].exists():
        return True, {}, "No backends.toml to check"

    try:
        backends_dict = load_toml_from_base_and_overrides(paths=backends_file_paths)
    except (TomlError, OSError) as exc:
        return False, {}, f"Error loading backends.toml: {exc}"

    backend_file_reports: dict[str, BackendFileReport] = {}
    all_valid = True

    # Check each enabled backend
    for backend_name, backend_dict in backends_dict.items():
        # Skip internal backend
        if backend_name == "internal":
            continue

        # Only check enabled backends
        if isinstance(backend_dict, dict):
            the_backend_dict: dict[str, Any] = backend_dict  # type: ignore[reportUnknownMemberType]
            enabled = the_backend_dict.get("enabled", True)
        else:
            enabled = True

        if not enabled:
            continue

        # Check if backend file exists
        backend_file = backends_dir_path / f"{backend_name}.toml"
        backend_file_path = str(backend_file)

        if not backend_file.exists():
            # No separate file - this is OK, configuration might be inline
            continue

        # Try to validate the backend file by loading it
        is_valid = True
        error_message = None

        try:
            # Create a temporary backend library and try to load this backend
            temp_library = InferenceBackendLibrary.make_empty()

            # This row reports on file shape, so the load resolves no credential: a backend
            # whose credentials do not resolve is the Credentials row's finding, not this one's.
            # A malformed file stays fatal on such a load, which is what this probe exists to
            # catch, and so do the library's refusals of an enabled backend that declares no
            # model or still carries `model_specs_section`.
            temp_library.load(
                secrets_provider=secrets_provider,
                backends_library_paths=backends_file_paths,
                backends_dir_path=str(backends_dir_path),
                include_disabled=False,
                credentials=CredentialResolution.SKIP,
            )

        except Exception as exc:  # ruff: ignore[blind-except]
            # Doctor probe: a backend load can fail in many ways, and every probe sees the same first
            # failure since the loader stops there — so only the backend the error is about records it.
            if _is_error_about_backend(exc=exc, backend_name=backend_name, backend_file_path=backend_file_path):
                is_valid = False
                error_message = str(exc)
                all_valid = False

        # Check if kit template exists for this backend
        has_kit_template = check_kit_template_exists(backend_name)

        # Create report
        backend_file_report = BackendFileReport(
            backend_name=backend_name,
            file_path=backend_file_path,
            is_valid=is_valid,
            error_message=error_message,
            has_kit_template=has_kit_template,
        )
        backend_file_reports[backend_name] = backend_file_report

    if all_valid:
        return True, backend_file_reports, "All backend files are valid"

    # Count backends with issues
    invalid_count = sum(1 for r in backend_file_reports.values() if not r.is_valid)
    return False, backend_file_reports, f"{invalid_count} backend file(s) have validation errors"


def display_health_report(
    *,
    config_healthy: bool,
    config_message: str,
    config_missing_count: int,
    pending_migrations_check: PendingMigrationsCheck,
    telemetry_check: TelemetryConfigCheck,
    backends_healthy: bool,
    backends_message: str,
    backend_credential_reports: dict[str, BackendCredentialsReport],
    models_healthy: bool,
    models_message: str,
    backend_file_reports: dict[str, BackendFileReport],
    deck_healthy: bool,
    deck_message: str,
    deck_report: DeckSyncReport,
    internal_backend_healthy: bool,
    internal_backend_message: str,
    internal_backend_report: DeckSyncReport,
    config_location: ConfigLocationInfo,
    fix_mode: bool = False,
    models_skipped: bool = False,
    log_sink_check: LogSinkCheck | None = None,
    plugins_check: PluginsCheck | None = None,
    secrets_provider_check: SecretsProviderCheck | None = None,
    run_execution: RunExecution = RunExecution.LOCAL,
    pipelex_api_key_check: PipelexApiKeyCheck | None = None,
) -> None:
    """Display a comprehensive health report.

    Args:
        config_healthy: Whether config files check passed
        config_message: Message about config files status
        config_missing_count: Number of missing config files
        pending_migrations_check: What a dry run of `pipelex migrate` found, across every surface
        telemetry_check: What the telemetry probe found, and the sentence for it
        backends_healthy: Whether backends check passed
        backends_message: Message about backends status
        backend_credential_reports: Dict of backend credential reports
        models_healthy: Whether models check passed
        models_message: Message about models status
        backend_file_reports: Dict of backend file validation reports
        deck_healthy: Whether the model deck is in sync with the kit shipped by this pipelex version
        deck_message: Summary message about deck sync status
        deck_report: Per-file sync status report (used to render the per-file detail when not healthy)
        internal_backend_healthy: Whether backends/internal.toml is in sync with the kit, like the deck
        internal_backend_message: Summary message about its sync status
        internal_backend_report: Its sync status report, rendered like the deck's
        config_location: Resolved configuration location information
        fix_mode: Whether we're in interactive fix mode (--fix flag)
        models_skipped: True when check_models was bypassed because config is broken — render
            the Models row as a yellow advisory and suppress its standalone Solutions entry,
            since the Config Files row already steers the user.
        log_sink_check: What the runtime setup found about ``[runtime.log] sink``; None when the
            setup never ran, in which case the row is not rendered.
        plugins_check: What the runtime setup found when it discovered the plugins; None when it
            never did, in which case the row is not rendered.
        secrets_provider_check: What the runtime setup found when it built the secrets provider;
            None when it never did, in which case the row is not rendered.
        run_execution: Where runs execute by default. On the hosted Pipelex API, the backend credentials and the
            models rows are reported as needed only for `--local` runs, and the Pipelex API key row counts instead.
        pipelex_api_key_check: What the Pipelex API key row found; None when runs execute on this machine, in which
            case the row is not rendered.
    """
    log_sink_healthy = log_sink_check is None or log_sink_check.is_healthy
    plugins_healthy = plugins_check is None or plugins_check.is_healthy
    secrets_provider_healthy = secrets_provider_check is None or secrets_provider_check.is_healthy
    local_inference_counts = not run_execution.is_hosted
    pipelex_api_key_healthy = pipelex_api_key_check is None or pipelex_api_key_check.is_healthy
    all_healthy = (
        config_healthy
        and pending_migrations_check.is_healthy
        and telemetry_check.is_healthy
        and (backends_healthy or not local_inference_counts)
        and (models_healthy or not local_inference_counts)
        and pipelex_api_key_healthy
        and deck_healthy
        and internal_backend_healthy
        and log_sink_healthy
        and plugins_healthy
        and secrets_provider_healthy
    )

    # Overall status panel
    if all_healthy:
        status_text = Text("Overall Status: ✅ All systems healthy", style="bold green")
    else:
        status_text = Text("Overall Status: ⚠️  Issues Found", style="bold yellow")

    status_panel = Panel(
        status_text,
        title="[bold cyan]Pipelex Health Check[/bold cyan]",
        border_style="cyan" if all_healthy else "yellow",
        padding=(1, 2),
    )
    console = get_console()
    console.print()
    console.print(status_panel)
    console.print()

    # Configuration Location section
    console.print("[bold]Configuration Location[/bold]")
    if config_location.is_project_local:
        console.print(f"  [green]✓[/green] Using project config: [cyan]{escape(config_location.config_dir)}[/cyan]")
        console.print(f"  [dim]Project root: {escape(str(config_location.project_root))}[/dim]")
        console.print(f"  [dim]Global config: {escape(config_location.global_config_dir)}[/dim]")
    else:
        console.print(f"  [green]✓[/green] Using global config: [cyan]{escape(config_location.config_dir)}[/cyan]")
        if config_location.ignored_project_config_dir is not None:
            ignored_config_dir = config_location.ignored_project_config_dir
            command = trust_command(folder=Path(ignored_config_dir).parent)
            console.print(f"  [yellow]⚠[/yellow] Ignored, its folder is not trusted: [cyan]{escape(ignored_config_dir)}[/cyan]")
            console.print(f"  [dim]If you trust what it holds, run:[/dim] [cyan]{escape(command)}[/cyan]")
        else:
            console.print("  [dim]No project .pipelex/ directory found[/dim]")
    console.print()

    # Configuration Files section
    console.print("[bold]Configuration Files[/bold]")
    if config_healthy:
        console.print(f"  [green]✓[/green] {escape(config_message)}")
    else:
        console.print(f"  [red]✗[/red] {escape(config_message)}")
    console.print()

    # Configuration Migrations section. It sits next to Configuration Files because it is about
    # the same files — what the installed pipelex would change in them, rather than what it can read.
    console.print("[bold]Configuration Migrations[/bold]")
    _print_pending_migrations(check=pending_migrations_check)
    console.print()

    # Telemetry Configuration section
    console.print("[bold]Telemetry Configuration[/bold]")
    if telemetry_check.is_healthy:
        console.print(f"  [green]✓[/green] {escape(telemetry_check.message)}")
    else:
        console.print(f"  [red]✗[/red] {escape(telemetry_check.message)}")
    console.print()

    # Plugins section: the discovery boot runs, so a plugin that stops it is a row rather than the
    # end of the report.
    if plugins_check is not None:
        console.print("[bold]Plugins[/bold]")
        if plugins_check.is_healthy:
            console.print(f"  [green]✓[/green] {escape(plugins_check.message)}")
        else:
            console.print(f"  [red]✗[/red] {escape(plugins_check.message)}")
        console.print()

    # Secrets Provider section: built before the sink, as at boot, because the sink's settings and the
    # backends' credentials resolve through it.
    if secrets_provider_check is not None:
        console.print("[bold]Secrets Provider[/bold]")
        if secrets_provider_check.is_healthy:
            console.print(f"  [green]✓[/green] {escape(secrets_provider_check.message)}")
        else:
            console.print(f"  [red]✗[/red] {escape(secrets_provider_check.message)}")
        console.print()

    # Log Sink section: where this very report's lines go, so a token nobody registered is a row
    # rather than the end of the report.
    if log_sink_check is not None:
        console.print("[bold]Log Sink[/bold]")
        if log_sink_check.is_healthy:
            console.print(f"  [green]✓[/green] {escape(log_sink_check.message)}")
        else:
            console.print(f"  [red]✗[/red] {escape(log_sink_check.message)}")
        console.print()

    # Pipelex API Key section: what a hosted run sends, and the only credential a hosted setup needs
    if pipelex_api_key_check is not None:
        console.print("[bold]Pipelex API Key[/bold]")
        if pipelex_api_key_check.is_healthy:
            console.print(f"  [green]✓[/green] {escape(pipelex_api_key_check.message)}")
        else:
            console.print(f"  [red]✗[/red] {escape(pipelex_api_key_check.message)}")
        console.print(f"  [dim]Runs execute on the hosted Pipelex API by default ({escape(HOSTED_EXECUTION_SETTING)})[/dim]")
        console.print()

    # Backend Credentials section
    console.print("[bold]Backend Credentials[/bold]")
    if backends_healthy:
        console.print(f"  [green]✓[/green] {escape(backends_message)}")
    elif not local_inference_counts:
        # A hosted run boots nothing here, so the provider keys it lacks are information, not a fault.
        console.print(f"  [dim]ℹ {escape(backends_message)}[/dim]")
        console.print(f"  [dim]{LOCAL_RUNS_ONLY_NOTE}.[/dim]")
    elif not backend_credential_reports:
        # No backends were checked (e.g., file not found)
        console.print(f"  [red]✗[/red] {escape(backends_message)}")
    else:
        console.print(f"  [yellow]⚠[/yellow]  {escape(backends_message)}")
        console.print()

        # Show details for each backend
        bad_backend_credential_reports: dict[str, BackendCredentialsReport] = {}
        for backend_name, backend_credential_report in backend_credential_reports.items():
            if backend_credential_report.all_credentials_valid:
                console.print(f"  [dim]{escape(backend_name)}[/dim]")
                console.print("    [green]✓[/green] All credentials set")
            else:
                bad_backend_credential_reports[backend_name] = backend_credential_report
                console.print(f"  [bold]{escape(backend_name)}[/bold]")
                if backend_credential_report.missing_vars:
                    console.print(f"    [red]✗[/red] Missing: {escape(', '.join(backend_credential_report.missing_vars))}")
                if backend_credential_report.placeholder_vars:
                    console.print(f"    [yellow]⚠[/yellow] Placeholders: {escape(', '.join(backend_credential_report.placeholder_vars))}")

        error_msg = BackendCredentialsErrorMsgFactory.make_comprehensive_error_msg(
            backend_credential_reports=bad_backend_credential_reports,
            suggest_hosted_runs=True,
        )
        # Plain text naming each backend's table as `[openai]`, which Rich would read as a style tag and drop
        console.print(escape(error_msg))
    console.print()

    # Models section
    console.print("[bold]Models[/bold]")
    if models_healthy:
        console.print(f"  [green]✓[/green] {escape(models_message)}")
    elif models_skipped:
        # Skipped reads as advisory, not failure — the Config Files row is the real issue.
        console.print(f"  [yellow]⚠[/yellow]  {escape(models_message)}")
        console.print("    [dim]Models check deferred until config errors are fixed.[/dim]")
    elif not local_inference_counts:
        # The models row loads this machine's backends, which a hosted run never boots.
        console.print(f"  [dim]ℹ {escape(models_message.splitlines()[0] if models_message else models_message)}[/dim]")
        console.print(f"  [dim]{LOCAL_RUNS_ONLY_NOTE}.[/dim]")
    else:
        console.print(f"  [red]✗[/red] {escape(models_message)}")

        # Show details for backend file issues if any
        if backend_file_reports:
            invalid_backends = {name: report for name, report in backend_file_reports.items() if not report.is_valid}
            if invalid_backends:
                console.print()
                for backend_name, backend_file_report in invalid_backends.items():
                    console.print(f"  [bold]{escape(backend_name)}[/bold]")
                    if backend_file_report.has_kit_template:
                        console.print("    [yellow]⚠[/yellow] Backend configuration format may be outdated")
                        console.print("    [dim]Template available for replacement[/dim]")
                    else:
                        console.print("    [yellow]⚠[/yellow] Backend configuration has errors")
                        console.print("    [dim]This appears to be a custom backend - manual fix required[/dim]")
                    if backend_file_report.error_message:
                        # Show first line of error
                        error_lines = backend_file_report.error_message.split("\n")
                        console.print(f"    [dim]{escape(error_lines[0][:100])}[/dim]")
    console.print()

    # Model Deck section: the files `pipelex update` manages, the deck and backends/internal.toml
    console.print("[bold]Model Deck[/bold]")
    _print_kit_sync_row(healthy=deck_healthy, message=deck_message, report=deck_report)
    _print_kit_sync_row(healthy=internal_backend_healthy, message=internal_backend_message, report=internal_backend_report)
    console.print()

    # Recommended actions
    if not all_healthy:
        # Check what can be auto-fixed
        can_auto_fix_config = not config_healthy and config_missing_count > 0
        can_auto_fix_telemetry = telemetry_check.finding.is_repaired_by_initializing
        can_migrate = bool(pending_migrations_check.migratable_files)
        can_clean_up_former_release = bool(pending_migrations_check.former_release_files)
        telemetry_is_out_of_date = telemetry_check.finding.is_out_of_date
        # The migration row names the same command and covers every surface, so the telemetry-only
        # bullet under it would be the same advice twice. It still appears on its own — a telemetry
        # file whose only pending work is blocked leaves that row out of date and this one silent.
        show_telemetry_migrate_bullet = telemetry_is_out_of_date and not can_migrate
        # Read off the list rather than off the finding: a run can both migrate some files and
        # leave others for a person, and that combination is the ordinary one on a stale machine.
        migrations_need_a_look = bool(pending_migrations_check.attention_files)
        # Its own bullet, since it can be the row's only one: with nothing left to clean the row lists no file.
        boot_stays_stopped = pending_migrations_check.boot_still_blocked
        has_telemetry_validation_error = not telemetry_check.is_healthy and not can_auto_fix_telemetry and not telemetry_is_out_of_date

        # Check for backend file issues, which only runs on this machine meet
        has_backend_file_issues = False
        can_auto_fix_backends = False
        has_custom_backend_issues = False
        has_backend_credential_issues = local_inference_counts and not backends_healthy and bool(backend_credential_reports)
        if backend_file_reports and local_inference_counts:
            invalid_backends = {name: report for name, report in backend_file_reports.items() if not report.is_valid}
            if invalid_backends:
                has_backend_file_issues = True
                # Check if any have kit templates (auto-fixable)
                can_auto_fix_backends = any(report.has_kit_template for report in invalid_backends.values())
                # Check if any are custom backends (manual fix)
                has_custom_backend_issues = any(not report.has_kit_template for report in invalid_backends.values())

        # Determine if we have any recommendations to show
        has_deck_drift = not deck_healthy or not internal_backend_healthy
        has_recommendations = (
            can_auto_fix_config
            or not log_sink_healthy
            or not plugins_healthy
            or not secrets_provider_healthy
            or can_auto_fix_telemetry
            or can_migrate
            or can_clean_up_former_release
            or migrations_need_a_look
            or boot_stays_stopped
            or pending_migrations_check.finding.is_uncheckable
            or telemetry_is_out_of_date
            or has_telemetry_validation_error
            or has_backend_credential_issues
            or has_backend_file_issues
            or has_deck_drift
            or not pipelex_api_key_healthy
        )

        if has_recommendations:
            console.print("[bold]Possible Solutions[/bold]")

            if can_auto_fix_config:
                console.print("  • Run [cyan]pipelex init config[/cyan] to install missing configuration files")

            if can_auto_fix_telemetry:
                console.print("  • Run [cyan]pipelex init telemetry[/cyan] to configure telemetry preferences")

            if not pipelex_api_key_healthy:
                console.print(
                    f"  • Run [cyan]{PIPELEX_LOGIN_COMMAND}[/cyan] to get a Pipelex API key for hosted runs "
                    f"([cyan]{LOGIN_PASTE_COMMAND}[/cyan] on a machine without a browser)"
                )

            if can_clean_up_former_release:
                console.print(
                    f"  • Run [cyan]{MIGRATE_COMMAND}[/cyan] to clean up "
                    f"{len(pending_migrations_check.former_release_files)} file(s) a former release left"
                )

            if can_migrate:
                console.print(
                    f"  • Run [cyan]{MIGRATE_COMMAND}[/cyan] to bring "
                    f"{len(pending_migrations_check.migratable_files)} configuration file(s) up to date"
                )

            if migrations_need_a_look:
                console.print(
                    f"  • Run [cyan]{MIGRATE_COMMAND} --dry-run[/cyan] to see what "
                    f"{len(pending_migrations_check.attention_files)} configuration file(s) carry that the migration will not do on its own"
                )

            if boot_stays_stopped:
                console.print(
                    f"  • Run [cyan]{MIGRATE_COMMAND} --dry-run[/cyan] to see what still stops Pipelex from starting, "
                    "which the command leaves for you to fix"
                )

            if pending_migrations_check.finding.is_uncheckable:
                console.print(f"  • Run [cyan]{MIGRATE_COMMAND} --dry-run[/cyan] to check for pending migrations — this report could not")

            if show_telemetry_migrate_bullet:
                # Never `init telemetry` here: this file is not broken, it is old, and the
                # migration carries every setting in it forward where a reset would drop them.
                console.print(f"  • Run [cyan]{MIGRATE_COMMAND}[/cyan] to bring telemetry.toml up to date")

            if has_telemetry_validation_error:
                console.print(f"  • Fix validation errors in [cyan]{escape(config_location.config_dir)}/telemetry.toml[/cyan]")

            if has_deck_drift:
                console.print("  • Run [cyan]pipelex update[/cyan] to refresh the model deck and backends/internal.toml from the current kit")

            if not plugins_healthy:
                console.print(
                    "  • Fix, upgrade or uninstall the plugin named in the Plugins row, or take a core plugin out of runtime.plugins.disabled"
                )

            if not secrets_provider_healthy:
                console.print(
                    f"  • Set [cyan]method[/cyan] in {escape('[runtime.secrets]')} to a registered secrets provider, "
                    "or fix what the Secrets Provider row says stopped it"
                )

            if not log_sink_healthy:
                console.print(
                    f"  • Set [cyan]sink[/cyan] in {escape('[runtime.log]')} to a registered log sink, or fix what the Log Sink row says stopped it"
                )

            # Backend file issues
            if can_auto_fix_backends:
                if fix_mode:
                    # We're in fix mode, show what's happening next and the alternative
                    console.print("  • Interactive fixes for outdated backend configurations will be offered below")
                    console.print("  • Alternatively, run [cyan]pipelex init config[/cyan] to reset all configuration files")
                else:
                    # Not in fix mode, suggest running --fix
                    console.print("  • Run [cyan]pipelex doctor --fix[/cyan] to replace outdated backend configurations")
                    console.print("    [dim]or run[/dim] [cyan]pipelex init config[/cyan] [dim]to reset all configuration files[/dim]")

            if has_custom_backend_issues:
                invalid_custom = [name for name, report in backend_file_reports.items() if not report.is_valid and not report.has_kit_template]
                for backend_name in invalid_custom:
                    backend_file = f"{escape(config_location.config_dir)}/inference/backends/{escape(backend_name)}.toml"
                    console.print(f"  • Manually fix backend configuration in [cyan]{backend_file}[/cyan]")

            if has_backend_credential_issues:
                # Collect all missing and placeholder vars
                all_missing_vars: set[str] = set()
                all_placeholder_vars: set[str] = set()

                for backend_credential_report in backend_credential_reports.values():
                    if not backend_credential_report.all_credentials_valid:
                        all_missing_vars.update(backend_credential_report.missing_vars)
                        all_placeholder_vars.update(backend_credential_report.placeholder_vars)

                if all_missing_vars:
                    console.print("  • Set the following environment variables:")
                    for var_name in sorted(all_missing_vars):
                        console.print(f"    - {escape(var_name)}")

                if all_placeholder_vars:
                    console.print("  • Replace placeholder values for:")
                    for var_name in sorted(all_placeholder_vars):
                        console.print(f"    - {escape(var_name)}")

            console.print()

            # Only suggest --fix if there are auto-fixable issues AND we're not already in fix mode
            if not fix_mode and (can_auto_fix_config or can_auto_fix_telemetry or can_migrate or can_auto_fix_backends):
                console.print("[dim]Run[/dim] [cyan]pipelex doctor --fix[/cyan] [dim]to interactively fix auto-fixable issues.[/dim]")
                console.print()

        # Show Discord support for manual-fix issues (regardless of --fix flag)
        has_config_validation_error = not config_healthy and config_missing_count == 0
        if has_config_validation_error or has_backend_credential_issues or has_telemetry_validation_error:
            console.print("[dim]If you need help with manual fixes:[/dim]")
            console.print("  [cyan]https://docs.pipelex.com[/cyan] - Documentation")
            console.print("  [cyan]https://go.pipelex.com/discord[/cyan] - Discord Community")
            console.print()


def _print_kit_sync_row(*, healthy: bool, message: str, report: DeckSyncReport) -> None:
    """Render one kit-managed area's sync row, with the per-file detail when files need action."""
    console = get_console()
    if healthy:
        console.print(f"  [green]✓[/green] {escape(message)}")
        return
    console.print(f"  [yellow]⚠[/yellow]  {escape(message)}")
    actionable_statuses = {name: status for name, status in report.files.items() if status != DeckFileStatus.UP_TO_DATE}
    for filename in sorted(actionable_statuses):
        console.print(f"    [dim]{escape(filename)}[/dim] — {status_rich_label(actionable_statuses[filename])}")


def _print_pending_migrations(*, check: PendingMigrationsCheck) -> None:
    """Render the configuration-migration row: the verdict, then the files it is about.

    Every file is named with its full path — this row is the one place a reader learns that
    `pipelex migrate` would touch a file in a directory they were not asking about. Nothing read
    *inside* a file is rendered, here or anywhere else that reports a migration.
    """
    console = get_console()
    match check.finding:
        case PendingMigrationsFinding.UP_TO_DATE:
            console.print(f"  [green]✓[/green] {escape(check.message)}")
        case PendingMigrationsFinding.PENDING | PendingMigrationsFinding.NEEDS_ATTENTION:
            console.print(f"  [yellow]⚠[/yellow]  {escape(check.message)}")
            for file_path in check.former_release_files:
                console.print(f"    [dim]{escape(file_path)}[/dim] — left by a former release")
            for file_path in check.migratable_files:
                console.print(f"    [dim]{escape(file_path)}[/dim] — out of date")
            for file_path in check.attention_files:
                console.print(f"    [dim]{escape(file_path)}[/dim] — needs a look")
        case PendingMigrationsFinding.UNAVAILABLE:
            console.print(f"  [red]✗[/red] {escape(check.message)}")


def check_deck_sync(*, config_dir: Path | None = None) -> tuple[bool, DeckSyncReport, str]:
    """Check whether the installed model deck is in sync with the kit shipped by this pipelex version.

    Args:
        config_dir: Explicit config directory override. If None, uses layered resolution.

    Returns:
        Tuple of (is_healthy, sync_report, summary_message)
    """
    # When no explicit config_dir is given, mirror runtime layered resolution so we report
    # against the deck that's actually in use (project .pipelex/ wins when it ships a deck,
    # otherwise we fall through to the global deck).
    deck_dir = Path(config_dir) / "inference" / "deck" if config_dir is not None else config_manager.model_decks_dir_path

    if not deck_dir.exists():
        # Match the existing doctor pattern: surface as healthy when the area isn't initialized,
        # since the missing-init advisory is handled by the config_files / backends checks above.
        return True, DeckSyncReport(kit_version="", installed_kit_version=None, manifest_present=False, files={}), "Deck directory not present"

    report = compute_sync_report(deck_dir, area=KitManagedArea.DECK)
    healthy, message = _summarize_kit_sync(report=report, subject="Deck", file_noun="deck file(s)")
    return healthy, report, message


def check_internal_backend_sync(*, config_dir: Path | None = None) -> tuple[bool, DeckSyncReport, str]:
    """Check whether the installed ``backends/internal.toml`` is in sync with the kit shipped by this pipelex version.

    The one backend file ``pipelex update`` manages, reported the way the deck is: it declares the software-only
    models open Pipelex ships, so an installation that has not refreshed it lacks the ones a release added.

    Args:
        config_dir: Explicit config directory override. If None, uses layered resolution.

    Returns:
        Tuple of (is_healthy, sync_report, summary_message)
    """
    # The backends directory boot actually reads, resolved on its own as it is at boot.
    backends_dir = Path(config_dir) / "inference" / "backends" if config_dir is not None else config_manager.backends_dir_path

    if not backends_dir.exists():
        # As for the deck: an uninitialized area is the config checks' to report.
        return True, DeckSyncReport(kit_version="", installed_kit_version=None, manifest_present=False, files={}), "Backends directory not present"

    report = compute_sync_report(backends_dir, area=KitManagedArea.BACKENDS)
    healthy, message = _summarize_kit_sync(report=report, subject=f"backends/{MANAGED_BACKEND_FILENAME}", file_noun="internal backend file(s)")
    return healthy, report, message


def _summarize_kit_sync(*, report: DeckSyncReport, subject: str, file_noun: str) -> tuple[bool, str]:
    """Whether one kit-managed area is in sync, and the sentence the report says about it."""
    if report.is_clean():
        return True, f"{subject} is up to date with pipelex {report.kit_version}"

    actionable = [name for name, status in report.files.items() if status.needs_action]
    if not report.manifest_present:
        return False, f"{subject} manifest missing — run `pipelex update` to materialize a baseline"
    if report.installed_kit_version != report.kit_version:
        versions = f"installed for pipelex {report.installed_kit_version}, current is {report.kit_version}"
        return False, f"{subject} {versions} ({len(actionable)} file(s) need action)"
    return False, f"{len(actionable)} {file_noun} need action"


class LogSinkCheck(BaseModel):
    """What the doctor found about ``[runtime.log] sink``: the configured sink installed, or the fallback and why."""

    model_config = ConfigDict(frozen=True)

    is_healthy: bool
    message: str


class PluginsCheck(BaseModel):
    """What the doctor found when it discovered the plugins the way boot does: the registry built, or what stopped it."""

    model_config = ConfigDict(frozen=True)

    is_healthy: bool
    message: str


class SecretsProviderCheck(BaseModel):
    """What the doctor found about ``[runtime.secrets] method``: the configured provider built, or what stopped it."""

    model_config = ConfigDict(frozen=True)

    is_healthy: bool
    message: str


class DoctorRuntimeSetup(NamedTuple):
    """What ``setup_doctor_runtime`` found on its way to a configured logger, one row each, and the secrets provider it built.

    ``built_secrets_provider`` is the provider the configuration selects, the one boot would build: the
    log sink, the backend-file probe and the models check resolve credentials through it. It is ``None``
    when it did not build, and the ``secrets_provider`` row says why. A provider is no pydantic type,
    which is why this holder is a ``NamedTuple``: it never travels, so it needs no schema.
    """

    plugins: PluginsCheck
    secrets_provider: SecretsProviderCheck
    log_sink: LogSinkCheck
    built_secrets_provider: SecretsProviderAbstract | None


FALLBACK_LOG_SINK_NOTE = f"this report goes through the '{LogSinkMethod.CONSOLE}' sink on stderr instead"
FALLBACK_LOG_SINK_REFUSED_NOTE = (
    "a log sink is already recorded, so the console fallback could not stand in and this report's own lines go wherever that one sends them"
)


def _install_fallback_log_sink(*, log_config: LogConfig) -> str:
    """Install the sink the doctor's own lines fall back to, the console sink pinned to stderr, and say what happened.

    Pinned rather than built from the configuration, because the configuration may be exactly what
    made the configured sink fail: a console target no sink can write to fails the console sink too
    when it reads the same field.

    Refused when a sink is already recorded, because ``log.install_sink`` refuses a second one and the
    doctor would then raise in place of the failure it was called to report. That is reachable rather
    than theoretical: ``install_sink`` records the sink *before* replaying what the holding handler
    held, deliberately, so that a replay which raises still leaves the sink findable by ``reset`` — so
    a failed installation does not always leave nothing behind. The returned note is what the caller
    interpolates, so a row never promises a fallback that did not stand in.
    """
    if log.sink is not None:
        return FALLBACK_LOG_SINK_REFUSED_NOTE
    log.install_sink(ConsoleLogSink(rich_log_config=log_config.rich_log, target=ConsoleTarget.STDERR))
    return FALLBACK_LOG_SINK_NOTE


def redacted_failure(*, exc: Exception, log_config: LogConfig) -> str:
    """An exception's text as a report row may print it, scrubbed with the patterns the log sink's redaction uses.

    A row reaches the console and the agent's JSON and Markdown without passing through any sink, so the
    redaction a log line gets has to be applied here. The failures the rows quote are the ones most likely
    to carry a credential: a vault's connection error quoting its token, a sink factory's error quoting a
    setting resolved from a secret.
    """
    return scrub_secrets(text=str(exc), patterns=redaction_patterns(config=log_config.redaction))


def install_doctor_log_sink(
    *, registry: LogSinkRegistry | None, log_config: LogConfig, secrets_provider: SecretsProviderAbstract | None
) -> LogSinkCheck:
    """Install the configured sink, or the console sink on stderr with a finding when it cannot be.

    Boot stops on an unregistered token, on a factory that raises, a ``${…}`` placeholder in the sink's
    settings that does not resolve among them, on a registry that did not build and on a secrets
    provider that did not build. The doctor must not, since where its own lines go is one of the things it diagnoses: it
    installs the console sink on stderr instead and reports why in a row of its own, so the rest of
    the report is still produced. The retry is usually safe because ``log.install_sink`` builds the
    handler before it touches the root logger, so a sink that failed to build left nothing installed —
    but not always, which is why the fallback is the one that decides whether it can stand in and
    hands back the note the row carries.

    Which failure it was is read off ``log.sink`` rather than assumed from the exception. The sink is
    recorded before the held records are replayed through it, so a failure out of that replay — a
    handler that cannot render a record and whose ``handleError`` cannot say so either, which is what a
    closed stderr produces — leaves the sink installed. There is nothing for a fallback to stand in for
    there, so that row names the replay as what failed and the installed sink is kept.
    """
    if registry is None:
        note = _install_fallback_log_sink(log_config=log_config)
        return LogSinkCheck(
            is_healthy=False,
            message=f"The log sink '{log_config.sink}' could not be resolved because the plugin registry did not build; {note}",
        )
    if secrets_provider is None:
        # Boot hands the sink the provider it built, so trying the sink against a stand-in would answer a
        # question about a configuration nobody wrote.
        note = _install_fallback_log_sink(log_config=log_config)
        return LogSinkCheck(
            is_healthy=False,
            message=f"The log sink '{log_config.sink}' was not checked because the secrets provider did not build; {note}",
        )
    if not registry.has(method=log_config.sink):
        note = _install_fallback_log_sink(log_config=log_config)
        return LogSinkCheck(
            is_healthy=False,
            message=(f"No log sink is registered for '{log_config.sink}' in [runtime.log]; {note}. Registered sinks: {', '.join(registry.methods)}"),
        )
    try:
        log.install_sink(registry.get_required(method=log_config.sink)(log_config, secrets_provider=secrets_provider))
    except Exception as exc:  # ruff: ignore[blind-except]
        # A factory or a handler that raises on this configuration, a console target no sink writes
        # to or a dependency the sink needs: the row says so, and the report goes on.
        if log.sink is not None:
            replay_failure = redacted_failure(exc=exc, log_config=log_config)
            failure = f"was installed but then failed while the records held since logging was configured were replayed through it: {replay_failure}"
            return LogSinkCheck(is_healthy=False, message=f"The log sink '{log_config.sink}' {failure}")
        note = _install_fallback_log_sink(log_config=log_config)
        install_failure = redacted_failure(exc=exc, log_config=log_config)
        return LogSinkCheck(is_healthy=False, message=f"The log sink '{log_config.sink}' could not be installed: {install_failure}; {note}")
    return LogSinkCheck(is_healthy=True, message=f"Log sink '{log_config.sink}' installed")


def build_doctor_registrar() -> PluginRegistrar:
    """Discover the plugins the way a full boot does, with no boot orchestrator.

    Pure and safe to run more than once, like ``build_registrar`` itself: the doctor runs it for the secrets provider and
    log sink rows and again for the models row, which needs the internal models and deck defaults the plugins declare.

    Raises:
        PluginError: a plugin could not be discovered or registered.
    """
    return build_registrar(
        config=get_config(),
        boot_orchestrator=None,
        builtin_plugins=BUILTIN_PLUGINS,
        core_unconditional_plugin_names=CORE_UNCONDITIONAL_PLUGIN_NAMES,
        entry_point_groups=ENTRY_POINT_GROUPS,
    )


def build_doctor_secrets_provider(
    *, registrar: PluginRegistrar | None, log_config: LogConfig
) -> tuple[SecretsProviderCheck, SecretsProviderAbstract | None]:
    """Build the secrets provider ``[runtime.secrets] method`` selects, the way boot does, or say in a row what stopped it.

    Boot stops on a registry that did not build, on an unregistered method and on a factory that raises,
    which only an external secrets plugin can do. The doctor reports each instead, and hands back
    ``None`` so that the rows needing the provider say they could not run rather than run against
    secrets the configuration does not use. A factory's failure is quoted redacted, with the patterns
    ``log_config`` carries.
    """
    method = get_config().runtime.secrets.method
    if registrar is None:
        return (
            SecretsProviderCheck(
                is_healthy=False, message=f"The secrets provider '{method}' could not be resolved because the plugin registry did not build"
            ),
            None,
        )
    registry = SecretsProviderRegistry(registrar.secrets_providers)
    if not registry.has(method=method):
        message = f"No secrets provider is registered for '{method}' in [runtime.secrets]. Registered methods: {', '.join(registry.methods)}"
        return SecretsProviderCheck(is_healthy=False, message=message), None
    try:
        secrets_provider = registry.get_required(method=method)(get_config().runtime.secrets)
    except Exception as exc:  # ruff: ignore[blind-except]
        # A third-party factory can fail in any way it likes, a vault that cannot be reached for one: the
        # row says so, and the report goes on.
        failure = redacted_failure(exc=exc, log_config=log_config)
        return SecretsProviderCheck(is_healthy=False, message=f"The secrets provider '{method}' could not be built: {failure}"), None
    return SecretsProviderCheck(is_healthy=True, message=f"Secrets provider '{method}' built"), secrets_provider


def discover_doctor_runtime(*, log_config: LogConfig, installs_log_sink: bool) -> DoctorRuntimeSetup:
    """Discover the plugins, build the secrets provider and install the sink, in boot's order, each a row rather than the end of the report.

    ``build_registrar`` is fail-loud: a plugin built against another plugin API, a broken third-party
    module or a core plugin named in ``runtime.plugins.disabled`` raises a ``PluginError``, which is not
    a configuration error and which the doctor exists to diagnose rather than die on.

    The secrets provider comes before the sink, as at boot, because the sink's settings may name
    secrets. It is built even when ``installs_log_sink`` is false, logging having been configured before
    the doctor ran, since the models row resolves the backends' credentials through it.
    """
    registrar: PluginRegistrar | None
    try:
        registrar = build_doctor_registrar()
    except PluginError as exc:
        registrar = None
        plugins_check = PluginsCheck(is_healthy=False, message=f"The plugin registry did not build: {exc.message}")
    else:
        plugins_check = PluginsCheck(is_healthy=True, message="Plugins discovered and registered")
    secrets_provider_check, secrets_provider = build_doctor_secrets_provider(registrar=registrar, log_config=log_config)
    if installs_log_sink:
        log_sink_check = install_doctor_log_sink(
            registry=LogSinkRegistry(registrar.log_sinks) if registrar is not None else None,
            log_config=log_config,
            secrets_provider=secrets_provider,
        )
    else:
        log_sink_check = LogSinkCheck(is_healthy=True, message="Logging was already configured in this process, and its sink stays")
    return DoctorRuntimeSetup(
        plugins=plugins_check,
        secrets_provider=secrets_provider_check,
        log_sink=log_sink_check,
        built_secrets_provider=secrets_provider,
    )


def setup_doctor_runtime(*, log_config_overrides: Mapping[str, Any] | None = None, config_dir: Path | None = None) -> DoctorRuntimeSetup:
    """Spin up a fresh RuntimeHub and configure logging for doctor checks.

    Doctor intentionally bypasses ``Pipelex.make`` so it can diagnose a broken config
    without crashing during full init. This helper performs the minimum runtime setup
    that ``check_models`` requires — a hub with a loaded config, a hub-level console
    print target, and a configured logger — mirroring ``Pipelex.__init__`` step for
    step on that subset.

    The agent doctor passes ``AGENT_CLI_STDERR_LOG_FIELDS`` so the JSON envelope on
    stdout stays clean for downstream consumers. The human doctor passes nothing and
    inherits the user's configured log targets.

    Overrides are merged via ``deep_update`` so nested dicts (notably
    ``package_log_levels``) merge into the loaded config instead of replacing it
    wholesale, then passed through ``LogConfig.model_validate`` (full re-validation) so
    that a wrong-typed override surfaces loudly instead of silently breaking downstream
    match/case dispatch on ``ConsoleTarget`` etc.

    ``log.configure`` is invoked through ``configure_if_unset`` so that if a library
    embedding or interleaved test has already configured logging, this call no-ops
    instead of raising the once-per-process ``RuntimeError``. Either way the plugins are
    discovered with the pure ``build_registrar`` and the secrets provider is built from
    ``runtime.secrets.method``, since the models row needs it. When the configure does
    apply, the sink is then selected the way boot selects it, from ``runtime.log.sink``
    and handed that provider — the doctor bypasses ``Pipelex.make`` but not the
    configuration's choice of where its own lines go. Where boot would stop, on a
    registry that does not build, a secrets provider that does not build, a token nobody
    registered or a sink that fails to install, the doctor installs the console sink on
    stderr and says so in the rows it returns.

    Args:
        log_config_overrides: Optional mapping of ``LogConfig`` field names → values to
            merge into the loaded log_config before ``log.configure`` is called.
        config_dir: Optional explicit config dir (e.g. for ``--global``). When provided,
            project/global layering is bypassed and only this directory is read.

    Returns:
        The plugins, secrets provider and log sink rows, and the secrets provider built. The
        log sink row is healthy when the configured sink was installed, or when logging was
        already configured and its sink stays; not healthy when the console sink on stderr
        stands in, and the message says why.

    Raises:
        PipelexConfigError: If config validation fails. Translation of
            ``pydantic.ValidationError`` to keep doctor's error surface stable.
    """
    runtime_hub = RuntimeHub()
    set_runtime_hub(runtime_hub)
    try:
        runtime_hub.setup_config(config_cls=PipelexConfig, config_dir=config_dir)
    except CONFIG_REFUSED as config_error:
        raise_config_setup_error(
            config_error=config_error,
            surface_id=PIPELEX_CONFIG_SURFACE_ID,
            config_dirs=[config_dir] if config_dir is not None else None,
        )

    log_config = get_config().runtime.log
    if log_config_overrides is not None:
        merged = log_config.model_dump()
        deep_update(merged, updates=log_config_overrides)
        log_config = LogConfig.model_validate(merged)
    runtime_hub.set_console_print_target(target=log_config.console_print_target)
    # Configured before the discovery, so that what discovery and the secrets provider log is held for the sink, as at boot.
    installs_log_sink = log.configure_if_unset(log_config=log_config)
    runtime_setup = discover_doctor_runtime(log_config=log_config, installs_log_sink=installs_log_sink)
    runtime_hub.set_pretty_print_mode(mode=log_config.pretty_print_mode)
    if (stale_warning := config_manager.take_stale_configuration_warning()) is not None:
        stale_warning.emit()
    return runtime_setup


FORMER_RELEASE_STOPS_THE_MODELS_CHECK = (
    f"Not checked: what a former release left for the Pipelex Gateway stops the boot — run '{MIGRATE_COMMAND}' to clean it up"
)


def _migration_fix_question(*, former_release_count: int, migratable_count: int) -> str:
    """The `--fix` question for `pipelex migrate`'s write pass, counting the files of each of its steps: the cleanup, then the migration."""
    migration = f"{migratable_count} configuration file(s) to the current schema"
    if not former_release_count:
        return f"Migrate {migration}?"
    cleanup = f"Clean up {former_release_count} file(s) a former release left"
    if not migratable_count:
        return f"{cleanup}?"
    return f"{cleanup} and migrate {migration}?"


def check_models(
    *, secrets_provider: SecretsProviderAbstract | None, config_dir: Path | None = None
) -> tuple[bool, str, dict[str, BackendFileReport]]:
    """Check if models are valid, including backend file validation.

    Assumes ``setup_doctor_runtime`` has already run — the function reads from the
    active hub and relies on ``log`` being configured.

    Args:
        secrets_provider: The provider ``setup_doctor_runtime`` built from the configuration, which the
            backends' credentials resolve through as they do at boot; ``None`` when it did not build, and
            then nothing here can be checked.
        config_dir: Explicit config directory override (e.g. for --global).
            If None, uses layered resolution (project .pipelex/ → global ~/.pipelex/).

    Returns:
        Tuple of (is_healthy, message, backend_file_reports)
    """
    # What a former release left stops the boot before any backend loads, so it is named here rather than whichever
    # refusal about one backend or one profile the setup below would meet first. The migrations row lists the files.
    if former_release_boot_blockers(
        backends_library_paths=config_manager.backends_file_paths(config_dir=config_dir),
        routing_profile_library_paths=config_manager.routing_profiles_file_paths(config_dir=config_dir),
    ):
        return False, FORMER_RELEASE_STOPS_THE_MODELS_CHECK, {}

    # The backends resolve their credentials through the configured provider, so without it no backend
    # loads the way boot would load it; the secrets provider row already says why it did not build.
    if secrets_provider is None:
        return False, "Error checking models: the secrets provider did not build, so the backends and the model deck cannot be checked", {}

    # First check backend files individually
    backend_files_healthy, backend_file_reports, _ = check_backend_files(secrets_provider=secrets_provider, config_dir=config_dir)

    # If backend files have issues, report that immediately
    if not backend_files_healthy:
        invalid_backends = [name for name, report in backend_file_reports.items() if not report.is_valid]
        if invalid_backends:
            # Get the first error message for summary
            first_error = next((report.error_message for report in backend_file_reports.values() if report.error_message), "Unknown error")
            msg = f"Backend configuration error: {first_error}"
            return False, msg, backend_file_reports

    # When --global (config_dir set), pin every path so layered config_manager.X
    # resolution doesn't silently fall back to the project-local files. The two documents
    # are pinned as sequences: that directory's base file and its own override.
    backends_library_override = config_manager.backends_file_paths(config_dir=config_dir) if config_dir is not None else None
    backends_dir_override = str(config_dir / "inference" / "backends") if config_dir is not None else None
    routing_profile_override = config_manager.routing_profiles_file_paths(config_dir=config_dir) if config_dir is not None else None
    deck_dir_override = str(config_dir / "inference" / "deck") if config_dir is not None else None

    # The plugins' internal models and deck defaults are part of the deck boot builds, so the check builds it with them.
    # A registry that does not build is the Plugins row's to report; here it only means the deck cannot be checked.
    try:
        plugin_registrar = build_doctor_registrar()
        plugin_model_declarations = plugin_registrar.make_model_declarations()
    except PluginError as exc:
        return (
            False,
            f"Error checking models: the plugin registry did not build, so the model deck cannot be checked: {exc.message}",
            backend_file_reports,
        )

    # The setup reaches the backends' credentials through the configured provider, so a failure it quotes may
    # carry that provider's own text; the row quotes it scrubbed, like the secrets provider row.
    log_config = get_config().runtime.log
    models_manager = ModelManager()
    try:
        models_manager.setup(
            secrets_provider=secrets_provider,
            plugin_model_declarations=plugin_model_declarations,
            backends_library_paths=backends_library_override,
            backends_dir_path=backends_dir_override,
            routing_profile_library_paths=routing_profile_override,
            deck_dir_path=deck_dir_override,
        )
        models_manager.validate_model_deck()
        # The boot refuses a `reasoning_levels` declaration its worker would ignore or could not send, so the check does too
        InferenceBackendRegistry(
            plugin_registrar.inference_backends,
            llm_request_checks=plugin_registrar.llm_request_checks,
            llm_reasoning_levels=plugin_registrar.llm_reasoning_levels,
        ).refuse_unread_reasoning_levels(model_specs=models_manager.get_model_deck().inference_models.all_specs())
    except InferenceBackendLibraryError as exc:
        # The setup load resolves credentials, which the file probe does not, so it can still be the
        # first thing to name a broken backend. Attribution is the file probe's: the loader's own
        # advice text names other backends in passing.
        error_str = str(exc)
        for backend_name, backend_file_report in backend_file_reports.items():
            if _is_error_about_backend(exc=exc, backend_name=backend_name, backend_file_path=backend_file_report.file_path):
                backend_file_report.is_valid = False
                backend_file_report.error_message = error_str
        return False, f"Error checking models: {redacted_failure(exc=exc, log_config=log_config)}", backend_file_reports
    except (
        RoutingProfileLibraryNotFoundError,
        InferenceBackendLibraryNotFoundError,
        ModelDeckNotFoundError,
        RoutingProfileDisabledBackendError,
        RoutingProfileLibraryError,  # an invalid document, or an `active` naming no profile: the likeliest override typo
        InferenceBackendLibraryValidationError,
        ModelDeckValidationError,
        InferenceBackendCredentialsError,
        PluginModelDeclarationError,
        FormerReleaseConfigError,
    ) as exc:
        return False, f"Error checking models: {redacted_failure(exc=exc, log_config=log_config)}", backend_file_reports
    except Exception as exc:  # ruff: ignore[blind-except]
        # Doctor probe: an external secrets provider may raise anything on a lookup, an unreachable vault or
        # an SDK it imports at use. Boot stops on it; the doctor reports it in this row and goes on.
        return (
            False,
            f"Error checking models: the setup failed on a {type(exc).__name__}: {redacted_failure(exc=exc, log_config=log_config)}",
            backend_file_reports,
        )

    return True, "Models are valid", backend_file_reports


def doctor_cmd(
    *,
    fix: bool = False,
) -> None:
    """Check Pipelex configuration health and suggest fixes.

    Args:
        fix: If True, offer to fix detected issues interactively
    """
    console = get_console()
    # The doctor configures logging and installs a sink for its own report; once the report is out,
    # it releases them, so an ``otlp`` sink's exporter and the hook it registered at exit go with the
    # command rather than outliving it. Logging an embedder configured before calling in is left alone.
    logging_was_configured = log.is_configured
    try:
        do_doctor_cmd(fix=fix)

    except Exception as exc:  # ruff: ignore[blind-except]
        # Handle unexpected errors gracefully without printing traces
        console.print()
        console.print(f"[red]✗ Unexpected error: {escape(str(exc))}[/red]")
        console.print()
        console.print("[dim]If you need help:[/dim]")
        console.print("  [cyan]https://docs.pipelex.com[/cyan] - Documentation")
        console.print("  [cyan]https://go.pipelex.com/discord[/cyan] - Discord Community")
        console.print()
        sys.exit(1)
    finally:
        if not logging_was_configured:
            log.reset()


def do_doctor_cmd(
    *,
    fix: bool = False,
) -> None:
    """Check Pipelex configuration health and suggest fixes.

    Args:
        fix: If True, offer to fix detected issues interactively
    """
    # Gather config location info
    config_location = gather_config_location()

    # Filesystem-only checks run BEFORE bootstrap: when no --global override is in play,
    # setup_doctor_runtime's load_config materializes ~/.pipelex/ from kit templates as a
    # side effect. Running it first would turn check_config_files into a silent installer
    # on a fresh machine. (The --global path skips materialization — see load_config.)
    config_healthy, config_missing_count, config_message = check_config_files()
    # Runs whether or not the config loads, and that is the point: a configuration that will not
    # load is exactly the machine most likely to be stale, and this row is what names the remedy.
    pending_migrations_check = check_pending_migrations()
    telemetry_check = check_telemetry_config()
    backends_healthy, backend_credential_reports, backends_message = check_backend_credentials()

    # check_models requires the hub + log.configure produced by setup_doctor_runtime.
    # When the config is broken, skipping setup keeps the friendly translation alive
    # (setup_doctor_runtime would raise PipelexConfigError on an invalid config and
    # discard the partial check tuples gathered so far). The PipelexConfigError arm
    # handles the layered-override case: a config that passes check_config_files's
    # shape check on disk can still fail full Pydantic validation inside the bootstrap.
    models_skipped: bool
    models_healthy: bool
    models_message: str
    backend_file_reports: dict[str, BackendFileReport]
    log_sink_check: LogSinkCheck | None = None
    plugins_check: PluginsCheck | None = None
    secrets_provider_check: SecretsProviderCheck | None = None
    if config_healthy:
        try:
            runtime_setup = setup_doctor_runtime()
            log_sink_check = runtime_setup.log_sink
            plugins_check = runtime_setup.plugins
            secrets_provider_check = runtime_setup.secrets_provider
            models_healthy, models_message, backend_file_reports = check_models(secrets_provider=runtime_setup.built_secrets_provider)
            models_skipped = False
        except PipelexConfigError as exc:
            models_healthy = False
            models_message = f"skipped — {exc.message}"
            backend_file_reports = {}
            models_skipped = True
    else:
        models_healthy = False
        models_message = "skipped — fix configuration errors first"
        backend_file_reports = {}
        models_skipped = True

    deck_healthy, deck_report, deck_message = check_deck_sync()
    internal_backend_healthy, internal_backend_report, internal_backend_message = check_internal_backend_sync()

    # Where runs execute decides what the setup needs: a hosted run boots nothing here, so it needs a Pipelex API key
    # and none of the provider keys or local models the rows above check, which then count only for --local runs.
    run_execution = resolve_doctor_run_execution() if config_healthy else RunExecution.LOCAL
    local_inference_counts = not run_execution.is_hosted
    pipelex_api_key_check = None if local_inference_counts else check_pipelex_api_key_set()
    pipelex_api_key_healthy = pipelex_api_key_check is None or pipelex_api_key_check.is_healthy

    # Display report
    display_health_report(
        config_healthy=config_healthy,
        config_message=config_message,
        config_missing_count=config_missing_count,
        pending_migrations_check=pending_migrations_check,
        telemetry_check=telemetry_check,
        backends_healthy=backends_healthy,
        backends_message=backends_message,
        backend_credential_reports=backend_credential_reports,
        models_healthy=models_healthy,
        models_message=models_message,
        models_skipped=models_skipped,
        backend_file_reports=backend_file_reports,
        deck_healthy=deck_healthy,
        deck_message=deck_message,
        deck_report=deck_report,
        internal_backend_healthy=internal_backend_healthy,
        internal_backend_message=internal_backend_message,
        internal_backend_report=internal_backend_report,
        config_location=config_location,
        fix_mode=fix,
        log_sink_check=log_sink_check,
        plugins_check=plugins_check,
        secrets_provider_check=secrets_provider_check,
        run_execution=run_execution,
        pipelex_api_key_check=pipelex_api_key_check,
    )

    all_healthy = (
        config_healthy
        and pending_migrations_check.is_healthy
        and telemetry_check.is_healthy
        and (backends_healthy or not local_inference_counts)
        and (models_healthy or not local_inference_counts)
        and pipelex_api_key_healthy
        and deck_healthy
        and internal_backend_healthy
        and (log_sink_check is None or log_sink_check.is_healthy)
        and (plugins_check is None or plugins_check.is_healthy)
        and (secrets_provider_check is None or secrets_provider_check.is_healthy)
    )

    # Exit code: 0 if healthy, 1 if issues found
    if all_healthy:
        sys.exit(0)

    # Determine what can be auto-fixed
    can_fix_config = not config_healthy and config_missing_count > 0
    # Writing a fresh telemetry.toml repairs exactly one finding — a missing file. An out-of-date
    # one is `pipelex migrate`'s (named in the report above), and a broken one is a person's.
    can_fix_telemetry = telemetry_check.finding.is_repaired_by_initializing
    can_fix_migrations = pending_migrations_check.finding.is_repaired_by_migrating

    # Check for backend file issues that can be auto-fixed
    can_fix_backends = False
    fixable_backends: list[tuple[str, BackendFileReport]] = []
    if backend_file_reports and local_inference_counts:
        invalid_backends = [(name, report) for name, report in backend_file_reports.items() if not report.is_valid]
        fixable_backends = [(name, report) for name, report in invalid_backends if report.has_kit_template]
        can_fix_backends = len(fixable_backends) > 0

    # `pipelex update` refreshes both kit-managed areas, so either one out of sync is the same fix.
    can_fix_deck = (not deck_healthy and deck_report.kit_version != "") or (
        not internal_backend_healthy and internal_backend_report.kit_version != ""
    )

    has_auto_fixable_issues = can_fix_config or can_fix_migrations or can_fix_telemetry or can_fix_backends or can_fix_deck

    # Determine what requires manual fixes (excludes auto-fixable issues)
    has_config_validation_error = not config_healthy and config_missing_count == 0
    # A telemetry finding a person has to resolve: neither a fresh file nor a migration gets there.
    has_telemetry_validation_error = not telemetry_check.is_healthy and not can_fix_telemetry and not telemetry_check.finding.is_out_of_date
    has_backend_credential_issues = local_inference_counts and not backends_healthy and bool(backend_credential_reports)

    # If --fix flag is provided, offer to fix auto-fixable issues
    if fix and has_auto_fixable_issues:
        console = get_console()
        console.print("[bold yellow]Interactive Fix Mode[/bold yellow]")
        console.print()

        # Fix missing config files
        if can_fix_config:
            if Confirm.ask(f"[bold]Install {config_missing_count} missing configuration file(s)?[/bold]", default=True):
                try:
                    console.print()
                    init_cmd(focus=InitFocus.CONFIG, skip_confirmation=True)
                    console.print("[green]✓[/green] Configuration files installed")
                except Exception as exc:  # ruff: ignore[blind-except]
                    # Doctor --fix handler: wraps the whole init_cmd sub-command; a fix failure is reported and the doctor run continues.
                    console.print(f"[red]Failed to install configuration files: {escape(str(exc))}[/red]")
                console.print()

        # Migrate the configuration files the ledger can carry forward. This runs the same write
        # pass `pipelex migrate` runs — the row above was its dry run — rather than a second
        # implementation of it, and it is offered before the rows that report on file *contents*
        # because migrating can be what resolves them.
        if can_fix_migrations:
            former_release_count = len(pending_migrations_check.former_release_files)
            migratable_count = len(pending_migrations_check.migratable_files)
            question = _migration_fix_question(former_release_count=former_release_count, migratable_count=migratable_count)
            if Confirm.ask(f"[bold]{question}[/bold]", default=True):
                try:
                    console.print()
                    config_dirs = config_directories_to_migrate()
                    # The cleanup first, as `pipelex migrate` runs it: the replay leaves the files it removes out of its walk.
                    removed_paths: frozenset[Path] = frozenset()
                    if former_release_count:
                        cleaned = apply_former_release_cleanup(config_dirs=config_dirs)
                        removed_paths = cleaned.removed_paths
                        if cleaned.needs_attention:
                            console.print(
                                f"[yellow]⚠[/yellow] Cleaned up {len(cleaned.applied_files)} file(s) a former release left, "
                                "and something is left for you to look at, as marked above"
                            )
                        else:
                            console.print(f"[green]✓[/green] Cleaned up {len(cleaned.applied_files)} file(s) a former release left")
                    if migratable_count:
                        applied = apply_pending_migrations(config_dirs=config_dirs, skipped_paths=removed_paths)
                        console.print(f"[green]✓[/green] Migrated {len(applied.written_plans)} configuration file(s)")
                    # The rows below were measured before this ran, so a file this just repaired can
                    # still be reported as broken further down.
                    console.print("[dim]Re-run[/dim] [cyan]pipelex doctor[/cyan] [dim]for an updated report.[/dim]")
                except Exception as exc:  # ruff: ignore[blind-except]
                    # Doctor --fix handler: wraps the whole migration pass; a fix failure is reported and the doctor run continues.
                    console.print(f"[red]Failed to migrate configuration files: {escape(str(exc))}[/red]")
                console.print()

        # Fix a missing telemetry config
        if can_fix_telemetry:
            if Confirm.ask("[bold]Configure telemetry preferences?[/bold]", default=True):
                try:
                    console.print()
                    init_cmd(focus=InitFocus.TELEMETRY, skip_confirmation=True)
                    console.print("[green]✓[/green] Telemetry configured")
                except Exception as exc:  # ruff: ignore[blind-except]
                    # Doctor --fix handler: wraps the whole init_cmd sub-command; a fix failure is reported and the doctor run continues.
                    console.print(f"[red]Failed to configure telemetry: {escape(str(exc))}[/red]")
                console.print()

        # Fix outdated model deck
        if can_fix_deck:
            if Confirm.ask("[bold]Update the model deck and backends/internal.toml now?[/bold]", default=True):
                try:
                    console.print()
                    update_cmd(yes=True)
                    console.print("[green]✓[/green] Model deck and backends/internal.toml updated")
                except Exception as exc:  # ruff: ignore[blind-except]
                    # Doctor --fix handler: wraps the whole update_cmd sub-command; a fix failure is reported and the doctor run continues.
                    console.print(f"[red]Failed to update deck: {escape(str(exc))}[/red]")
                console.print()

        # Fix outdated backend files
        if can_fix_backends and fixable_backends:
            console.print("[bold]Outdated Backend Configuration Files[/bold]")
            console.print()

            for backend_name, backend_file_report in fixable_backends:
                console.print(f"  Backend: [cyan]{escape(backend_name)}[/cyan]")
                console.print(f"  File: [dim]{escape(backend_file_report.file_path)}[/dim]")
                console.print("  [yellow]⚠[/yellow] Configuration format may be outdated")
                console.print()

                if Confirm.ask("[bold]Replace with latest template from the Pipelex kit?[/bold]", default=True):
                    try:
                        # Derive config_dir from the resolved file path so the fix targets the
                        # same directory where the broken file was found (file lives at
                        # {config_dir}/inference/backends/{name}.toml).
                        resolved_config_dir = Path(backend_file_report.file_path).parent.parent.parent
                        success = replace_backend_file(backend_name, dry_run=False, config_dir=resolved_config_dir)
                        if success:
                            console.print(f"[green]✓[/green] Replaced {escape(backend_name)} backend configuration")
                        else:
                            console.print(f"[red]Failed to replace {escape(backend_name)}: Template not found or copy failed[/red]")
                    except Exception as exc:  # ruff: ignore[blind-except]
                        # Doctor --fix handler: wraps replace_backend_file; a fix failure is reported and the doctor run continues.
                        console.print(f"[red]Failed to replace {escape(backend_name)}: {escape(str(exc))}[/red]")
                    console.print()
                else:
                    console.print(f"[dim]Skipped {escape(backend_name)}[/dim]")
                    console.print()

    # Handle issues that can't be auto-fixed
    if has_config_validation_error or has_telemetry_validation_error or has_backend_credential_issues or not pipelex_api_key_healthy:
        console = get_console()
        console.print("[bold yellow]Manual Fixes Required[/bold yellow]")
        console.print()

        # The Pipelex API key, the one credential a hosted setup needs
        if pipelex_api_key_check is not None and not pipelex_api_key_check.is_healthy:
            console.print("[bold]Pipelex API key:[/bold]")
            console.print(f"  {escape(pipelex_api_key_check.message)}")
            console.print()
            console.print(
                f"Run [cyan]{PIPELEX_LOGIN_COMMAND}[/cyan] to get one through your browser, "
                f"or [cyan]{LOGIN_PASTE_COMMAND}[/cyan] on a machine without one."
            )
            console.print()

        # Config validation errors
        if has_config_validation_error:
            console.print("[bold]Configuration validation error:[/bold]")
            console.print(f"  {escape(config_message)}")
            console.print()
            console.print(f"You can fix this manually by editing [cyan]{escape(config_location.config_dir)}/pipelex.toml[/cyan]")
            console.print("or run [cyan]pipelex init config[/cyan] to regenerate from template.")
            console.print()

        # Telemetry validation errors. Regeneration is offered as what it is — a way to start
        # over that discards the file — and only here, where nothing else gets there. An
        # out-of-date file never reaches this branch: it has a migration that keeps its settings.
        if has_telemetry_validation_error:
            console.print("[bold]Telemetry validation error:[/bold]")
            console.print(f"  {escape(telemetry_check.message)}")
            console.print()
            console.print(f"You can fix this manually by editing [cyan]{escape(config_location.config_dir)}/telemetry.toml[/cyan]")
            console.print("or run [cyan]pipelex init telemetry[/cyan] to start the file over, discarding what is in it.")
            console.print()

        # Backend credentials
        if has_backend_credential_issues:
            all_missing_vars: set[str] = set()
            for backend_report in backend_credential_reports.values():
                if not backend_report.all_credentials_valid:
                    all_missing_vars.update(backend_report.missing_vars)

            if all_missing_vars:
                console.print("[bold]Backend credentials:[/bold]")
                console.print()
                console.print("Set the following environment variables:")
                console.print()

                # Show .env file syntax first
                console.print("[dim]# In your .env file:[/dim]")
                for var_name in sorted(all_missing_vars):
                    console.print(f"{escape(var_name)}=[yellow]your_value_here[/yellow]")
                console.print()

                # Show shell syntax for different platforms
                console.print("[dim]# Or in your shell:[/dim]")
                console.print()

                # Linux/MacOS
                console.print("[dim]# Linux/MacOS[/dim]")
                for var_name in sorted(all_missing_vars):
                    console.print(f"export {escape(var_name)}=[yellow]your_value_here[/yellow]")
                console.print()

                # Windows PowerShell
                console.print("[dim]# Windows PowerShell[/dim]")
                for var_name in sorted(all_missing_vars):
                    console.print(f'$env:{escape(var_name)}="[yellow]your_value_here[/yellow]"')
                console.print()

                # Windows CMD
                console.print("[dim]# Windows CMD[/dim]")
                for var_name in sorted(all_missing_vars):
                    console.print(f"set {escape(var_name)}=[yellow]your_value_here[/yellow]")
                console.print()

    sys.exit(1)
