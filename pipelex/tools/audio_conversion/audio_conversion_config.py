from typing import Annotated

from pydantic import Field

from pipelex.system.configuration.config_model import ConfigModel

# The backend that converts nothing, the default: every check and every step behaves as if no conversion existed.
AUDIO_CONVERSION_BACKEND_NONE = "none"
# The built-in backend, FFmpeg run on this machine.
AUDIO_CONVERSION_BACKEND_FFMPEG = "ffmpeg"
# The backend names a plugin may not register, since the runtime gives them their meaning.
RESERVED_AUDIO_CONVERSION_BACKENDS: frozenset[str] = frozenset({AUDIO_CONVERSION_BACKEND_NONE, AUDIO_CONVERSION_BACKEND_FFMPEG})


class FfmpegConversionConfig(ConfigModel):
    """`[runtime.audio_conversion.ffmpeg]`: FFmpeg run on this machine, for a developer's machine and the tests."""

    # The executable, a name looked up on the PATH or a path to it.
    binary: str
    # How long one conversion or measurement may run before its process is killed.
    timeout_seconds: Annotated[float, Field(gt=0)]
    # The most one conversion writes, its own bound since a lossless target writes many times its compressed source.
    max_output_bytes: Annotated[int, Field(ge=1)]


class AudioConversionConfig(ConfigModel):
    """`[runtime.audio_conversion]`: whether, and with what, the runtime converts a recording a model cannot read or write.

    `backend` is `none`, the default, `ffmpeg`, or the name a plugin registers its converter under with
    `PluginRegistrar.add_audio_converter`. A backend named but unusable fails the boot with `runtime.misconfigured`
    rather than the first recording.
    """

    backend: str
    # The largest recording the runtime hands a converter, the converter service's own input cap.
    max_source_bytes: Annotated[int, Field(ge=1)]
    ffmpeg: FfmpegConversionConfig
