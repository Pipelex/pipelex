"""The runtime's audio converter: one recording in, the same sound in another format out, and its length measured.

A transcription step whose model cannot read a recording's format reads the recording converted into a format it reads,
and a speech step whose model cannot write the format the step asks for has the model's speech converted into it; this
seam converts. Every conversion also measures the sound's length, by decoding it, so a recording that passes through
the seam always carries its duration, which the transcription model's length limit is checked against.

Which backend a process uses is `[runtime.audio_conversion] backend`, off by default (`none`), and the hub hands it out
with `get_optional_audio_converter()`. Open Pipelex ships one backend, `ffmpeg`, which runs FFmpeg on this machine for a
developer's machine and the tests and is no isolation boundary; a plugin contributes any other with
`PluginRegistrar.add_audio_converter`, as the hosted plane does for its isolated converter service.

The names here are the runtime's, never the MTHDS standard's: the standard says only what formats a model reads or writes.
"""

from enum import StrEnum
from typing import Annotated, Protocol

from pydantic import BaseModel, ConfigDict, Field
from pydantic.dataclasses import dataclass

from pipelex.tools.misc.audio_file_types import AUDIO_FORMAT_KEYS

# The object metadata a kept converted recording carries, keys lowercase as S3 reads them back: what converted it, into
# which target, the length of the sound, in seconds, so a reuse knows its length without decoding it again, and the
# SHA-256 of the recording it was converted from, so a source replaced at the same key is never read through the
# conversion of the recording it replaced.
AUDIO_METADATA_CONVERTER_VERSION = "converter-version"
AUDIO_METADATA_TARGET = "audio-target"
AUDIO_METADATA_DURATION_SECONDS = "duration-seconds"
AUDIO_METADATA_SOURCE_SHA256 = "source-sha256"


class AudioTargetFormat(StrEnum):
    """The formats a converter writes: Opus in Ogg, MP3, 16-bit PCM WAV and FLAC.

    The values are the runtime's audio format keys (`pipelex.tools.misc.audio_file_types`), so a target is compared with
    a transcription model's declared `inputs` as they are.
    """

    OGG = "ogg"
    MP3 = "mp3"
    WAV = "wav"
    FLAC = "flac"

    @property
    def mime_type(self) -> str:
        """The canonical media type of a file of this format, which the converted `Audio` states."""
        match self:
            case AudioTargetFormat.OGG:
                return "audio/ogg"
            case AudioTargetFormat.MP3:
                return "audio/mpeg"
            case AudioTargetFormat.WAV:
                return "audio/wav"
            case AudioTargetFormat.FLAC:
                return "audio/flac"

    @property
    def is_lossless(self) -> bool:
        """Whether the format keeps every sample, and so takes no bitrate."""
        match self:
            case AudioTargetFormat.WAV | AudioTargetFormat.FLAC:
                return True
            case AudioTargetFormat.OGG | AudioTargetFormat.MP3:
                return False


# The order a model's readable formats are tried in when its spec names no conversion target: Ogg Opus first, the
# transcription target every model reads (C3), then the most compact of the others.
AUDIO_TARGET_PREFERENCE: tuple[AudioTargetFormat, ...] = (AudioTargetFormat.OGG, AudioTargetFormat.MP3, AudioTargetFormat.FLAC, AudioTargetFormat.WAV)

# The transcription target's shape: one channel at 16 kHz, what speech recognition reads, at the bitrate of each lossy
# format that keeps speech intelligible. Ogg Opus at 16 kbit/s is the ratified target (C3).
TRANSCRIPTION_CHANNELS = 1
TRANSCRIPTION_SAMPLE_RATE = 16_000
TRANSCRIPTION_OGG_BITRATE_KBPS = 16
TRANSCRIPTION_MP3_BITRATE_KBPS = 32

# The shape speech is delivered in when it is converted: one channel at 24 kHz, at bitrates a listener does not hear as
# compressed speech.
SPEECH_CHANNELS = 1
SPEECH_SAMPLE_RATE = 24_000
SPEECH_OGG_BITRATE_KBPS = 32
SPEECH_MP3_BITRATE_KBPS = 64


def is_convertible_audio_format_key(*, format_key: str) -> bool:
    """Whether a recording of this format key, whatever its case, is one the runtime hands a converter."""
    return format_key.lower() in AUDIO_FORMAT_KEYS


