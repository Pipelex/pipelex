"""Agent CLI init command -- non-interactive Pipelex initialization."""

import json
import shutil
from pathlib import Path
from typing import Annotated, Any, cast

import typer
from tomlkit import table

from pipelex.cli.agent_cli.commands.agent_output import (
    CliOutputFormat,
    agent_argument_error,
    agent_error,
    agent_file_error,
    agent_success_formatted,
    file_read_failure_reason,
    use_agent_cli_error_format,
)
from pipelex.cli.commands.init.backends import get_selected_backend_keys, update_backends_in_toml
from pipelex.cli.commands.init.config_files import init_config
from pipelex.cli.commands.init.init_usage_stats import note_init_backends, note_init_execution
from pipelex.cli.commands.init.setup_path import describe_project_execution_shadow, find_project_execution_shadow, write_run_execution
from pipelex.cli.commands.init.ui.backends_ui import get_backend_options_from_toml
from pipelex.cli.commands.login.api_key_store import find_pipelex_api_key
from pipelex.cli.project_trust import holds_untrusted_config, trust_command, trust_created_config
from pipelex.cogt.models.deck_manifest import stamp_kit_manifests
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.hosted.client_factory import PIPELEX_API_KEY_ENV_KEY
from pipelex.hosted.run_config import RunExecution
from pipelex.kit.paths import get_kit_configs_dir
from pipelex.system.configuration.config_loader import config_manager
from pipelex.system.telemetry.telemetry_config import TELEMETRY_CONFIG_FILE_NAME, TELEMETRY_PROJECT_TEMPLATE_FILE_NAME
from pipelex.tools.misc.file_utils import path_label
from pipelex.tools.misc.toml_utils import load_toml_with_tomlkit, save_toml_to_path


def _parse_config_arg(config_arg: str | None) -> dict[str, Any]:
    """Parse the --config argument as inline JSON or file path.

    Args:
        config_arg: Inline JSON string or path to a JSON file, or None.

    Returns:
        Parsed config dict. Empty dict if config_arg is None.
    """
    if config_arg is None:
        return {}

    if config_arg.startswith("{"):
        try:
            result: dict[str, Any] = json.loads(config_arg)
            return result
        except json.JSONDecodeError as exc:
            agent_argument_error(f"Failed to parse inline JSON config: {exc}", argument="--config", reason="not valid JSON", cause=exc)
    else:
        try:
            with open(config_arg, encoding="utf-8") as file:
                loaded: Any = json.load(file)
                if not isinstance(loaded, dict):
                    agent_argument_error(
                        f"Config file must contain a JSON object, got {type(loaded).__name__}", argument="--config", reason="not a JSON object"
                    )
                return cast("dict[str, Any]", loaded)
        except FileNotFoundError as exc:
            agent_file_error(f"Config file not found: {config_arg}", path=config_arg, reason="not found", cause=exc)
        except json.JSONDecodeError as exc:
            agent_argument_error(f"Failed to parse config file JSON: {exc}", argument="--config", reason="the file is not valid JSON", cause=exc)
        except (OSError, UnicodeDecodeError) as exc:
            reason = file_read_failure_reason(error=exc)
            agent_file_error(f"Config file cannot be read: {config_arg}: {reason}", path=config_arg, reason=reason, cause=exc)

    return {}


def _format_init_markdown(result: dict[str, Any]) -> str:
    """Render an init result dict as agent-readable markdown."""
    lines: list[str] = [
        "# Pipelex initialized",
        "",
        f"**Target directory:** `{result['target_dir']}`",
        "",
        f"**Execution:** `{result['execution']}`",
    ]
    warning_lines = [f"**Warning:** {warning}" for warning in result.get("warnings", [])]
    if warning_lines:
        lines.extend(["", *warning_lines])
    if RunExecution(result["execution"]).is_hosted:
        key_line = (
            f"set in `{PIPELEX_API_KEY_ENV_KEY}`"
            if result.get("api_key_set")
            else f"not set: set `{PIPELEX_API_KEY_ENV_KEY}` to a Pipelex API key (`plx_sk_…`) before a hosted run, "
            "or have a person run `pipelex login`"
        )
        lines.extend(["", f"**Pipelex API key:** {key_line}"])
        return "\n".join(lines)
    backends_enabled: list[str] = result.get("backends_enabled") or []
    lines.extend(
        [
            "",
            f"**Backends enabled:** {', '.join(backends_enabled) or 'none'}",
            "",
            f"**Routing profile:** `{result['routing_profile']}`",
        ]
    )
    return "\n".join(lines)


