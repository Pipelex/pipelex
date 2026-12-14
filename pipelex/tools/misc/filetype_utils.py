import base64
import binascii
import mimetypes
import re
from collections.abc import Collection
from pathlib import Path
from typing import Final

import filetype
from pydantic import BaseModel

from pipelex.tools.misc.audio_file_types import (
    AUDIO_EXTENSION_BY_MIME_TYPE,
    AUDIO_MIME_TYPE_ALIASES,
    AUDIO_MIME_TYPE_BY_EXTENSION,
    canonical_audio_mime_type,
    sniff_audio_mime_type,
)
from pipelex.tools.misc.exceptions import DeclaredMediaTypeError, FileTypeError
from pipelex.tools.uri.data_url import is_data_url, parse_data_url

# Constant for unknown/undetectable file types
UNKNOWN_FILE_TYPE = "unknown"

# Deterministic overrides for common/ambiguous MIME types
_MIME_OVERRIDES: Final[dict[str, str]] = {
    "image/jpeg": "jpeg",
    "image/jpg": "jpeg",
    "text/plain": "txt",
    "application/json": "json",
    # Every audio format under its one extension, whichever of its names it is given by, a video container's name aside,
    # which stays the video's (`audio_file_types`).
    **AUDIO_EXTENSION_BY_MIME_TYPE,
    **{
        alias: AUDIO_EXTENSION_BY_MIME_TYPE[canonical]
        for alias, canonical in AUDIO_MIME_TYPE_ALIASES.items()
        if alias.startswith("audio/") and canonical in AUDIO_EXTENSION_BY_MIME_TYPE
    },
}

# The Office Open XML types, named here because neither Python's built-in table nor a slim server image's `mime.types`
# is sure to know them, and an object stored with no content type is served as `binary/octet-stream`.
OFFICE_MIME_TYPES_BY_EXTENSION: Final[dict[str, str]] = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}

# The types the built-in table of one Python this package supports lacks and a later one knows, named here so that every
# Python answers the same, and the runtime never disagrees on a type with a host running another Python, such as the
# hosted platform, which types an upload from its name with `mime_type_of_file_name`: Markdown entered the table in
# Python 3.12, YAML and the OpenDocument formats in 3.14. The types are the ones those tables give.
_MIME_TYPES_LATER_PYTHONS_KNOW: Final[dict[str, str]] = {
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".yaml": "application/yaml",
    ".yml": "application/yaml",
    ".odt": "application/vnd.oasis.opendocument.text",
    ".ods": "application/vnd.oasis.opendocument.spreadsheet",
    ".odp": "application/vnd.oasis.opendocument.presentation",
}

# A table of our own: a `MimeTypes` instance starts from Python's built-in table, never from the host's `mime.types`
# files or registry, which only the module-level functions of `mimetypes` read, and it gets the types added here.
_MIME_DB: Final[mimetypes.MimeTypes] = mimetypes.MimeTypes()
_MIME_DB.add_type("application/json", ".json", strict=True)
for office_extension, office_mime_type in OFFICE_MIME_TYPES_BY_EXTENSION.items():
    _MIME_DB.add_type(office_mime_type, office_extension, strict=True)
for later_python_extension, later_python_mime_type in _MIME_TYPES_LATER_PYTHONS_KNOW.items():
    _MIME_DB.add_type(later_python_mime_type, later_python_extension, strict=True)
for audio_extension, audio_mime_type in AUDIO_MIME_TYPE_BY_EXTENSION.items():
    _MIME_DB.add_type(audio_mime_type, audio_extension, strict=True)