class AudioTarget(BaseModel):
    """What a recording is converted into: a format, its channels, its sample rate and, for a lossy format, its bitrate.

    A model, since it crosses a host runtime's boundary inside the assignment of the leaf that converts.
    """

    model_config = ConfigDict(frozen=True, strict=True)

    target_format: AudioTargetFormat = Field(strict=False)
    channels: int = Field(ge=1, le=2)
    sample_rate: int = Field(ge=8_000, le=48_000)
    # In kbit/s; None for a lossless format, which takes none.
    bitrate_kbps: int | None = Field(default=None, ge=6, le=320)

    @property
    def mime_type(self) -> str:
        return self.target_format.mime_type

    @property
    def label(self) -> str:
        """The target in one token, such as `ogg-1ch-16000hz-16k`: what a kept conversion's key and metadata name."""
        label = f"{self.target_format}-{self.channels}ch-{self.sample_rate}hz"
        if self.bitrate_kbps is not None:
            label += f"-{self.bitrate_kbps}k"
        return label

    @classmethod
    def for_transcription(cls, *, target_format: AudioTargetFormat) -> "AudioTarget":
        """The target a recording is converted into for a transcription model that reads `target_format`."""
        bitrate_kbps: int | None
        match target_format:
            case AudioTargetFormat.OGG:
                bitrate_kbps = TRANSCRIPTION_OGG_BITRATE_KBPS
            case AudioTargetFormat.MP3:
                bitrate_kbps = TRANSCRIPTION_MP3_BITRATE_KBPS
            case AudioTargetFormat.WAV | AudioTargetFormat.FLAC:
                bitrate_kbps = None
        return cls(target_format=target_format, channels=TRANSCRIPTION_CHANNELS, sample_rate=TRANSCRIPTION_SAMPLE_RATE, bitrate_kbps=bitrate_kbps)

    @classmethod
    def for_speech(cls, *, target_format: AudioTargetFormat) -> "AudioTarget":
        """The target generated speech is converted into when a step asks for a format its model does not write."""
        bitrate_kbps: int | None
        match target_format:
            case AudioTargetFormat.OGG:
                bitrate_kbps = SPEECH_OGG_BITRATE_KBPS
            case AudioTargetFormat.MP3:
                bitrate_kbps = SPEECH_MP3_BITRATE_KBPS
            case AudioTargetFormat.WAV | AudioTargetFormat.FLAC:
                bitrate_kbps = None
        return cls(target_format=target_format, channels=SPEECH_CHANNELS, sample_rate=SPEECH_SAMPLE_RATE, bitrate_kbps=bitrate_kbps)


@dataclass(frozen=True, config=ConfigDict(strict=True))
class ConvertedAudio:
    """The recording a converter wrote, its length, and what wrote it.

    It never crosses a process boundary: the leaf that converts writes the file to storage and hands on its URI.
    """

    data: bytes
    target: AudioTarget
    # The length of the converted sound, in seconds, measured by decoding it, whatever the source's header claimed.
    duration_seconds: Annotated[float, Field(ge=0)]
    # The backend that converted it, such as `ffmpeg`.
    converter_name: str
    # The version of the converter that made it, which a kept conversion is stamped with.
    converter_version: str


@dataclass(frozen=True, config=ConfigDict(strict=True))
class MeasuredAudio:
    """The length of a recording, measured by decoding it, and what measured it."""

    duration_seconds: Annotated[float, Field(ge=0)]
    converter_name: str
    converter_version: str


class AudioConverterProtocol(Protocol):
    """Converts one recording into a target format, and measures the length of one.

    Every failure is one of `pipelex.tools.audio_conversion.exceptions`: the recording unreadable or too large, too slow
    included, or the converter unavailable. A backend retries what its converter's answers say is worth a retry before
    raising, and the step that converts retries nothing. A backend never reads anything but the bytes it is given: a
    format that can name other files, a playlist of any kind, is refused as unreadable.
    """

    @property
    def converter_name(self) -> str:
        """The backend's name, such as `ffmpeg`."""
        ...

    async def convert_audio(self, *, data: bytes, source_format: str | None, target: AudioTarget) -> ConvertedAudio:
        """`data`, a recording of the format `source_format` when it is known, converted into `target`, with its length.

        Raises:
            AudioUnreadableByConverterError: The converter could not read the recording as audio, or it holds no sound.
            AudioTooLargeToConvertError: The recording, or what it converts into, is past the converter's size, or its
                conversion ran out of time.
            AudioConverterUnavailableError: The converter is busy or unreachable.
            AudioConverterAnswerError: The converter answered something that is not the file it was asked for.
        """
        ...

    async def measure_audio(self, *, data: bytes, source_format: str | None) -> MeasuredAudio:
        """The length of `data`, a recording of the format `source_format` when it is known, measured by decoding it.

        Raises:
            AudioUnreadableByConverterError: The converter could not read the recording as audio, or it holds no sound.
            AudioTooLargeToConvertError: The recording is past the converter's size, or its decoding ran out of time.
            AudioConverterUnavailableError: The converter is busy or unreachable.
            AudioConverterAnswerError: The converter answered something that is not a measurement.
        """
        ...
