import tomllib
from pathlib import Path
from typing import Any

import pytest
from mthds.protocol.problem.registry import CoreCode
from pytest_mock import MockerFixture

from pipelex.errors.problem import ProblemView
from pipelex.runtime_hub import get_optional_audio_converter
from pipelex.tools.audio_conversion.audio_conversion_config import AudioConversionConfig
from pipelex.tools.audio_conversion.audio_converter_factory import AudioConverterFactoryFn, make_optional_audio_converter_from_config
from pipelex.tools.audio_conversion.audio_converter_protocol import AudioConverterProtocol
from pipelex.tools.audio_conversion.exceptions import AudioConverterMisconfiguredError
from pipelex.tools.audio_conversion.ffmpeg_converter import FfmpegConverter

_REPO_ROOT = next(parent for parent in Path(__file__).resolve().parents if parent.name == "tests").parent
_PACKAGED_CONFIG_PATH = _REPO_ROOT / "pipelex" / "pipelex.toml"
_FACTORY_MODULE = "pipelex.tools.audio_conversion.audio_converter_factory"


def _packaged_table() -> dict[str, Any]:
    packaged: dict[str, Any] = tomllib.loads(_PACKAGED_CONFIG_PATH.read_text(encoding="utf-8"))
    table: dict[str, Any] = packaged["runtime"]["audio_conversion"]
    return table


def _config(*, backend: str, binary: str = "ffmpeg") -> AudioConversionConfig:
    table = _packaged_table()
    table["backend"] = backend
    table["ffmpeg"]["binary"] = binary
    return AudioConversionConfig.model_validate(table)


class TestAudioConverterFactory:
    def test_the_packaged_default_converts_nothing(self) -> None:
        config = AudioConversionConfig.model_validate(_packaged_table())

        assert config.backend == "none"
        assert config.max_source_bytes == 50_000_000
        assert config.ffmpeg.timeout_seconds == 300
        assert make_optional_audio_converter_from_config(config=config, plugin_factories={}) is None

    def test_a_booted_runtime_has_no_converter_by_default(self) -> None:
        assert get_optional_audio_converter() is None

    def test_ffmpeg_found_on_the_path_is_built_with_its_absolute_path(self, mocker: MockerFixture) -> None:
        mocker.patch(f"{_FACTORY_MODULE}.shutil.which", return_value="/usr/bin/ffmpeg")

        converter = make_optional_audio_converter_from_config(config=_config(backend="ffmpeg"), plugin_factories={})

        assert isinstance(converter, FfmpegConverter)
        assert converter.converter_name == "ffmpeg"
        assert converter.binary_path == Path("/usr/bin/ffmpeg").resolve()

    @pytest.mark.parametrize("binary", ["ffmpeg", ""], ids=["not-found", "empty"])
    def test_ffmpeg_not_found_fails_the_boot(self, mocker: MockerFixture, binary: str) -> None:
        mocker.patch(f"{_FACTORY_MODULE}.shutil.which", return_value=None)

        with pytest.raises(AudioConverterMisconfiguredError) as raised:
            make_optional_audio_converter_from_config(config=_config(backend="ffmpeg", binary=binary), plugin_factories={})

        assert raised.value.to_problem(view=ProblemView.CALLER).code == CoreCode.RUNTIME_MISCONFIGURED

    def test_a_plugin_backend_is_built_by_its_factory_with_the_whole_table(self, mocker: MockerFixture) -> None:
        built: AudioConverterProtocol = mocker.MagicMock()
        seen: list[AudioConversionConfig] = []

        def factory(config: AudioConversionConfig) -> AudioConverterProtocol:
            seen.append(config)
            return built

        config = _config(backend="converter_service")
        converter = make_optional_audio_converter_from_config(config=config, plugin_factories={"converter_service": factory})

        assert converter is built
        assert seen == [config]

    def test_an_unknown_backend_fails_the_boot_listing_the_backends(self, mocker: MockerFixture) -> None:
        factory: AudioConverterFactoryFn = mocker.MagicMock()

        with pytest.raises(AudioConverterMisconfiguredError) as raised:
            make_optional_audio_converter_from_config(config=_config(backend="sox"), plugin_factories={"converter_service": factory})

        assert "converter_service, ffmpeg, none" in str(raised.value)