# The extensions that name a format, beside the ones the sniffer (`filetype`) knows. They are listed here and never read
# from Python's type table, which a new Python may add to: Python 3.14 added `.php`, which names the script a server runs
# and says nothing of the file that script serves.
_KNOWN_EXTENSIONS: Final[frozenset[str]] = frozenset(
    {
        *OFFICE_MIME_TYPES_BY_EXTENSION,
        *_MIME_TYPES_LATER_PYTHONS_KNOW,
        *AUDIO_MIME_TYPE_BY_EXTENSION,
        # Office and OpenDocument variants, and other documents
        *(".xlsm", ".xlsb", ".xltx", ".xltm", ".xlam", ".xla", ".xlb", ".xlt", ".xlm", ".xlw"),
        *(".docm", ".dot", ".dotx", ".dotm", ".wiz", ".pptm", ".pot", ".potx", ".potm", ".ppa", ".pps", ".ppsx", ".ppsm", ".ppam", ".pwz"),
        *(".sldx", ".sldm", ".thmx", ".ott", ".ots", ".otp", ".odg", ".otg", ".odf", ".odb", ".odm", ".oda"),
        *(".vsd", ".vsdx", ".vsdm", ".msg", ".pub", ".mpp", ".mif", ".numbers", ".pages", ".key", ".fdf", ".xfdf", ".ai", ".eps", ".dvi"),
        # Text, markup and mail
        *(".txt", ".csv", ".tsv", ".rst", ".rtx", ".etx", ".srt", ".vtt", ".htm", ".html", ".css", ".sgm", ".sgml", ".eml", ".mht", ".mhtml", ".nws"),
        *(".latex", ".tex", ".texi", ".texinfo", ".man", ".me", ".ms", ".roff", ".t", ".tr", ".vcf"),
        # Data
        *(".json", ".xml", ".xsl", ".xul", ".wsdl", ".xpdl", ".rdf", ".n3", ".nq", ".nt", ".trig", ".webmanifest"),
        *(".parquet", ".feather", ".arrow", ".avro", ".orc", ".cdf", ".nc", ".h5", ".hdf", ".p12", ".p7c", ".pfx"),
        # Code and binaries
        *(".c", ".h", ".js", ".mjs", ".py", ".pyc", ".pyo", ".pl", ".tcl", ".sh", ".csh", ".ksh", ".bat", ".src"),
        *(".a", ".bin", ".dll", ".o", ".obj", ".so", ".apk"),
        # Archives
        *(".bcpio", ".cpio", ".sv4cpio", ".sv4crc", ".gtar", ".shar", ".ustar", ".taz", ".tbz2", ".tgz", ".txz", ".tz"),
        # Images and 3D models
        *(".jpe", ".jpeg", ".jfif", ".jif", ".mpo", ".tiff", ".tfx", ".heif", ".heics", ".hif", ".jp2", ".jpm", ".svg", ".svgz", ".emf", ".wmf"),
        *(".dng", ".nef", ".nrw", ".arw", ".sr2", ".srw", ".cr3", ".pef", ".orf", ".rw2", ".fits", ".g3", ".t38", ".glb", ".gltf", ".stl"),
        *(".ief", ".pbm", ".pct", ".pgm", ".pic", ".pict", ".pnm", ".ppm", ".ras", ".rgb", ".xbm", ".xpm", ".xwd"),
        # Audio and video
        *(".3g2", ".3gpp", ".3gpp2", ".adts", ".aifc", ".ass", ".au", ".loas", ".m3u", ".m3u8", ".m4b", ".m4r", ".mid", ".mka", ".mp2", ".oga"),
        *(".ogx", ".ra", ".ram", ".snd", ".spx"),
        *(".f4v", ".m1v", ".m2ts", ".mk3d", ".movie", ".mpa", ".mpe", ".mpeg", ".mts", ".ogv", ".qt", ".vob"),
    }
)


class FileType(BaseModel):
    extension: str
    mime: str


def detect_file_type_from_path(path: Path) -> FileType:
    """Detect the file type of a file at a given path.

    Args:
        path: The path to the file to detect the type of.

    Returns:
        A FileType object containing the file extension and MIME type of the file.

    Raises:
        FileTypeError: If the file type cannot be identified.

    """
    kind = filetype.guess(path)  # pyright: ignore[reportUnknownMemberType]
    if kind is None:
        msg = f"Could not identify file type of '{path!s}'"
        raise FileTypeError(msg)
    extension = f"{kind.extension}"
    mime = f"{kind.mime}"
    return FileType(extension=extension, mime=mime)