#: The `--config` keys that configure this machine's backends, which a hosted setup does not.
_LOCAL_ONLY_CONFIG_KEYS = ("backends", "primary_backend")


def _resolve_execution(*, config: dict[str, Any]) -> RunExecution:
    """Where runs execute, from the config's `execution`: `hosted` or `local`, `local` when absent.

    A hosted setup configures no backend, so it refuses the keys that only configure one.
    """
    requested: Any = config.get("execution")
    if requested is None:
        return RunExecution.LOCAL
    try:
        execution = RunExecution(requested)
    except ValueError:
        agent_argument_error(
            f"Unknown execution: {requested!r}. Available: {', '.join(RunExecution)}",
            argument="execution",
            reason="unknown execution",
        )
    if execution.is_hosted:
        local_only_keys = [key for key in _LOCAL_ONLY_CONFIG_KEYS if key in config]
        if local_only_keys:
            agent_argument_error(
                f"{', '.join(local_only_keys)} configure the backends of runs on this machine, which a hosted setup does not: "
                'drop them, or set "execution": "local"',
                argument=", ".join(local_only_keys),
                reason="configures runs on this machine, which a hosted setup has none of",
            )
    return execution


def _resolve_target_dir(*, global_: bool) -> Path:
    """Resolve the target directory for initialization.

    Args:
        global_: If True, force the home configuration directory (~/.pipelex/, or PIPELEX_HOME).

    Returns:
        Absolute path to the target config directory.
    """
    if global_:
        return config_manager.global_config_dir
    # Default: project-level .pipelex/ at detected project root
    project_root = config_manager.project_root
    if project_root is None:
        agent_argument_error(
            "No project root found (no .git, pyproject.toml, etc. in parent directories). "
            "Use --global/-g to target the home configuration directory (~/.pipelex/, or PIPELEX_HOME).",
            argument="--global",
            reason="omitted outside a project",
        )
    return project_root / ".pipelex"


def _copy_inference_templates(target_dir: Path) -> None:
    """Copy inference template files to the target directory.

    init_config() skips the inference/ directory (handled independently).
    This function copies the inference templates that the agent CLI needs
    for backend and routing configuration.

    Args:
        target_dir: Target config directory (e.g. .pipelex/).
    """
    template_inference_dir = Path(str(get_kit_configs_dir())) / "inference"
    target_inference_dir = target_dir / "inference"

    # Copy backends.toml
    template_backends_path = template_inference_dir / "backends.toml"
    target_backends_path = target_inference_dir / "backends.toml"
    target_backends_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(template_backends_path, target_backends_path)

    # Copy backends/*.toml
    template_backends_dir = template_inference_dir / "backends"
    target_backends_dir = target_inference_dir / "backends"
    target_backends_dir.mkdir(parents=True, exist_ok=True)
    for backend_file in template_backends_dir.iterdir():
        if backend_file.suffix == ".toml":
            shutil.copy2(backend_file, target_backends_dir / backend_file.name)

    # Copy deck/*.toml
    template_deck_dir = template_inference_dir / "deck"
    target_deck_dir = target_inference_dir / "deck"
    target_deck_dir.mkdir(parents=True, exist_ok=True)
    for deck_file in template_deck_dir.iterdir():
        if deck_file.suffix == ".toml":
            shutil.copy2(deck_file, target_deck_dir / deck_file.name)

    stamp_kit_manifests(inference_dir=target_inference_dir)

    # Copy routing_profiles.toml
    template_routing_path = template_inference_dir / "routing_profiles.toml"
    if template_routing_path.exists():
        shutil.copy2(template_routing_path, target_inference_dir / "routing_profiles.toml")


