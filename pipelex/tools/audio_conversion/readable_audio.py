"""The recording a step reads or delivers in place of the one it was given, and where a converted recording is kept.

**Where a converted recording is kept.** A recording a model reads is converted once and kept: beside its source when
the source is in storage whose provider keeps metadata and writes create-only, at
`<source stem>--<source extension>--<target label>.<extension>` in the source's own directory, such as `memo--m4a--ogg-1ch-16000hz-16k.ogg`
beside `memo.m4a`, so every step and every run that reads the same recording for a model of the same target reuses it; a
source outside storage, an http(s) URL, a local path or a data URL, has no key to stand beside, and a provider that
cannot vouch for an object beside it offers none to trust, so its conversion goes under the run's storage scope, named
by the source's SHA-256, `<storage scope>/<sha256>--<source format>--<target label>.<extension>`.

**Why the names take that shape.** A kept conversion is an address a model reads, so it obeys the storage-URI grammar
the hosted plane's readers hold every `pipelex-storage://` key to: every path segment and every filename stem within
`[A-Za-z0-9_-]`, so `.` and `..` are unrepresentable, and one alphanumeric extension. The source's extension therefore
moves into the stem, joined by `--`, which no target label holds, so two sources differing only by extension keep
apart. A source whose filename is not a path-safe stem and one alphanumeric extension, which no hosted key is, has its
conversion named by the SHA-256 of that filename instead, still beside it and still the same at every run. A
conversion beside a source is therefore a readable file of the source's directory, as any other object there is.

Speech converted into the format a step asks for is the step's output, not a derived object, so it is stored as any
generated file is, under the run's `generated/` prefix; the model's own speech it was converted from is the derived
object, kept under the run's storage scope as `<sha256>--speech.<extension>`.

**What a kept conversion carries.** The object metadata `converter-version`, `audio-target`, the target's label,
`duration-seconds` and `source-sha256`, the SHA-256 of the recording it was converted from, written with the file,
create-only. A conversion beside a source is named by the source's key alone, so the source's SHA-256 is what tells
the conversion of a recording replaced at that key from the conversion of the one that replaced it.
"""

import hashlib
import re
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


# What joins the parts of a kept conversion's stem. No target label holds it, its parts being joined by single hyphens.
_CONVERTED_AUDIO_KEY_JOINER = "--"
# The storage-URI grammar a kept conversion's filename obeys: a path-safe stem and one alphanumeric extension.
_PATH_SAFE_STEM = re.compile(r"[A-Za-z0-9_-]+")
_ALPHANUMERIC_EXTENSION = re.compile(r"[A-Za-z0-9]+")
_UNKNOWN_SOURCE_FORMAT = "audio"


def converted_audio_key_beside(*, source_key: str, target_label: str, extension: str) -> str:
    """The key of a recording's conversion kept beside its source, in the source's directory.

    `<source stem>--<source extension>--<target label>.<extension>`: `org/assets/memo.m4a` converted to
    `ogg-1ch-16000hz-16k` is kept at `org/assets/memo--m4a--ogg-1ch-16000hz-16k.ogg`. A source filename that is not a
    path-safe stem and one alphanumeric extension is replaced in the stem by its SHA-256, so the key still obeys the
    storage-URI grammar and is still the same for the same source.
    """
    directory, slash, source_filename = source_key.rpartition("/")
    source_stem, dot, source_extension = source_filename.rpartition(".")
    stem_head: str
    if dot and _PATH_SAFE_STEM.fullmatch(source_stem) and _ALPHANUMERIC_EXTENSION.fullmatch(source_extension):
        stem_head = f"{source_stem}{_CONVERTED_AUDIO_KEY_JOINER}{source_extension}"
    else:
        stem_head = hashlib.sha256(source_filename.encode()).hexdigest()
    return f"{directory}{slash}{stem_head}{_CONVERTED_AUDIO_KEY_JOINER}{target_label}.{extension}"


def scoped_converted_audio_key(*, storage_scope: str, source_sha256: str, source_format: str | None, target_label: str, extension: str) -> str:
    """The key of the conversion of a recording outside storage, under the run's storage scope.

    `<storage scope>/<sha256>--<source format>--<target label>.<extension>`, the format being `audio` when it is unknown
    or not alphanumeric, so the key obeys the storage-URI grammar.
    """
    format_part = source_format if source_format and _ALPHANUMERIC_EXTENSION.fullmatch(source_format) else _UNKNOWN_SOURCE_FORMAT
    return f"{storage_scope}/{source_sha256}{_CONVERTED_AUDIO_KEY_JOINER}{format_part}{_CONVERTED_AUDIO_KEY_JOINER}{target_label}.{extension}"