def detect_file_type_from_bytes(raw_bytes: bytes) -> FileType:
    """Detect the file type of a given bytes object.

    Args:
        raw_bytes: The bytes object to detect the type of.

    Returns:
        A FileType object containing the file extension and MIME type of the file.

    Raises:
        FileTypeError: If the file type cannot be identified.

    """
    kind = filetype.guess(raw_bytes)  # pyright: ignore[reportUnknownMemberType]
    if kind is None:
        # The message names the size, never the bytes: they are a caller's or a provider's content.
        msg = f"Could not identify the file type of the given {len(raw_bytes)} bytes"
        raise FileTypeError(msg)
    extension = f"{kind.extension}"
    mime = f"{kind.mime}"
    return FileType(extension=extension, mime=mime)


def detect_file_type_from_base64(base64_data: str | bytes) -> FileType:
    """Detect the file type of a given Base-64-encoded string.

    Args:
        base64_data: The base64-encoded bytes or string to detect the type of.

    Returns:
        A FileType object containing the file extension and MIME type of the file.

    Raises:
        FileTypeError: If the file type cannot be identified.

    """
    # Normalise to bytes holding only the Base-64 alphabet
    if isinstance(base64_data, bytes):
        base64_bytes = base64_data
    else:  # str  →  handle optional data-URL header, read by the one data URL parser
        possible_data_url = base64_data.lstrip()
        if is_data_url(uri=possible_data_url) and "," in possible_data_url:
            base64_data = parse_data_url(uri=possible_data_url).payload
        try:
            base64_bytes = base64_data.encode("ascii")  # Base-64 is pure ASCII
        except UnicodeEncodeError as exc:
            # The encoder's own message quotes the character, which is the payload's: only the length is said.
            msg = f"Could not identify file type of given bytes because input is not valid base64 ({len(base64_data)} characters): it is not ASCII"
            raise FileTypeError(msg) from exc

    try:
        raw = base64.b64decode(base64_bytes, validate=True)
    except binascii.Error as exc:  # malformed Base-64
        # The input's length and never its content: this message reaches error logs, and the content is a payload.
        msg = f"Could not identify file type of given bytes because input is not valid base64 ({len(base64_bytes)} bytes): {exc}"
        raise FileTypeError(msg) from exc

    return detect_file_type_from_bytes(raw_bytes=raw)


def mime_type_of_file_name(*, file_name: str) -> str | None:
    """The MIME type a file's name implies by its extension, or None when the extension is not known.

    Read from this module's own table, which names the Office Open XML types, so an `.xlsx`, `.docx` or `.pptx` file is
    stored under its type whatever the host's `mimetypes` table holds, and never from the host's own files. It also
    names the types only a later Python's table knows, such as `text/markdown` for `.md`, so the answer is the same on
    every Python this package supports.

    Args:
        file_name: The file's name, or a path or storage key ending in it.

    Returns:
        The MIME type, such as `application/vnd.openxmlformats-officedocument.wordprocessingml.document` for a `.docx`
        file, or None when the extension is absent or unknown.
    """
    return _MIME_DB.guess_type(file_name, strict=False)[0]


def is_known_file_extension(*, extension: str) -> bool:
    """Whether a name's suffix is the extension of a format, rather than a part of the name such as the `.v2` of `budget.v2`.

    The answer is the same on every Python, and it is not `mime_type_of_file_name`'s: an `.xlsm` or a `.parquet` is an
    extension although it has no type here, and the `.php` of an address is none although a later Python types it.

    Args:
        extension: The suffix with its dot, in any letter case.
    """
    lowercased = extension.lower()
    return lowercased in _KNOWN_EXTENSIONS or filetype.get_type(ext=lowercased.removeprefix(".")) is not None  # pyright: ignore[reportUnknownMemberType]


