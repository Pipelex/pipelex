"""The audio-converter seam: a plugin registers a converter factory under a backend name, which boot builds when the configuration names it."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from pipelex.plugins.contract import PLUGIN_API_VERSION
from pipelex.plugins.exceptions import DuplicateAudioConverterError, ReservedAudioConverterMethodError
from pipelex.plugins.registrar import PluginOrigin, PluginRegistrar
from pipelex.tools.audio_conversion.ffmpeg_converter import FfmpegConverter

if TYPE_CHECKING:
    from pipelex.system.configuration.configs import PipelexConfig
    from pipelex.tools.audio_conversion.audio_conversion_config import AudioConversionConfig
    from pipelex.tools.audio_conversion.audio_converter_protocol import AudioConverterProtocol


def _make_registrar() -> PluginRegistrar:
    return PluginRegistrar(config=cast("PipelexConfig", SimpleNamespace(runtime=SimpleNamespace(plugins=SimpleNamespace(disabled=[])))))


def _fake_factory(config: AudioConversionConfig) -> AudioConverterProtocol:
    """Stand-in factory: identity is all the registry tests assert."""
    return FfmpegConverter(binary_path=Path("/opt/ffmpeg"), timeout_seconds=1, max_source_bytes=config.max_source_bytes, max_output_bytes=100)


class TestAudioConverterRegistry:
    def test_a_registered_factory_is_kept_under_its_backend_name_and_recorded_on_the_plugin(self) -> None:
        registrar = _make_registrar()
        discovery = registrar.begin_plugin(name="hosted", origin=PluginOrigin.EXTERNAL, targets_api=PLUGIN_API_VERSION, group=None)

        registrar.add_audio_converter(method="converter_service", factory=_fake_factory)

        assert registrar.audio_converters == {"converter_service": _fake_factory}
        assert "audio converter converter_service" in discovery.contributions

    @pytest.mark.parametrize("method", ["none", "ffmpeg"])
    def test_the_runtime_s_own_backend_names_cannot_be_registered(self, method: str) -> None:
        registrar = _make_registrar()
        registrar.begin_plugin(name="hosted", origin=PluginOrigin.EXTERNAL, targets_api=PLUGIN_API_VERSION, group=None)

        with pytest.raises(ReservedAudioConverterMethodError) as exc_info:
            registrar.add_audio_converter(method=method, factory=_fake_factory)

        assert (exc_info.value.method, exc_info.value.plugin) == (method, "hosted")
        assert registrar.audio_converters == {}

    def test_a_duplicate_backend_name_fails_loud_naming_both_plugins(self) -> None:
        registrar = _make_registrar()
        registrar.begin_plugin(name="alpha", origin=PluginOrigin.EXTERNAL, targets_api=PLUGIN_API_VERSION, group=None)
        registrar.add_audio_converter(method="converter_service", factory=_fake_factory)
        registrar.begin_plugin(name="beta", origin=PluginOrigin.EXTERNAL, targets_api=PLUGIN_API_VERSION, group=None)

        with pytest.raises(DuplicateAudioConverterError) as exc_info:
            registrar.add_audio_converter(method="converter_service", factory=_fake_factory)

        assert (exc_info.value.method, exc_info.value.first_plugin, exc_info.value.second_plugin) == ("converter_service", "alpha", "beta")
