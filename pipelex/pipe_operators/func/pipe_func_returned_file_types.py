"""What a file a `PipeFunc`'s function returned may be, judged on its bytes and never on what the function says of it.

A function is the method author's own code, so what it returns is untrusted. A file it built is stored and handed to the
next step and to the caller, so it may only be one of a fixed list of ordinary document types: a PDF, a Word document, an
Excel workbook, a PowerPoint presentation, a CSV file, a plain text file, or a PNG, JPEG, WebP or GIF image. Anything else,
an executable, an archive, an HTML page or an SVG drawing among them, is refused. A method narrows the list further with
its output's `file_formats`, which the step checks after the function returns, as it does for every operator.

The type is read from the bytes: a signature for a PDF and the images, the parts an Office Open XML package declares for
the three Office formats, and valid UTF-8 holding no NUL byte, no HTML and no XML for text. A text file is a CSV file when
its name says so, and a plain text file otherwise. The extension of the name must then agree with the bytes.

A file holding macros is refused whatever its extension, judged on its contents: an Office package whose main part is
macro-enabled, as an `.xlsm`, `.docm` or `.pptm` is, and one that holds a VBA project or an Excel 4.0 macro sheet under
any name, an `.xlsx` among them, since Office reads a part by the type its package declares and not by its name.

The judgment reads the file from disk: an Office package is a zip whose directory is read, and of whose parts only the
declaration of their types is decompressed, within a bound, so a crafted archive cannot exhaust the host.
"""

import codecs
import re
import zipfile
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from mthds.protocol.file_formats import FileFormat

RETURNABLE_FILE_FORMATS: Final[tuple[FileFormat, ...]] = (
    FileFormat.PDF,
    FileFormat.DOCX,
    FileFormat.XLSX,
    FileFormat.PPTX,
    FileFormat.CSV,
    FileFormat.TXT,
    FileFormat.PNG,
    FileFormat.JPEG,
    FileFormat.WEBP,
    FileFormat.GIF,
)
"""The formats a function may return a file in: the platform's list of ordinary document types, which a method narrows."""

RETURNABLE_IMAGE_FORMATS: Final[tuple[FileFormat, ...]] = (FileFormat.PNG, FileFormat.JPEG, FileFormat.WEBP, FileFormat.GIF)
"""The formats an `Image` a function returns may hold."""

_TEXT_FORMATS: Final[frozenset[FileFormat]] = frozenset({FileFormat.CSV, FileFormat.TXT})

# The extensions a name may carry for each format, lowercase, with their dot.
_EXTENSIONS_BY_FORMAT: Final[dict[FileFormat, tuple[str, ...]]] = {
    FileFormat.PDF: (".pdf",),
    FileFormat.DOCX: (".docx",),
    FileFormat.XLSX: (".xlsx",),
    FileFormat.PPTX: (".pptx",),
    FileFormat.CSV: (".csv",),
    FileFormat.TXT: (".txt",),
    FileFormat.PNG: (".png",),
    FileFormat.JPEG: (".jpg", ".jpeg"),
    FileFormat.WEBP: (".webp",),
    FileFormat.GIF: (".gif",),
}

_FORMAT_DESCRIPTIONS: Final[dict[FileFormat, str]] = {
    FileFormat.PDF: "a PDF document",
    FileFormat.DOCX: "a Word document",
    FileFormat.XLSX: "an Excel workbook",
    FileFormat.PPTX: "a PowerPoint presentation",
    FileFormat.CSV: "a CSV file",
    FileFormat.TXT: "a plain text file",
    FileFormat.PNG: "a PNG image",
    FileFormat.JPEG: "a JPEG image",
    FileFormat.WEBP: "a WebP image",
    FileFormat.GIF: "a GIF image",
}