def mime_type_to_extension(mime_type: str) -> str:
    """Convert MIME type to file extension using the mimetypes database.

    Args:
        mime_type: The MIME type string (e.g., "application/pdf", "image/png").
            May include parameters (e.g., "text/plain; charset=utf-8").

    Returns:
        The file extension without leading dot (e.g., "pdf", "png").
        Returns UNKNOWN_FILE_TYPE if the MIME type is not recognized.

    Examples:
        >>> mime_type_to_extension("application/pdf")
        "pdf"
        >>> mime_type_to_extension("image/png")
        "png"
        >>> mime_type_to_extension("image/jpeg")
        "jpeg"
        >>> mime_type_to_extension("application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        "docx"
    """
    # Strip parameters (e.g., "text/plain; charset=utf-8" -> "text/plain")
    base = mime_type.split(";", 1)[0].strip().lower()
    if not base:
        return UNKNOWN_FILE_TYPE

    # Check explicit overrides first
    if base in _MIME_OVERRIDES:
        return _MIME_OVERRIDES[base]

    # Use mimetypes database (try strict first, then non-strict)
    ext = _MIME_DB.guess_extension(base, strict=True) or _MIME_DB.guess_extension(base, strict=False)
    if not ext:
        return UNKNOWN_FILE_TYPE

    # Normalize jpeg variants
    ext = ext.lower()
    if base == "image/jpeg" and ext in {".jpe", ".jpeg"}:
        return "jpeg"

    # Remove leading dot
    return ext.removeprefix(".")


#####################################################################################################
# Identifying a file input's format, and the format keys the format checks compare
#####################################################################################################

# How many leading bytes identify a file: exactly what `filetype` reads, so a head read of this
# size identifies a stored file as well as loading all of it would.
FILE_HEAD_NB_BYTES: Final[int] = 8192

# The types that say only "bytes": a file with one of them, or with none, has no known format. The standard's own is
# `application/octet-stream`; S3 answers `binary/octet-stream` for an object stored with no type, which a presigned
# address serves as its `Content-Type`, so it says no more.
NO_TYPE_MEDIA_TYPES: Final[frozenset[str]] = frozenset({"application/octet-stream", "binary/octet-stream"})

# A zip container the sniffer recognised without recognising what it contains, and the types that
# name a more precise zip-based format. An Office Open XML or OpenDocument file is a zip, and
# `filetype` names it only when its identifying entry sits among the first few, so a bare zip says
# only that the file is some zip: a declared zip-based type, or the file's name, says which.
ZIP_MIME_TYPE: Final[str] = "application/zip"
_ZIP_BASED_DOCUMENT_MIME_PREFIXES: Final[tuple[str, ...]] = (
    "application/vnd.openxmlformats-officedocument.",
    "application/vnd.oasis.opendocument.",
)

# The family every image type belongs to, which is how models declare that they read images.
IMAGE_FORMAT_KEY: Final[str] = "image"

# The one format page views can be drawn from.
PDF_FORMAT_KEY: Final[str] = "pdf"

_FORMAT_KEY_DESCRIPTIONS: Final[dict[str, str]] = {
    "pdf": "a PDF document",
    "docx": "a Word document",
    "doc": "a Word 97-2003 document",
    "pptx": "a PowerPoint presentation",
    "ppt": "a PowerPoint 97-2003 presentation",
    "xlsx": "an Excel workbook",
    "xls": "an Excel 97-2003 workbook",
    "html": "an HTML page",
    "md": "a Markdown file",
    "csv": "a CSV file",
    "txt": "a plain-text file",
    "vtt": "a WebVTT caption file",
    "eml": "an email message",
    IMAGE_FORMAT_KEY: "an image",
    "wav": "a WAV recording",
    "mp3": "an MP3 recording",
    "flac": "a FLAC recording",
    "ogg": "an Ogg recording",
    "m4a": "an M4A recording",
    "aac": "an AAC recording",
    "aiff": "an AIFF recording",
    "caf": "a Core Audio recording",
    "webm": "a WebM recording",
    "mka": "a Matroska recording",
    "wma": "a WMA recording",
    "3gp": "a 3GP recording",
    "3g2": "a 3GPP2 recording",
    "amr": "an AMR recording",
}


