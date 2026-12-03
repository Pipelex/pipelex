"""The recording a step reads or delivers in place of the one it was given, and where a converted recording is kept.

**Where a converted recording is kept.** A recording a model reads is converted once and kept: beside its source when
the source is in storage, at `<source key>.<target label>.<extension>`, such as `memo.m4a.ogg-1ch-16000hz-16k.ogg`, so
every step and every run that reads the same recording for a model of the same target reuses it; a source outside
storage, an http(s) URL, a local path or a data URL, has no key to stand beside, so its conversion goes under the run's
storage scope, named by the source's SHA-256, `<storage scope>/<sha256>.<source format>.<target label>.<extension>`.
The dotted names keep either out of a hosted run's files, since the platform's storage-URI parser refuses a final
segment whose stem holds a dot. Speech converted into the format a step asks for is the step's output, not a derived
object, so it is stored as any generated file is, under the run's `generated/` prefix.

**What a kept conversion carries.** The object metadata `converter-version`, `audio-target`, the target's label, and
`duration-seconds`, written with the file, create-only.
"""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from pipelex.core.stuffs.audio_content import AudioContent


class AudioOrigin(StrEnum):
    """Where the recording a step reads came from: the original, its length measured; a conversion found kept; one made now."""

    MEASURED = "measured"
    KEPT = "kept"
    MADE = "made"

    @property
    def is_conversion(self) -> bool:
        """Whether the step reads a converted recording rather than the one it was given."""
        match self:
            case AudioOrigin.KEPT | AudioOrigin.MADE:
                return True
            case AudioOrigin.MEASURED:
                return False


class AudioConversionPurpose(StrEnum):
    """Why a recording is converted: for the model that reads it, or into the format a speech step delivers."""

    MODEL_INPUT = "model_input"
    SPEECH_OUTPUT = "speech_output"


class ReadableAudio(BaseModel):
    """The recording a step reads or delivers in place of the one it was given, and what a trace says about it.

    It crosses a process boundary on a host runtime, from the leaf that converts back to the step, so it carries the
    recording's URI in its `Audio` and never its bytes.
    """

    model_config = ConfigDict(frozen=True)

    audio: AudioContent
    """The recording to read or deliver: the converted one, with its length, or the original with its measured length."""
    origin: AudioOrigin = Field(strict=False)
    source_format: str | None
    """The original's format key, such as `m4a`; None when it is unknown."""
    target_label: str | None
    """The target the recording was converted into, such as `ogg-1ch-16000hz-16k`; None when it was only measured."""
    converter_name: str | None
    """The backend that converted or measured it; None for a kept conversion, whose metadata does not name it."""
    converter_version: str | None
    """The version the kept conversion is stamped with, or of the converter that ran; None when a provider keeping no
    metadata holds the kept conversion."""
    conversion_seconds: float | None
    """How long the conversion or the measurement took; None when the conversion was kept."""


def converted_audio_key_beside(*, source_key: str, target_label: str, extension: str) -> str:
    """The key of a recording's conversion kept beside its source: `<source key>.<target label>.<extension>`."""
    return f"{source_key}.{target_label}.{extension}"


def scoped_converted_audio_key(*, storage_scope: str, source_sha256: str, source_format: str | None, target_label: str, extension: str) -> str:
    """The key of the conversion of a recording outside storage, under the run's storage scope."""
    return f"{storage_scope}/{source_sha256}.{source_format or 'audio'}.{target_label}.{extension}"
