import shutil
from collections.abc import Callable, Mapping
from pathlib import Path

from pipelex.tools.audio_conversion.audio_conversion_config import (
    AUDIO_CONVERSION_BACKEND_FFMPEG,
    AUDIO_CONVERSION_BACKEND_NONE,
    AudioConversionConfig,
)
from pipelex.tools.audio_conversion.audio_converter_protocol import AudioConverterProtocol
from pipelex.tools.audio_conversion.exceptions import AudioConverterMisconfiguredError
from pipelex.tools.audio_conversion.ffmpeg_converter import FfmpegConverter

# A plugin's factory for one audio converter, registered with `PluginRegistrar.add_audio_converter`: the whole
# `[runtime.audio_conversion]` table in, the converter out. Called once at boot, when the table's `backend` names the
# factory's method, never at registration, so a factory may build its HTTP client or read its own settings while
# `register` stays import-light. It reads what it needs beyond the table, a converter service's address for instance,
# from wherever its plugin keeps its settings, and raises `AudioConverterMisconfiguredError` when they are missing, so the
# boot fails rather than the first recording.
AudioConverterFactoryFn = Callable[[AudioConversionConfig], AudioConverterProtocol]


def make_optional_audio_converter_from_config(
    *,
    config: AudioConversionConfig,
    plugin_factories: Mapping[str, AudioConverterFactoryFn],
) -> AudioConverterProtocol | None:
    """The converter `[runtime.audio_conversion]` names, or None when it names `none`.

    Called at boot, so a backend named but unusable fails the boot rather than the first recording. Nothing is
    contacted here: a converter service down at boot is the converter being unavailable later, not a misconfiguration.

    Args:
        config: The `[runtime.audio_conversion]` table.
        plugin_factories: The factories plugins registered, by the backend name each answers to.

    Raises:
        AudioConverterMisconfiguredError: The `ffmpeg` binary is not found, or the backend names no registered plugin.
    """
    backend = config.backend.strip()
    if backend == AUDIO_CONVERSION_BACKEND_NONE:
        return None
    if backend == AUDIO_CONVERSION_BACKEND_FFMPEG:
        ffmpeg_config = config.ffmpeg
        found_binary = shutil.which(ffmpeg_config.binary) if ffmpeg_config.binary.strip() else None
        if found_binary is None:
            msg = (
                f"The audio converter is ffmpeg but the binary '{ffmpeg_config.binary}' set in "
                "[runtime.audio_conversion.ffmpeg] is not found: install FFmpeg or set the binary's path."
            )
            raise AudioConverterMisconfiguredError(msg)
        return FfmpegConverter(
            # Absolute, so a relative path set in the configuration names the same executable from any working directory.
            binary_path=Path(found_binary).resolve(),
            timeout_seconds=ffmpeg_config.timeout_seconds,
            max_source_bytes=config.max_source_bytes,
            max_output_bytes=ffmpeg_config.max_output_bytes,
        )
    factory = plugin_factories.get(backend)
    if factory is None:
        registered = ", ".join(sorted([AUDIO_CONVERSION_BACKEND_NONE, AUDIO_CONVERSION_BACKEND_FFMPEG, *plugin_factories]))
        msg = (
            f"The audio converter '{backend}' set in [runtime.audio_conversion] backend is neither built in nor registered by a plugin: "
            f"the backends are {registered}. Install or enable the plugin that provides it, or fix the name."
        )
        raise AudioConverterMisconfiguredError(msg)
    return factory(config)