def _copy_telemetry_template(target_dir: Path, *, for_project: bool) -> None:
    """Copy the appropriate telemetry template to the target directory.

    The global template (`telemetry.toml`) carries active defaults. The project
    template (`telemetry.project.toml`) is fully commented out so a project's
    `.pipelex/telemetry.toml` doesn't shadow the user's global telemetry
    settings during layered loading.

    Args:
        target_dir: Target config directory (e.g. .pipelex/).
        for_project: True when targeting a project's `.pipelex/`; False when
            targeting the home configuration directory.
    """
    template_name = TELEMETRY_PROJECT_TEMPLATE_FILE_NAME if for_project else TELEMETRY_CONFIG_FILE_NAME
    template_path = Path(str(get_kit_configs_dir())) / template_name
    target_path = target_dir / TELEMETRY_CONFIG_FILE_NAME
    target_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(template_path, target_path)


def _configure_backends(
    *,
    config: dict[str, Any],
    backends_toml_path: Path,
    template_backends_path: Path,
) -> list[str]:
    """Configure backends in backends.toml based on config input.

    Args:
        config: Parsed config dict with optional 'backends' key.
        backends_toml_path: Path to the user's backends.toml.
        template_backends_path: Path to the template backends.toml.

    Returns:
        List of enabled backend keys.
    """
    if not backends_toml_path.exists():
        agent_error(
            "backends.toml not found after config initialization",
            code=PipelexErrorCode.CONFIG_FILE_MISSING,
            params={"surface": "inference", "file": path_label(path=backends_toml_path)},
        )

    requested_backends: list[str] | None = config.get("backends")

    if requested_backends is None:
        # Keep template defaults — return what's currently enabled
        return get_selected_backend_keys(backends_toml_path)

    # Validate requested backend keys
    backend_options = get_backend_options_from_toml(template_backends_path, existing_path=backends_toml_path)
    available_keys = [key for key, _ in backend_options]

    for backend_key in requested_backends:
        if backend_key not in available_keys:
            agent_argument_error(
                f"Unknown backend: {backend_key}. Available: {', '.join(available_keys)}",
                argument="backends",
                reason="unknown backend",
            )

    # Build selected indices from requested backend keys
    key_to_index = {key: idx for idx, (key, _) in enumerate(backend_options)}
    selected_indices = [key_to_index[key] for key in requested_backends]

    # Update backends.toml
    toml_doc = load_toml_with_tomlkit(backends_toml_path)
    update_backends_in_toml(toml_doc, selected_indices=selected_indices, backend_options=backend_options)
    save_toml_to_path(toml_doc, path=backends_toml_path)

    return requested_backends


