"""What a speech generation is asked to write, and what its worker returns."""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from pipelex.language.file_formats import FileFormat
from pipelex.tools.audio_conversion.audio_converter_protocol import AudioTargetFormat
from pipelex.tools.misc.audio_file_types import audio_format_key


class SpeechOutputFormat(StrEnum):
    """The audio file formats the MTHDS standard lets a `PipeSpeechGen` ask for, its `output_format` values."""

    MP3 = "mp3"
    WAV = "wav"
    OGG_OPUS = "ogg_opus"

    @property
    def mime_type(self) -> str:
        """The media type of a file of this format, as the generated `Audio` states it."""
        match self:
            case SpeechOutputFormat.MP3:
                return "audio/mpeg"
            case SpeechOutputFormat.WAV:
                return "audio/wav"
            case SpeechOutputFormat.OGG_OPUS:
                return "audio/ogg"

    @property
    def file_format(self) -> FileFormat:
        """The MTHDS format token of a file of this format: `ogg_opus` names `ogg`, an Ogg file whatever its codec."""
        match self:
            case SpeechOutputFormat.MP3:
                return FileFormat.MP3
            case SpeechOutputFormat.WAV:
                return FileFormat.WAV
            case SpeechOutputFormat.OGG_OPUS:
                return FileFormat.OGG

    @property
    def audio_target_format(self) -> AudioTargetFormat:
        """The converter's format a file of this format is written in, when speech is converted into it."""
        match self:
            case SpeechOutputFormat.MP3:
                return AudioTargetFormat.MP3
            case SpeechOutputFormat.WAV:
                return AudioTargetFormat.WAV
            case SpeechOutputFormat.OGG_OPUS:
                return AudioTargetFormat.OGG


def is_speech_delivered_as_written(*, mime_type: str | None, delivered_format: SpeechOutputFormat | None) -> bool:
    """Whether a step delivers its model's speech as the model wrote it, read from what the model wrote.

    True when the step converts no speech (`delivered_format` None), when the model wrote the format the step delivers,
    and when the runtime cannot tell the format the model wrote, which no converter reads; otherwise the speech is
    converted into `delivered_format`, and the model's own is a derived object. The leaf that stores the speech and the
    step that converts it both decide from this, so the speech a step delivers is always stored as one of its run's
    generated files.

    Args:
        mime_type: The media type of the speech the model wrote, None when it states none.
        delivered_format: The format the step delivers when it converts its model's speech, None when it converts none.
    """
    if delivered_format is None:
        return True
    written_format = audio_format_key(mime_type=mime_type)
    return written_format is None or written_format == delivered_format.audio_target_format


class GeneratedSpeech(BaseModel):
    """The audio a speech generation worker produced, as bytes in hand, before the leaf stores it.

    The leaf stores it and returns an `Audio` that points at the stored file, so the bytes never cross a distributed
    boundary. `mime_type` is that of the file the provider wrote, which may differ from the format asked for, and
    `duration_seconds` its length when the provider says it.
    """

    model_config = ConfigDict(frozen=True)

    data: bytes = Field(min_length=1)
    mime_type: str = Field(min_length=1)
    duration_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class SpeechGenResult(BaseModel):
    """What a speech generation worker's hook returns: the speech, and the characters the provider billed for it.

    The worker base records the characters as the call's usage once the hook returns; a hook that refuses a billed
    answer records them itself before it raises, so the call is priced however it ends after the provider answered. A
    provider that reports no count is billed on the characters the worker sent, which the worker
    counts the way the provider bills them.
    """

    model_config = ConfigDict(frozen=True)

    speech: GeneratedSpeech
    billed_characters: int = Field(ge=0)
