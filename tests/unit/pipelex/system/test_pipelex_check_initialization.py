from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pytest_mock import MockerFixture

from pipelex.system.configuration.config_check import CONFIG_NAME, PLXT_CONFIG_NAME, check_is_initialized


def _make_resolve_config_file(config_dir: Path) -> Callable[[str], Path]:
    def resolve_config_file(name: str) -> Path:
        return config_dir / name

    return resolve_config_file


class TestPipelexCheckInitialization:
    """Test the check_is_initialized function from config_check module."""

    def _setup_config_dir(self, tmp_path: Path, *, config_files: bool = False) -> Path:
        """Create the config directory structure and optionally create config files."""
        config_dir = tmp_path / ".pipelex"
        inference_dir = config_dir / "inference"
        inference_dir.mkdir(parents=True)
        if config_files:
            (config_dir / CONFIG_NAME).write_text("[runtime]\n")
            (config_dir / PLXT_CONFIG_NAME).write_text("[plxt]\n")
        return config_dir

    def _mock_config_manager_paths(self, mocker: MockerFixture, config_dir: Path, backends_file: str, routing_file: str) -> None:
        """Mock config_manager properties used by config_check."""
        mock_manager = mocker.MagicMock()
        mock_manager.backends_file_path = backends_file
        mock_manager.routing_profiles_file_path = routing_file
        mock_manager.resolve_config_file = _make_resolve_config_file(config_dir)
        mocker.patch("pipelex.system.configuration.config_check.config_manager", mock_manager)

    @pytest.mark.parametrize(
        ("has_backends", "has_routing", "has_config_files", "print_warning_if_not"),
        [
            pytest.param(False, True, True, False, id="backends-missing"),
            pytest.param(True, False, True, False, id="routing-missing"),
            pytest.param(False, False, False, False, id="all-missing"),
            pytest.param(False, True, True, True, id="backends-missing-with-the-warning"),
            pytest.param(True, False, True, True, id="routing-missing-with-the-warning"),
        ],
    )
    def test_check_is_initialized_returns_false_when_a_required_file_is_missing(
        self,
        tmp_path: Path,
        mocker: MockerFixture,
        has_backends: bool,
        has_routing: bool,
        has_config_files: bool,
        print_warning_if_not: bool,
    ) -> None:
        config_dir = self._setup_config_dir(tmp_path, config_files=has_config_files)
        inference_dir = config_dir / "inference"
        backends_file = inference_dir / "backends.toml"
        routing_file = inference_dir / "routing_profiles.toml"
        if has_backends:
            backends_file.write_text("[backends]\nconfig = 'value'")
        if has_routing:
            routing_file.write_text("[routing]\nconfig = 'value'")

        self._mock_config_manager_paths(mocker, config_dir, str(backends_file), str(routing_file))
        if print_warning_if_not:
            mocker.patch("pipelex.system.configuration.config_check.get_console", return_value=mocker.MagicMock())

        assert check_is_initialized(print_warning_if_not=print_warning_if_not) is False

    def test_check_is_initialized_prints_warning_when_not_initialized(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """Test that check_is_initialized prints warning and returns False when not initialized and print_warning_if_not is True."""
        config_dir = self._setup_config_dir(tmp_path, config_files=False)
        inference_dir = config_dir / "inference"
        backends_file = inference_dir / "backends.toml"
        routing_file = inference_dir / "routing_profiles.toml"

        self._mock_config_manager_paths(mocker, config_dir, str(backends_file), str(routing_file))

        mock_console = mocker.MagicMock()
        mocker.patch("pipelex.system.configuration.config_check.get_console", return_value=mock_console)

        result = check_is_initialized(print_warning_if_not=True)

        assert result is False
        assert mock_console.print.called

    def test_check_is_initialized_returns_true_when_all_files_exist(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """Test that check_is_initialized returns True when all required files exist, whether or not the warning is asked for by name."""
        config_dir = self._setup_config_dir(tmp_path, config_files=True)
        inference_dir = config_dir / "inference"
        backends_file = inference_dir / "backends.toml"
        routing_file = inference_dir / "routing_profiles.toml"
        backends_file.write_text("[backends]\nconfig = 'value'")
        routing_file.write_text("[routing]\nconfig = 'value'")

        self._mock_config_manager_paths(mocker, config_dir, str(backends_file), str(routing_file))

        assert check_is_initialized() is True
        assert check_is_initialized(print_warning_if_not=True) is True