# How a list of readable formats names each key, in the order it lists them: `PDF and images`.
_FORMAT_KEY_LIST_NAMES: Final[dict[str, str]] = {
    "pdf": "PDF",
    "docx": "Word (.docx)",
    "doc": "Word 97-2003 (.doc)",
    "pptx": "PowerPoint (.pptx)",
    "ppt": "PowerPoint 97-2003 (.ppt)",
    "xlsx": "Excel (.xlsx)",
    "xls": "Excel 97-2003 (.xls)",
    "html": "HTML",
    "md": "Markdown (.md)",
    "csv": "CSV (.csv)",
    "txt": "plain text (.txt)",
    "vtt": "WebVTT (.vtt)",
    "eml": "email (.eml)",
    IMAGE_FORMAT_KEY: "images",
    "web_page": "web pages",
    "wav": "WAV",
    "mp3": "MP3",
    "flac": "FLAC",
    "ogg": "Ogg",
    "m4a": "M4A",
    "aac": "AAC",
    "aiff": "AIFF",
    "caf": "CAF",
    "webm": "WebM",
    "mka": "Matroska (.mka)",
    "wma": "WMA",
    "3gp": "3GP",
    "3g2": "3GPP2",
    "amr": "AMR",
}


def base_mime_type(*, mime_type: str) -> str:
    """The MIME type without its parameters, lowercased: `Text/Plain; charset=utf-8` → `text/plain`."""
    return mime_type.split(";", 1)[0].strip().lower()


# An RFC 9110 token. The class is ASCII, so no other script's letters match.
_MEDIA_TYPE_TOKEN: Final[str] = r"[!#$%&'*+.^_`|~0-9A-Za-z-]+"

# A bare media type: two tokens joined by a slash.
_BARE_MEDIA_TYPE: Final[re.Pattern[str]] = re.compile(rf"{_MEDIA_TYPE_TOKEN}/{_MEDIA_TYPE_TOKEN}")

# The ASCII whitespace stripped around a declared media type.
_ASCII_WHITESPACE: Final[str] = "\t\n\f\r "


def _holds_control_character(*, text: str) -> bool:
    return any(ord(character) < 0x20 or ord(character) == 0x7F for character in text)


def is_single_media_type(*, media_type: str) -> bool:
    """Whether `media_type` is one media type: a bare `type/subtype`, optionally followed by `;` parameters.

    The same rule `declared_media_type` reads a declaration by, applied to the value whole: no comma and no control
    character anywhere, ASCII whitespace around the value included, so no reader of the type, a browser included, can
    read a second type out of it, and a `type/subtype` of two tokens before the first `;`. Parameters are not parsed
    further, as a browser skips one it cannot parse, so a quoted `boundary="a;b"` passes. `text/html; charset=utf-8` is
    one; `application/pdf;,text/plain` and `image/png,image/webp` are not.
    """
    if _holds_control_character(text=media_type):
        return False
    try:
        return declared_media_type(media_type=media_type) is not None
    except DeclaredMediaTypeError:
        return False


def declared_media_type(*, media_type: str | None) -> str | None:
    """A declared media type reduced to its bare `type/subtype`, lowercased, its parameters dropped.

    The one reading of a type a caller declares for a file, whether a data URL's header declares it or a content's
    `mime_type` field: `text/plain;charset=utf-8` is `text/plain`, `Image/PNG` is `image/png`. Nothing downstream reads
    a file's parameters, so they are dropped unread rather than kept: like a browser's reading of a type, which skips a
    parameter it cannot parse, a parameter that is not `name=value`, such as `name=annual report.pdf`, does not refuse
    the declaration. Only the comma and control-character check covers them, since a comma would end a type. The
    storage gate, `is_single_media_type`, reads a type by the same rule.

    Args:
        media_type: The declared type, `None` when nothing was declared.

    Returns:
        The bare type, or `None` when nothing was declared or the declaration is blank.

    Raises:
        DeclaredMediaTypeError: The declaration holds a comma or a control character, or its part before the first `;`
            is not a `type/subtype` of two tokens.
    """
    if media_type is None:
        return None
    stripped = media_type.strip(_ASCII_WHITESPACE)
    if not stripped:
        return None
    if "," in stripped or _holds_control_character(text=stripped):
        msg = "The declared media type is not one media type: it holds a comma or a control character"
        raise DeclaredMediaTypeError(msg)
    bare_type = stripped.split(";", 1)[0].strip(_ASCII_WHITESPACE)
    if _BARE_MEDIA_TYPE.fullmatch(bare_type) is None:
        msg = "The declared media type is not one media type: it must be <type>/<subtype>, optionally followed by ;parameters"
        raise DeclaredMediaTypeError(msg)
    return bare_type.lower()