# The main part types of the three Office formats, as an Office Open XML package declares them in `[Content_Types].xml`.
_OFFICE_MAIN_PART_TYPES: Final[dict[str, FileFormat]] = {
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml": FileFormat.XLSX,
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml": FileFormat.DOCX,
    "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml": FileFormat.PPTX,
}
# What a package declaring or holding macros carries, lowercase: a macro-enabled main part, a VBA project and the data
# Word keeps beside it, and an Excel 4.0 macro sheet, international or not.
_MACRO_MARKERS: Final[tuple[str, ...]] = ("macroenabled", "vbaproject", "vbadata", "macrosheet")
_CONTENT_TYPES_PART: Final[str] = "[Content_Types].xml"
_CONTENT_TYPE_ATTRIBUTE: Final[re.Pattern[str]] = re.compile(r"""ContentType\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
# The most bytes the declaration of a package's part types may hold once decompressed. A real one holds a few kilobytes.
MAX_CONTENT_TYPES_BYTES: Final[int] = 1024 * 1024

_HEAD_NB_BYTES: Final[int] = 1024
_TEXT_CHUNK_NB_BYTES: Final[int] = 64 * 1024
_UTF8_BOM: Final[bytes] = codecs.BOM_UTF8
_ZIP_SIGNATURES: Final[tuple[bytes, ...]] = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
# The openings by which a browser takes text for an HTML page (the WHATWG MIME sniffing standard), and those of XML, an
# SVG drawing among them, each compared ignoring letter case after any leading white space.
_MARKUP_OPENINGS: Final[tuple[bytes, ...]] = (
    b"<!doctype html",
    b"<html",
    b"<head",
    b"<script",
    b"<iframe",
    b"<h1",
    b"<div",
    b"<font",
    b"<table",
    b"<a",
    b"<style",
    b"<title",
    b"<b",
    b"<body",
    b"<br",
    b"<p",
)
_MARKUP_TERMINATORS: Final[bytes] = b" >\t\n\r\f/"
_MARKUP_PREFIXES: Final[tuple[bytes, ...]] = (b"<!--", b"<?xml", b"<svg")
_LEADING_WHITE_SPACE: Final[bytes] = b" \t\n\r\f"


class ReturnedFileTypeError(Exception):
    """The bytes of a returned file are in no format a function may return, or hold macros: `reason` says which.

    Internal to the judgment: its caller turns it into the step's error, which names the field holding the file.
    """

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def describe_file_format(*, file_format: FileFormat) -> str:
    """The format in words, such as `an Excel workbook`."""
    return _FORMAT_DESCRIPTIONS.get(file_format, f"a {file_format} file")


def describe_returnable_formats(*, formats: Sequence[FileFormat] = RETURNABLE_FILE_FORMATS) -> str:
    """The formats in words, joined for a message."""
    return ", ".join(describe_file_format(file_format=file_format) for file_format in formats)


def extensions_of_format(*, file_format: FileFormat) -> tuple[str, ...]:
    """The extensions a name may carry for the format, lowercase, with their dot: the first is the one a name is given."""
    return _EXTENSIONS_BY_FORMAT.get(file_format, (f".{file_format}",))


def format_of_extension(*, extension: str) -> FileFormat | None:
    """The returnable format an extension names, in any letter case, or `None` when it names none."""
    lowercased = extension.lower()
    for file_format, extensions in _EXTENSIONS_BY_FORMAT.items():
        if lowercased in extensions:
            return file_format
    return None


def judge_returned_file_bytes(*, path: Path, is_named_csv: bool) -> FileFormat:
    """The format of the file at `path`, read from its bytes, when it is one a function may return.

    Args:
        path: The file, on this host's disk.
        is_named_csv: Whether the file's name says it is a CSV file, which is the only way to tell one from plain text.

    Returns:
        The format, one of `RETURNABLE_FILE_FORMATS`.

    Raises:
        ReturnedFileTypeError: The bytes are in no returnable format, or they hold macros.
        OSError: The file cannot be read.
    """
    with path.open("rb") as file:
        head = file.read(_HEAD_NB_BYTES)
    if head.startswith(b"%PDF-"):
        return FileFormat.PDF
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return FileFormat.PNG
    if head.startswith(b"\xff\xd8\xff"):
        return FileFormat.JPEG
    if head.startswith((b"GIF87a", b"GIF89a")):
        return FileFormat.GIF
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return FileFormat.WEBP
    if head.startswith(_ZIP_SIGNATURES):
        return _judge_office_package(path=path)
    _ensure_plain_text(path=path, head=head)
    return FileFormat.CSV if is_named_csv else FileFormat.TXT


def _judge_office_package(*, path: Path) -> FileFormat:
    """The Office format of a zip, from the types its package declares, refusing a package that holds macros.

    Raises:
        ReturnedFileTypeError: The zip is no Word, Excel or PowerPoint package, or it holds macros.
    """
    try:
        with zipfile.ZipFile(path) as archive:
            part_names = archive.namelist()
            content_types_info = next((info for info in archive.infolist() if info.filename == _CONTENT_TYPES_PART), None)
            if content_types_info is None:
                msg = "it is an archive, not a Word, Excel or PowerPoint file"
                raise ReturnedFileTypeError(msg)
            with archive.open(content_types_info) as content_types_file:
                content_types_bytes = content_types_file.read(MAX_CONTENT_TYPES_BYTES + 1)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, NotImplementedError, RuntimeError, EOFError, ValueError) as exc:
        # An encrypted part (`RuntimeError`), a compression this Python lacks (`NotImplementedError`), or a damaged zip.
        msg = f"it is an archive this host cannot read ({type(exc).__name__})"
        raise ReturnedFileTypeError(msg) from exc
    if len(content_types_bytes) > MAX_CONTENT_TYPES_BYTES:
        msg = "its declaration of part types is larger than any Office file's"
        raise ReturnedFileTypeError(msg)
    content_types = content_types_bytes.decode("utf-8", errors="replace")
    lowered_parts = [part_name.lower() for part_name in part_names]
    lowered_types = content_types.lower()
    if any(marker in lowered_types for marker in _MACRO_MARKERS) or any(
        marker in part_name for part_name in lowered_parts for marker in _MACRO_MARKERS
    ):
        msg = "it holds macros, which a returned file may not hold whatever its extension"
        raise ReturnedFileTypeError(msg)
    declared_types = {match.group(1).strip().lower() for match in _CONTENT_TYPE_ATTRIBUTE.finditer(content_types)}
    office_formats = {_OFFICE_MAIN_PART_TYPES[declared_type] for declared_type in declared_types if declared_type in _OFFICE_MAIN_PART_TYPES}
    if len(office_formats) != 1:
        msg = "it is an archive, not a Word, Excel or PowerPoint file"
        raise ReturnedFileTypeError(msg)
    return office_formats.pop()


def _ensure_plain_text(*, path: Path, head: bytes) -> None:
    """Refuse a file that is not UTF-8 text, or that holds a NUL byte, an HTML page or XML.

    Raises:
        ReturnedFileTypeError: The file is binary, in another encoding, or markup.
    """
    if _opens_as_markup(head=head):
        msg = "it is an HTML page or XML, not plain text"
        raise ReturnedFileTypeError(msg)
    decoder = codecs.getincrementaldecoder("utf-8")(errors="strict")
    with path.open("rb") as file:
        while chunk := file.read(_TEXT_CHUNK_NB_BYTES):
            if b"\x00" in chunk:
                msg = "it is a binary file of no type a function may return"
                raise ReturnedFileTypeError(msg)
            try:
                decoder.decode(chunk)
            except UnicodeDecodeError as exc:
                msg = "it is a binary file, or text in another encoding than UTF-8, of no type a function may return"
                raise ReturnedFileTypeError(msg) from exc
    try:
        decoder.decode(b"", final=True)
    except UnicodeDecodeError as exc:
        msg = "it is text cut in the middle of a UTF-8 character"
        raise ReturnedFileTypeError(msg) from exc


def _opens_as_markup(*, head: bytes) -> bool:
    """Whether text opens as an HTML page or XML would, ignoring letter case, a byte order mark and leading white space."""
    opening = head.removeprefix(_UTF8_BOM).lstrip(_LEADING_WHITE_SPACE).lower()
    if opening.startswith(_MARKUP_PREFIXES):
        return True
    for markup_opening in _MARKUP_OPENINGS:
        if opening.startswith(markup_opening):
            following = opening[len(markup_opening) : len(markup_opening) + 1]
            if following and following in _MARKUP_TERMINATORS:
                return True
    return False
