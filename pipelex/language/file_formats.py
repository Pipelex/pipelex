"""File formats — the formats a file-valued site's file may be, and how a file's media type is judged against them.

The standard's table itself (the format tokens, the media types each names, the file class of each, which classes a site
takes, and how a media type names a format) is `mthds.protocol.file_formats`, imported rather than restated. This module
adds what pipelex judges with it (spec: `mthds/docs/spec/mthds-format.md`, "File Formats"): the file class of a site the
hints linter classified, a declared list's shape, the tokens a site's class does not take, the tokens a narrowing list
adds, and whether a file's media type is in a list of formats. The blueprints and the library's site checks call these
judgments and raise what they find; the input gate, the output check, the descriptors and the GraphSpec read the same tokens.

`file_formats` is a constraint of the file-valued class: a concept refining `Document`, `Image` or `Audio`, a structure field
holding one, or an input slot holding one may list the formats its file may be, inherited along `refines` and replaced whole
by a field's or a slot's own list, which may only narrow the list it replaces. It has no JSON Schema keyword, so it never
reaches a slot's schema: a file value may carry no `mime_type`, and a media type is compared on its type and subtype,
ignoring letter case and any parameter.

A token names a container, never a codec: `ogg` is an Ogg recording whether it holds Opus or Vorbis, and `audio/opus` and
`audio/vorbis`, which name codecs as they travel in a stream, name no format. This is narrower than the names pipelex reads as
one audio format when it identifies a recording (`pipelex.tools.misc.audio_file_types`), which maps those codec names, and
`video/ogg`, onto `audio/ogg`: that mapping serves the format checks of the models that read a recording, while this module
judges what a method's `file_formats` say, by the standard's table alone.

Pure standard knowledge: the protocol's table and the hints vocabulary only, so every layer may read it.
"""

from collections.abc import Iterable, Sequence
from typing import Any, cast

from mthds.protocol.file_formats import (
    UNKNOWN_MEDIA_TYPE,
    FileClass,
    FileFormat,
    file_class_takes_format,
    file_format_of_media_type,
    is_file_format,
)

from pipelex.language.intent_hints import HintSiteValueKind

FILE_FORMATS_KEY = "file_formats"
"""The key a site lists its file formats under, which `method.contract_fact_invalid` names as its `fact` too."""


def file_class_of_site_kind(*, site_kind: HintSiteValueKind) -> FileClass | None:
    """The file class of a site classified for hints, or `None` for a site holding no file."""
    match site_kind:
        case HintSiteValueKind.DOCUMENT_VALUED:
            return FileClass.DOCUMENT
        case HintSiteValueKind.IMAGE_VALUED:
            return FileClass.IMAGE
        case HintSiteValueKind.AUDIO_VALUED:
            return FileClass.AUDIO
        case (
            HintSiteValueKind.TEXT_VALUED
            | HintSiteValueKind.NUMBER_VALUED
            | HintSiteValueKind.DATE_VALUED
            | HintSiteValueKind.TIME_VALUED
            | HintSiteValueKind.OTHER
        ):
            return None


def is_unknown_media_type(*, media_type: str | None) -> bool:
    """Whether a media type is no usable type: none, an empty one, or `application/octet-stream`, which says only "bytes"."""
    if media_type is None:
        return True
    essence = media_type.split(";", 1)[0].strip().lower()
    return not essence or essence == UNKNOWN_MEDIA_TYPE


def media_type_is_in_formats(*, media_type: str | None, formats: Iterable[str]) -> bool:
    """Whether a file of this media type is in one of the formats: a type that names no format, or none, is in none of them."""
    found = file_format_of_media_type(media_type)
    return found is not None and found in set(formats)


def malformed_file_formats_message(*, value: Any) -> str | None:
    """Why a declared `file_formats` is not a non-empty array of distinct format tokens, or `None` when it is one."""
    tokens = ", ".join(FileFormat)
    if not isinstance(value, list) or not value:
        return f"'file_formats' must be a non-empty array of format tokens ({tokens})"
    items: list[Any] = list(cast("list[Any]", value))
    seen: set[str] = set()
    repeated: set[str] = set()
    for item in items:
        if not isinstance(item, str) or not is_file_format(item):
            shown = repr(item) if not isinstance(item, str) or len(item) <= 40 else repr(f"{item[:40]}...")
            return f"'file_formats' holds {shown}, which is not a format token ({tokens})"
        # One pass: a token met before is a duplicate, and only the duplicates are sorted for the message.
        if item in seen:
            repeated.add(item)
        seen.add(item)
    if repeated:
        duplicates = sorted(repeated)
        return f"'file_formats' names {', '.join(repr(item) for item in duplicates)} more than once: each format appears once"
    return None


def inapplicable_tokens(*, formats: Sequence[str], file_class: FileClass) -> list[str]:
    """The tokens of a list that a site of this file class does not take, in declared order."""
    return [token for token in formats if not file_class_takes_format(token, file_class)]


def inapplicable_tokens_message(*, tokens: Sequence[str], file_class: FileClass) -> str:
    """The sentence refusing tokens that a site of this file class does not take."""
    named = ", ".join(f"'{token}'" for token in tokens)
    match file_class:
        case FileClass.IMAGE:
            takes = "an image-valued site takes image formats only (png, jpeg, webp, gif, svg)"
        case FileClass.AUDIO:
            takes = "an audio-valued site takes audio formats only (mp3, wav, m4a, ogg)"
        case FileClass.DOCUMENT:
            takes = "a document-valued site takes document and image formats, never an audio format"
    return f"'file_formats' names {named}, which this site cannot hold: {takes}"


def widening_tokens(*, formats: Sequence[str], narrowed: Sequence[str] | None) -> list[str]:
    """The tokens of a list outside the list it replaces, in declared order: none when the replaced list is absent."""
    if narrowed is None:
        return []
    allowed = set(narrowed)
    return [token for token in formats if token not in allowed]


def not_a_file_site_message(*, site: str) -> str:
    """The sentence refusing `file_formats` on a site that holds no file."""
    return f"'file_formats' is allowed only on {site} whose concept is a Document, an Image or an Audio, or refines one of them"