def _configure_routing(selected_backend_keys: list[str], *, config: dict[str, Any], target_dir: Path) -> str:
    """Configure routing profile based on selected backends and config.

    Args:
        selected_backend_keys: List of enabled backend keys.
        config: Parsed config dict with optional 'backends' and 'primary_backend' keys.
        target_dir: Target config directory.

    Returns:
        Name of the active routing profile.
    """
    routing_profiles_toml_path = target_dir / "inference" / "routing_profiles.toml"

    if not routing_profiles_toml_path.exists():
        agent_error(
            "routing_profiles.toml not found after config initialization",
            code=PipelexErrorCode.CONFIG_FILE_MISSING,
            params={"surface": "inference", "file": path_label(path=routing_profiles_toml_path)},
        )

    toml_doc = load_toml_with_tomlkit(routing_profiles_toml_path)

    # Template defaults with no primary named: the template's own profile already routes among
    # every backend the template enables, so it stays active.
    if config.get("backends") is None and config.get("primary_backend") is None:
        return str(toml_doc["active"])

    # Case 1: Only one backend → use all_{backend_key}
    if len(selected_backend_keys) == 1:
        backend_key = selected_backend_keys[0]
        profile_name = f"all_{backend_key}"

        # Create profile if it doesn't exist
        profiles: dict[str, Any] = toml_doc.get("profiles") or {}  # type: ignore[assignment]
        if profile_name not in profiles:
            if "profiles" not in toml_doc:
                toml_doc["profiles"] = {}
            profile_data = {
                "description": f"Use {backend_key} backend for all its supported models",
                "default": backend_key,
            }
            toml_doc["profiles"][profile_name] = profile_data  # type: ignore[index]

        toml_doc["active"] = profile_name
        save_toml_to_path(toml_doc, path=routing_profiles_toml_path)
        return profile_name

    # Case 2: Multiple backends → need primary_backend
    primary_backend: str | None = config.get("primary_backend")

    if primary_backend is None:
        agent_argument_error(
            f"primary_backend is required when multiple backends are selected ({', '.join(selected_backend_keys)})",
            argument="primary_backend",
            reason="required when several backends are selected",
        )

    if primary_backend not in selected_backend_keys:
        agent_argument_error(
            f"primary_backend '{primary_backend}' is not in the selected backends: {', '.join(selected_backend_keys)}",
            argument="primary_backend",
            reason="not among the selected backends",
        )

    # Build custom_routing profile
    remaining_backends = [backend for backend in selected_backend_keys if backend != primary_backend]
    fallback_order = [primary_backend, *remaining_backends]

    if "profiles" not in toml_doc:
        toml_doc["profiles"] = {}

    new_profiles = table()

    custom_routing_profile = table()
    custom_routing_profile["description"] = "Custom routing"
    custom_routing_profile["default"] = primary_backend
    custom_routing_profile["fallback_order"] = fallback_order
    custom_routing_profile["routes"] = table()
    new_profiles["custom_routing"] = custom_routing_profile

    # Preserve existing profiles after custom_routing
    existing_profiles: dict[str, Any] = toml_doc.get("profiles") or {}  # type: ignore[assignment]
    for profile_key, profile_value in existing_profiles.items():  # type: ignore[union-attr]
        if profile_key != "custom_routing":
            new_profiles[profile_key] = profile_value

    toml_doc["profiles"] = new_profiles  # type: ignore[assignment]
    toml_doc["active"] = "custom_routing"

    save_toml_to_path(toml_doc, path=routing_profiles_toml_path)
    return "custom_routing"