def reported_media_type(*, media_type: str | None) -> str | None:
    """A type something outside the runtime reported for a file, as its bare `type/subtype`, `None` when it is not one.

    For the types a provider's answer or a fetched response's `Content-Type` gives, which the runtime takes as they come
    rather than refuses: `image/png;charset=binary` is `image/png`, and a type that is not one media type, such as the
    `image/png, image/png` of a repeated header or a bare `image/`, reads as no type reported, so the file is typed by
    what else is known about it rather than stored under that text.
    """
    try:
        return declared_media_type(media_type=media_type)
    except DeclaredMediaTypeError:
        return None


def is_unknown_media_type(*, media_type: str | None) -> bool:
    """Whether a media type is no usable type: none, an empty one, or one that says only "bytes" (`NO_TYPE_MEDIA_TYPES`).

    The one reading of "no type" for every judgment of a file's format: a fetched response's `Content-Type`, a data URL's
    header, a value's declaration and a stored object's recorded type alike, letter case and parameters ignored.
    """
    if media_type is None:
        return True
    essence = base_mime_type(mime_type=media_type)
    return not essence or essence in NO_TYPE_MEDIA_TYPES


def format_key_from_mime_type(*, mime_type: str | None) -> str | None:
    """The format key a file of this MIME type has, which is what every format check compares.

    Every `image/*` type is the `image` family, the key models declare to say they read images. Any
    other identified type is its extension (`pdf`, `docx`, `pptx`, `xlsx`, `doc`, `html`, `md`…). No
    type, a type that says only "bytes" (`NO_TYPE_MEDIA_TYPES`), and a type the MIME database does not know have no
    key: the format is unknown, and a check leaves an unknown format to the provider.
    """
    if mime_type is None:
        return None
    base = base_mime_type(mime_type=mime_type)
    if not base or base in NO_TYPE_MEDIA_TYPES:
        return None
    if base.startswith("image/"):
        return IMAGE_FORMAT_KEY
    extension = mime_type_to_extension(base)
    if extension == UNKNOWN_FILE_TYPE:
        return None
    return extension


def describe_format_key(*, format_key: str) -> str:
    """A format key in plain words, for a message: `docx` → `a Word document`, `json` → `a .json file`.

    The words carry no type: a message adds the extension or the MIME type that tells two keys apart.
    """
    if description := _FORMAT_KEY_DESCRIPTIONS.get(format_key):
        return description
    return f"a .{format_key} file"


def describe_file_format(*, format_key: str, mime_type: str | None) -> str:
    """A file's format in plain words with the type that tells it apart: `a Word document (.docx)`.

    An image is told apart by its MIME type, since every image shares the `image` key:
    `an image (image/png)`.
    """
    description = _FORMAT_KEY_DESCRIPTIONS.get(format_key)
    if description is None:
        # `a .json file` already names its extension.
        return describe_format_key(format_key=format_key)
    if format_key == IMAGE_FORMAT_KEY:
        return f"{description} ({mime_type})" if mime_type else description
    return f"{description} (.{format_key})"


def describe_format_keys(*, format_keys: Collection[str]) -> str:
    """A set of readable formats in plain words, in a stable order: `PDF, Word (.docx) and images`."""
    known_keys = [format_key for format_key in _FORMAT_KEY_LIST_NAMES if format_key in format_keys]
    other_keys = sorted(set(format_keys) - set(_FORMAT_KEY_LIST_NAMES))
    names = [_FORMAT_KEY_LIST_NAMES[format_key] for format_key in known_keys] + [f".{format_key}" for format_key in other_keys]
    if not names:
        return "no file format"
    if len(names) == 1:
        return names[0]
    return f"{', '.join(names[:-1])} and {names[-1]}"


def guess_file_type_from_bytes(*, raw_bytes: bytes) -> FileType | None:
    """The type the leading bytes identify, or `None` when they identify none.

    Unlike `detect_file_type_from_bytes`, which raises, this is the form for a caller that has a
    fallback: text formats (plain text, Markdown, CSV, JSON, HTML) carry no signature to sniff.
    """
    if not raw_bytes:
        return None
    kind = filetype.guess(raw_bytes[:FILE_HEAD_NB_BYTES])  # pyright: ignore[reportUnknownMemberType]
    if kind is None:
        return None
    return FileType(extension=f"{kind.extension}", mime=f"{kind.mime}")


