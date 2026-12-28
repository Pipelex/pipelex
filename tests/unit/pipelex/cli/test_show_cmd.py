"""Unit tests for the `pipelex show` report logic (pipelex/cli/commands/show_cmd.py).

Covers the do_* functions directly with mocked hub getters — the Typer wrappers
(arg parsing, --help) are owned by our cross-repo spec suite.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from rich.console import Console

from pipelex.base_exceptions import PipelexConfigError
from pipelex.cli.commands.show_cmd import do_list_pipes, do_show_backends, do_show_config, do_show_pipe
from pipelex.cli.exceptions import PipelexCLIError
from pipelex.cogt.model_backends.credential_resolution import CredentialResolution
from pipelex.errors.problem import ProblemView
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.system.configuration.config_loader import CONFIG_NAME
from pipelex.system.environment import CONFIG_DIR_NAME
from pipelex.tools.misc.exceptions import TomlError

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

pytestmark = pytest.mark.usefixtures("every_folder_trusted")


def _make_backend(
    name: str,
    enabled: bool,
    endpoint: str | None = None,
    model_count: int = 0,
    unresolved_credentials: dict[str, list[str]] | None = None,
) -> SimpleNamespace:
    unresolved = unresolved_credentials or {}
    return SimpleNamespace(
        name=name,
        enabled=enabled,
        endpoint=endpoint,
        model_specs={f"model_{model_index}": object() for model_index in range(model_count)},
        unresolved_credentials=unresolved,
        unresolved_credential_vars=sorted({var_name for var_names in unresolved.values() for var_name in var_names}),
    )


def _make_routing_profile(
    name: str = "standard",
    description: str | None = "The standard profile",
    default: str | None = "openai",
    routes: dict[str, str] | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(name=name, description=description, default=default, routes=routes or {})


class TestShowCmd:
    @pytest.fixture
    def console(self, mocker: MockerFixture) -> Console:
        recorded_console = Console(width=120, record=True, color_system=None)
        mocker.patch("pipelex.cli.commands.show_cmd.get_console", return_value=recorded_console)
        return recorded_console

    @pytest.fixture
    def telemetry(self, mocker: MockerFixture) -> Any:
        telemetry_manager = mocker.Mock()
        mocker.patch("pipelex.cli.commands.show_cmd.get_telemetry_manager", return_value=telemetry_manager)
        return telemetry_manager

    def _mock_backend_setup(
        self,
        mocker: MockerFixture,
        backends: list[SimpleNamespace],
        routing_profile: SimpleNamespace,
    ) -> None:
        mocker.patch("pipelex.cli.commands.show_cmd.get_secrets_provider")
        models_manager = SimpleNamespace(
            inference_backend_library=SimpleNamespace(root={backend.name: backend for backend in backends}),
            routing_profile=routing_profile,
        )
        mocker.patch("pipelex.cli.commands.show_cmd.get_models_manager", return_value=models_manager)

    def test_do_show_config_pretty_prints_loaded_config(self, mocker: MockerFixture) -> None:
        """The loaded config is pretty-printed under the expected title."""
        fake_config = {"pipelex": "config"}
        mocked_manager = mocker.patch("pipelex.cli.commands.show_cmd.config_manager")
        mocked_manager.load_config.return_value = fake_config
        pretty_print_mock = mocker.patch("pipelex.cli.commands.show_cmd.pretty_print")

        do_show_config()

        pretty_print_mock.assert_called_once_with(fake_config, title="Pipelex configuration")

    @pytest.mark.parametrize(
        ("failure", "expected_message", "expected_code"),
        [
            (TomlError(message="bad toml", doc="", pos=0, lineno=1, colno=1), "bad toml", PipelexErrorCode.CONFIG_SYNTAX),
            (FileNotFoundError("pipelex.toml"), "pipelex.toml", PipelexErrorCode.CONFIG_FILE_MISSING),
        ],
    )
    def test_do_show_config_wraps_load_failures(
        self,
        mocker: MockerFixture,
        failure: Exception,
        expected_message: str,
        expected_code: PipelexErrorCode,
    ) -> None:
        """A load failure surfaces as PipelexConfigError with context: a syntax error, or a file that cannot be read."""
        mocked_manager = mocker.patch("pipelex.cli.commands.show_cmd.config_manager")
        mocked_manager.load_config.side_effect = failure

        with pytest.raises(PipelexConfigError, match=f"Error loading configuration: {expected_message}") as exc_info:
            do_show_config()
        assert exc_info.value.resolve_error_code() == expected_code

    @pytest.mark.usefixtures("no_pipelex_home")
    @pytest.mark.parametrize(
        ("broken_layer", "expected_file"),
        [
            ("project", ".pipelex/pipelex.toml"),
            ("home", "~/.pipelex/pipelex.toml"),
        ],
    )
    def test_do_show_config_names_the_layer_that_does_not_parse(
        self, mocker: MockerFixture, tmp_path: Path, broken_layer: str, expected_file: str
    ) -> None:
        """A syntax error names the layer at fault, where its line and column are, without the home directory."""
        home_dir = tmp_path / "home"
        project_dir = home_dir / "project"
        (project_dir / ".git").mkdir(parents=True)
        broken_dir = (project_dir if broken_layer == "project" else home_dir) / CONFIG_DIR_NAME
        broken_dir.mkdir(parents=True, exist_ok=True)
        (broken_dir / CONFIG_NAME).write_text("[pipelex\n", encoding="utf-8")
        mocker.patch.object(Path, "home", return_value=home_dir)
        mocker.patch.object(Path, "cwd", return_value=project_dir)

        with pytest.raises(PipelexConfigError) as exc_info:
            do_show_config()

        assert exc_info.value.resolve_error_code() == PipelexErrorCode.CONFIG_SYNTAX
        assert exc_info.value.file == expected_file
        step = exc_info.value.to_problem(view=ProblemView.OPERATOR).next_step.detail
        assert step.startswith(f"Fix the TOML of the file '{expected_file}' of the pipelex configuration at line 1, column ")
        assert str(tmp_path) not in step

    @pytest.mark.usefixtures("no_pipelex_home")
    def test_do_show_config_names_the_file_it_cannot_read(self, mocker: MockerFixture, tmp_path: Path) -> None:
        """A file the load cannot open is named as the OS named it, without the home directory, never as the base file's name."""
        home_dir = tmp_path / "home"
        unreadable = home_dir / CONFIG_DIR_NAME / "pipelex_override.toml"
        mocker.patch.object(Path, "home", return_value=home_dir)
        mocked_manager = mocker.patch("pipelex.cli.commands.show_cmd.config_manager")
        mocked_manager.load_config.side_effect = PermissionError(13, "Permission denied", str(unreadable))

        with pytest.raises(PipelexConfigError) as exc_info:
            do_show_config()

        assert exc_info.value.file == "~/.pipelex/pipelex_override.toml"

    def test_do_list_pipes_tracks_pipe_count(self, mocker: MockerFixture, telemetry: Any) -> None:
        """Listing pipes delegates to the library and reports the count to telemetry."""
        pipe_library = mocker.Mock()
        pipe_library.pretty_list_pipes.return_value = 7
        mocker.patch("pipelex.cli.commands.show_cmd.get_pipe_library", return_value=pipe_library)

        do_list_pipes()

        pipe_library.pretty_list_pipes.assert_called_once()
        telemetry.track_event.assert_called_once()
        _, call_kwargs = telemetry.track_event.call_args
        assert call_kwargs["properties"] == {"nb_pipes": 7}

    def test_do_show_pipe_pretty_prints_pipe(self, mocker: MockerFixture, telemetry: Any) -> None:
        """Showing a pipe fetches it from the hub and pretty-prints it."""
        fake_pipe = SimpleNamespace(type="PipeLLM")
        get_required_entry_pipe_mock = mocker.patch("pipelex.cli.commands.show_cmd.get_required_entry_pipe", return_value=fake_pipe)
        pretty_print_mock = mocker.patch("pipelex.cli.commands.show_cmd.pretty_print")

        do_show_pipe(pipe_code="my_pipe")

        get_required_entry_pipe_mock.assert_called_once_with(pipe_code="my_pipe")
        pretty_print_mock.assert_called_once_with(fake_pipe, title="Pipe 'my_pipe'")
        telemetry.track_event.assert_called_once()

    def test_do_show_backends_no_backends(self, mocker: MockerFixture, console: Console, telemetry: Any) -> None:
        """An empty backend library prints a warning and stops."""
        self._mock_backend_setup(mocker, backends=[], routing_profile=_make_routing_profile())

        do_show_backends()

        output = console.export_text()
        assert "No backends configured." in output
        telemetry.track_event.assert_not_called()

    def test_do_show_backends_enabled_only_hides_disabled(self, mocker: MockerFixture, console: Console, telemetry: Any) -> None:
        """Default mode lists only enabled backends and hints at the hidden ones."""
        backends = [
            _make_backend("openai", enabled=True, endpoint="https://api.openai.com", model_count=2),
            _make_backend("anthropic", enabled=False, endpoint="https://api.anthropic.com", model_count=1),
        ]
        self._mock_backend_setup(mocker, backends=backends, routing_profile=_make_routing_profile(routes={"gpt-*": "openai"}))

        do_show_backends(show_all=False)

        output = console.export_text()
        assert "Enabled Backends" in output
        assert "openai" in output
        assert "https://api.openai.com" in output
        assert "anthropic" not in output.split("Active Routing Profile")[0]
        assert "1 disabled backend(s) hidden" in output
        assert "pipelex show backends --all" in output
        assert "Active Routing Profile: standard" in output
        assert "Default Backend: openai" in output
        assert "Routing Rules:" in output
        assert "gpt-*" in output
        telemetry.track_event.assert_called_once()
        _, call_kwargs = telemetry.track_event.call_args
        assert call_kwargs["properties"] == {"nb_backends": 2}

    @pytest.mark.usefixtures("telemetry")
    def test_do_show_backends_lists_a_backend_whose_credentials_this_boot_did_not_resolve(self, mocker: MockerFixture, console: Console) -> None:
        """The command boots keyless, which keeps every backend: one whose key is unset is listed with its variables."""
        backends = [
            _make_backend(
                "azure_openai",
                enabled=True,
                model_count=3,
                unresolved_credentials={"endpoint": ["AZURE_API_BASE"], "api_key": ["AZURE_API_KEY"]},
            ),
            _make_backend("groq", enabled=True, endpoint="https://api.groq.com", model_count=1, unresolved_credentials={"api_key": ["GROQ_API_KEY"]}),
            _make_backend("ollama", enabled=True, endpoint="http://localhost:11434", model_count=1),
        ]
        self._mock_backend_setup(mocker, backends=backends, routing_profile=_make_routing_profile())

        do_show_backends(show_all=False)

        output = console.export_text()
        rows = {line.split()[1]: line for line in output.splitlines() if line.startswith("│") and len(line.split()) > 1}
        assert "Credential variables" in output
        assert "not resolved" in rows["azure_openai"]
        assert "AZURE_API_BASE" in rows["azure_openai"]
        assert "AZURE_API_KEY" in rows["azure_openai"]
        assert "https://api.groq.com" in rows["groq"]
        assert "not resolved" not in rows["groq"]
        assert "GROQ_API_KEY" in rows["groq"]
        assert "http://localhost:11434" in rows["ollama"]
        assert "none" in rows["ollama"]
        assert "does not resolve credentials" in output

    def test_do_show_backends_prints_a_bracketed_variable_name_as_written(self, mocker: MockerFixture, console: Console) -> None:
        """The placeholder syntax allows brackets in a name, which Rich would otherwise read as markup."""
        backends = [
            _make_backend("acme", enabled=True, model_count=1, unresolved_credentials={"endpoint": ["ACME[/x]"], "api_key": ["KEY[bold]X"]}),
        ]
        self._mock_backend_setup(mocker, backends=backends, routing_profile=_make_routing_profile())

        do_show_backends(show_all=False)

        output = console.export_text()
        assert "not resolved (ACME[/x])" in output
        assert "KEY[bold]X" in output

    @pytest.mark.usefixtures("telemetry")
    def test_do_show_backends_show_all_includes_status_column(self, mocker: MockerFixture, console: Console, tmp_path: Path) -> None:
        """--all loads the library keyless, disabled backends included, and shows Enabled/Disabled status."""
        backends = [
            _make_backend("openai", enabled=True, model_count=1),
            _make_backend("anthropic", enabled=False, model_count=1),
        ]
        mocker.patch("pipelex.cli.commands.show_cmd.get_secrets_provider")
        models_manager = SimpleNamespace(
            inference_backend_library=SimpleNamespace(root={}),
            routing_profile=_make_routing_profile(routes={}),
        )
        mocker.patch("pipelex.cli.commands.show_cmd.get_models_manager", return_value=models_manager)
        mocked_config_manager = mocker.patch("pipelex.cli.commands.show_cmd.config_manager")
        mocked_config_manager.backends_file_paths.return_value = [tmp_path / "backends.toml"]
        mocked_config_manager.backends_dir_path = tmp_path / "backends"
        keyless_library = SimpleNamespace(root={backend.name: backend for backend in backends}, load=mocker.Mock())
        library_class_mock = mocker.patch("pipelex.cli.commands.show_cmd.InferenceBackendLibrary", return_value=keyless_library)

        do_show_backends(show_all=True)

        library_class_mock.assert_called_once()
        load_kwargs = keyless_library.load.call_args.kwargs
        assert load_kwargs["include_disabled"] is True
        assert load_kwargs["credentials"] is CredentialResolution.SKIP
        output = console.export_text()
        assert "All Configured Backends" in output
        assert "Status" in output
        assert "Enabled" in output
        assert "Disabled" in output
        assert "anthropic" in output
        assert "disabled backend(s) hidden" not in output

    @pytest.mark.usefixtures("telemetry")
    def test_do_show_backends_no_routes_prints_placeholder(self, mocker: MockerFixture, console: Console) -> None:
        """A routing profile without rules prints the no-rules placeholder."""
        backends = [_make_backend("openai", enabled=True)]
        self._mock_backend_setup(mocker, backends=backends, routing_profile=_make_routing_profile(description=None, default=None, routes={}))

        do_show_backends()

        output = console.export_text()
        assert "No specific routing rules defined." in output
        assert "Default Backend:" not in output

    @pytest.mark.usefixtures("telemetry")
    def test_do_show_backends_markup_error_in_routing_profile(self, mocker: MockerFixture, console: Console) -> None:
        """Bad markup in routing profile data degrades to a warning, not a crash."""
        backends = [_make_backend("openai", enabled=True)]
        bad_profile = _make_routing_profile(name="bad[/bold]name", description=None, default=None, routes={})
        self._mock_backend_setup(mocker, backends=backends, routing_profile=bad_profile)

        do_show_backends()

        output = console.export_text()
        assert "Warning: Could not display routing profile information:" in output

    @pytest.mark.usefixtures("console")
    def test_do_show_backends_wraps_access_errors(self, mocker: MockerFixture) -> None:
        """Failures while accessing backend config surface as PipelexCLIError."""
        mocker.patch("pipelex.cli.commands.show_cmd.get_secrets_provider", side_effect=OSError("denied"))

        with pytest.raises(PipelexCLIError, match="Error accessing backend or routing configuration: denied") as exc_info:
            do_show_backends()
        assert exc_info.value.resolve_error_code() == PipelexErrorCode.CONFIG_INVALID