def agent_init_cmd(
    config: Annotated[
        str | None,
        typer.Option(
            "--config",
            "-c",
            # Typer renders help as Rich markup, which drops an unescaped [str] or [run]: \[ prints the bracket.
            help=(
                "Inline JSON string or path to a JSON file. "
                r'Schema: {"execution": "hosted" | "local", "backends": list\[str], "primary_backend": str}. '
                "All fields are optional. "
                r"execution: where runs execute by default, written to \[run] execution; 'hosted' runs on the hosted Pipelex API "
                "with the key in PIPELEX_API_KEY and configures no backend; 'local' (the default) runs on this machine. "
                "backends: backend keys to enable (e.g. 'openai', 'anthropic', 'openrouter'). Omit to keep template defaults "
                "and the template's routing profile. "
                "primary_backend: required when 2+ backends are named."
            ),
        ),
    ] = None,
    global_: Annotated[
        bool,
        typer.Option(
            "--global",
            "-g",
            help="Force the home configuration directory (~/.pipelex/, or PIPELEX_HOME).",
        ),
    ] = False,
    output_format: Annotated[
        CliOutputFormat,
        typer.Option("--format", help="Success output format: markdown (default) or json (structured)"),
    ] = CliOutputFormat.MARKDOWN,
    error_format: Annotated[
        CliOutputFormat | None,
        typer.Option("--error-format", help="Error output format: markdown or json (defaults to the program's --error-format, then to --format)"),
    ] = None,
) -> None:
    """Initialize Pipelex configuration (non-interactive).

    Sets up config files, where runs execute, inference backends, routing profile, and telemetry.
    Credentials are NOT configured — use 'pipelex-agent doctor' to check credential
    health, and 'pipelex init credentials' if needed. A hosted setup reads its key from
    PIPELEX_API_KEY, which a person gets with 'pipelex login'.

    Target directory: project .pipelex/ at detected project root by default.
    Use --global/-g to force the home configuration directory (~/.pipelex/, or PIPELEX_HOME).

    Config JSON schema::

        {
            "execution": "local",
            "backends": ["openrouter", "openai"],
            "primary_backend": "openai"
        }

    - execution: where runs execute by default, written to `[run] execution` in the target
      pipelex.toml. "hosted" runs on the hosted Pipelex API and configures no backend or
      routing, so it refuses backends and primary_backend. "local", or no execution at all,
      runs on this machine and configures the backends below.
    - backends: list of backend keys to enable. Omit to keep all template defaults and the
      template's routing profile, which routes among every backend it enables.
    - primary_backend: required when 2+ backends are named. Auto-derived when only
      1 backend is selected. Named alone, it keeps the template's backends and routes to it first.

    Telemetry: global init seeds an active `telemetry.toml` template with all destinations
    off; project init drops in a commented-out template that inherits the user's global
    telemetry settings via layered loading. Edit `telemetry.toml` to enable destinations.
    """
    use_agent_cli_error_format(error_format=error_format, output_format=output_format)

    try:
        # Parse config
        parsed_config = _parse_config_arg(config)
        execution = _resolve_execution(config=parsed_config)

        # Resolve target directory
        target_dir = _resolve_target_dir(global_=global_)

        project_folder = None if global_ else target_dir.parent
        if project_folder is not None and holds_untrusted_config(project_folder=project_folder):
            agent_argument_error(
                f"'{project_folder}' already holds a .pipelex the person has not trusted. "
                f"Ask them to read it, then to run: {trust_command(folder=project_folder)}",
                argument="--global",
                reason="omitted in a project whose folder is not trusted",
            )

        with trust_created_config(project_folder=project_folder) as created_trust:
            # Step 1: Copy config files (skips inference/ directory)
            config_files_copied = init_config(reset=True, target_dir=target_dir)

            # Step 1.5: Copy inference templates (init_config skips inference/)
            _copy_inference_templates(target_dir)

            # Step 1.6: Copy telemetry template. Global init seeds active defaults;
            # project init drops in a commented-out template so it doesn't shadow
            # the user's global telemetry settings during layered loading.
            _copy_telemetry_template(target_dir, for_project=not global_)

            # Step 1.7: Write where runs execute
            write_run_execution(pipelex_toml_path=target_dir / "pipelex.toml", execution=execution)
            note_init_execution(execution=execution)

            result_payload: dict[str, Any] = {
                "success": True,
                "target_dir": str(target_dir),
                "config_files_copied": config_files_copied,
                "execution": execution.value,
            }
            match execution:
                case RunExecution.HOSTED:
                    # Hosted runs use none of this machine's backends: the kit's inference files stay as written. The key
                    # comes from the environment, since an agent cannot sign in through a browser.
                    result_payload["api_key_set"] = find_pipelex_api_key() is not None
                case RunExecution.LOCAL:
                    # Step 2: Configure backends
                    template_backends_path = Path(str(get_kit_configs_dir() / "inference" / "backends.toml"))
                    backends_toml_path = target_dir / "inference" / "backends.toml"
                    backends_enabled = _configure_backends(
                        config=parsed_config, backends_toml_path=backends_toml_path, template_backends_path=template_backends_path
                    )
                    note_init_backends(backend_keys=backends_enabled)

                    # Step 3: Configure routing
                    routing_profile = _configure_routing(backends_enabled, config=parsed_config, target_dir=target_dir)

                    result_payload["backends_enabled"] = backends_enabled
                    result_payload["routing_profile"] = routing_profile

        # A project's own setting wins over the one just written, so a global choice it overrides is reported
        shadow = find_project_execution_shadow(
            target_config_dir=target_dir, execution=execution, project_config_dir=config_manager.project_config_dir
        )
        warnings = [describe_project_execution_shadow(shadow=shadow)] if shadow is not None else []
        if project_folder is not None and created_trust.untrusted_because is not None:
            warnings.append(
                f"This configuration does not apply yet: {created_trust.untrusted_because}. "
                f"To apply it, the person runs: {trust_command(folder=project_folder)}"
            )
        if warnings:
            result_payload["warnings"] = warnings

        # Output result
        agent_success_formatted(result_payload, markdown_renderer=_format_init_markdown, output_format=output_format)

    except typer.Exit:
        raise
    except Exception as exc:  # ruff: ignore[blind-except]
        # Agent CLI command boundary: agent_error() (NoReturn) converts any unexpected failure into its problem.
        agent_error(f"Initialization failed: {exc}", cause=exc)