def is_bare_zip(*, head: bytes) -> bool:
    """Whether the leading bytes identify a zip archive and nothing narrower, a container whose format they leave open."""
    sniffed = guess_file_type_from_bytes(raw_bytes=head)
    return sniffed is not None and sniffed.mime == ZIP_MIME_TYPE


def identify_mime_type(*, head: bytes | None, declared_mime_type: str | None, file_name: str | None) -> str | None:
    """The MIME type that describes a file, from its leading bytes, what the caller declared and its name.

    The bytes are the truth: when they identify a type, it replaces any declared one, so a
    `data:image/png` URL holding a PDF is a PDF. When they identify none, which is the case for text
    formats, the declared type stands. No head (a file that was not read) keeps the declared type.

    A sniffed bare zip is the one identification that does not settle the format: it may be an
    Office file whose identifying entry came late. An Office or OpenDocument type says which, whether
    it is declared or given by the file's name, and it wins over a bare zip from either source, so a
    `report.docx` declared `application/zip` is a Word file. A bare zip, declared or named, is a zip.
    Otherwise the format is unknown rather than a zip, so no check refuses a valid Office file for
    the order of its entries.

    A declared or named type it returns is its base type, its parameters dropped (`base_mime_type`): this function does
    not validate a declaration, which the input boundary does first (`declared_media_type`), but it never hands back a
    type with parameters.

    Args:
        head: The file's leading bytes, `None` when it was not read.
        declared_mime_type: The type the caller declared, if any.
        file_name: The file's name or the last segment of its path, if it has one.

    Returns:
        The MIME type, `None` when the format is unknown.
    """
    sniffed = guess_file_type_from_bytes(raw_bytes=head) if head else None
    if sniffed is None:
        if declared_mime_type is None:
            return None
        return base_mime_type(mime_type=declared_mime_type) or None
    if sniffed.mime != ZIP_MIME_TYPE:
        return sniffed.mime
    named_mime_type = _MIME_DB.guess_type(file_name, strict=True)[0] if file_name else None
    candidate_mime_types = [base_mime_type(mime_type=mime_type) for mime_type in (declared_mime_type, named_mime_type) if mime_type is not None]
    for candidate_mime_type in candidate_mime_types:
        if candidate_mime_type.startswith(_ZIP_BASED_DOCUMENT_MIME_PREFIXES):
            return candidate_mime_type
    for candidate_mime_type in candidate_mime_types:
        if candidate_mime_type == ZIP_MIME_TYPE:
            return candidate_mime_type
    return None


def identify_audio_mime_type(*, head: bytes | None, declared_mime_type: str | None, file_name: str | None) -> str | None:
    """The MIME type that describes a file given as an `Audio`, under its format's canonical name.

    The audio sniffer reads the container first (`audio_file_types.sniff_audio_mime_type`), since `filetype` takes an
    audio-only WebM, a WMA file or a fragmented MP4 for a video and does not recognise CAF. When it recognises nothing,
    the type comes from `identify_mime_type`, the bytes again before the declared type. Either way an audio format is
    named by its canonical name, and a video container's name by its audio twin's, since the input says the file is a
    recording: `audio/x-wav` is `audio/wav`, `video/webm` is `audio/webm`. A type that is no audio format, a PDF's,
    is returned as it is, for the input normalizer to refuse when the bytes identified it.

    Args:
        head: The file's leading bytes, `None` when it was not read.
        declared_mime_type: The type the caller declared, if any.
        file_name: The file's name or the last segment of its path, if it has one.

    Returns:
        The MIME type, `None` when the format is unknown.
    """
    if head:
        sniffed = sniff_audio_mime_type(head=head[:FILE_HEAD_NB_BYTES])
        if sniffed is not None:
            return sniffed
    mime_type = identify_mime_type(head=head, declared_mime_type=declared_mime_type, file_name=file_name)
    if mime_type is None:
        return None
    return canonical_audio_mime_type(mime_type=mime_type)
