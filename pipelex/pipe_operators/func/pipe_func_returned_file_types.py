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
any name, an `.xlsx` among them, since Office reads a part by the type its package declares and not by its name. So is
a package that could bring macros in another way: one embedding another file, an OLE object or an ActiveX control, and
one attaching a template.

The judgment reads the bytes the caller read once and then stores: an Office package is a zip whose directory is read
only once its size is known to be that of an Office file's, whose part names must be distinct, and of whose parts only the
declaration of their types and their relationships are decompressed, stored or deflated and within a bound, and parsed
as XML, each part and declaration once, so a crafted archive can neither exhaust the host nor show the judgment another
declaration than the one Office reads.
"""

import codecs
import io
import re
import zipfile
import zlib
from collections.abc import Sequence
from typing import Final, NamedTuple
from xml.parsers import expat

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
# What a package embedding another file, an OLE object or an ActiveX control carries, lowercase, in a declared type or
# in a part's name: any of them can hold macros the package's own declarations do not show.
_EMBEDDING_MARKERS: Final[tuple[str, ...]] = ("oleobject", "activex")
_EMBEDDING_PART_MARKERS: Final[tuple[str, ...]] = ("/embeddings/", "activex")
_RELATIONSHIPS_SUFFIX: Final[str] = ".rels"
_ATTACHED_TEMPLATE_TYPE_SUFFIX: Final[str] = "/attachedtemplate"
_CONTENT_TYPES_PART: Final[str] = "[Content_Types].xml"
_NAMESPACE_SEPARATOR: Final[str] = " "
# The most bytes one of the package's parts that are read, the declaration of its part types and its relationships, may
# hold once decompressed. A real one holds a few kilobytes.
MAX_PACKAGE_XML_PART_BYTES: Final[int] = 1024 * 1024
# The most bytes all the parts that are read may hold together once decompressed, so a package of many relationship
# parts cannot make the host decompress more than this.
MAX_PACKAGE_XML_TOTAL_BYTES: Final[int] = 8 * 1024 * 1024
# The most entries, and bytes, the directory of a package's parts may hold. A large workbook holds a few hundred parts.
MAX_PACKAGE_PARTS: Final[int] = 10_000
MAX_CENTRAL_DIRECTORY_BYTES: Final[int] = 4 * 1024 * 1024
_END_OF_DIRECTORY_SIGNATURE: Final[bytes] = b"PK\x05\x06"
_END_OF_DIRECTORY_NB_BYTES: Final[int] = 22
# The record may be followed by a comment of up to 65,535 bytes.
_END_OF_DIRECTORY_SEARCH_NB_BYTES: Final[int] = _END_OF_DIRECTORY_NB_BYTES + 0xFFFF
_ZIP64_LOCATOR_SIGNATURE: Final[bytes] = b"PK\x06\x07"
_ZIP64_LOCATOR_NB_BYTES: Final[int] = 20

_HEAD_NB_BYTES: Final[int] = 1024
_UTF8_BOM: Final[bytes] = codecs.BOM_UTF8
_ZIP_SIGNATURES: Final[tuple[bytes, ...]] = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
# The openings by which a browser takes text for an HTML page (the WHATWG MIME sniffing standard), each compared ignoring
# letter case after any leading white space and followed by a space, `>` or `/`.
_MARKUP_OPENINGS: Final[tuple[bytes, ...]] = (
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
# A comment, a processing instruction such as an XML declaration, or a document type declaration, an SVG one included.
_MARKUP_PREFIXES: Final[tuple[bytes, ...]] = (b"<!--", b"<?", b"<!doctype")
# An element opening, as an XML document's root or an SVG drawing's `<svg` opens.
_XML_ELEMENT_OPENING: Final[re.Pattern[bytes]] = re.compile(rb"<[a-z_:][-a-z0-9_.:]*[\s/>]")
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


def judge_returned_file_bytes(*, data: bytes, is_named_csv: bool) -> FileFormat:
    """The format of a file, read from its bytes, when it is one a function may return.

    The caller reads the file once and stores the very bytes judged here, so nothing can change them in between.

    Args:
        data: The whole file.
        is_named_csv: Whether the file's name says it is a CSV file, which is the only way to tell one from plain text.

    Returns:
        The format, one of `RETURNABLE_FILE_FORMATS`.

    Raises:
        ReturnedFileTypeError: The bytes are in no returnable format, or they hold macros.
    """
    head = data[:_HEAD_NB_BYTES]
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
        return _judge_office_package(data=data)
    _ensure_plain_text(data=data)
    return FileFormat.CSV if is_named_csv else FileFormat.TXT


def _judge_office_package(*, data: bytes) -> FileFormat:
    """The Office format of a zip, from the types its package declares, refusing a package that holds macros.

    Raises:
        ReturnedFileTypeError: The zip is no Word, Excel or PowerPoint package, or it holds macros.
    """
    _ensure_central_directory_bounded(data=data)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            part_names = archive.namelist()
            if len(part_names) > MAX_PACKAGE_PARTS:
                # The end-of-directory record's count is the archive's own word, which the zip reader ignores.
                msg = "it is an archive of more parts than any Office file holds"
                raise ReturnedFileTypeError(msg)
            lowered_part_names = [part_name.lower() for part_name in part_names]
            if len(set(lowered_part_names)) != len(lowered_part_names):
                # A zip may hold two parts of one name, and readers disagree on which they read: the judgment would
                # read one, and Office or openpyxl another.
                msg = "it is an archive holding two parts of one name, which no Office file holds"
                raise ReturnedFileTypeError(msg)
            if _CONTENT_TYPES_PART not in part_names:
                msg = "it is an archive, not a Word, Excel or PowerPoint file"
                raise ReturnedFileTypeError(msg)
            relationship_part_names = [part_name for part_name in part_names if part_name.lower().endswith(_RELATIONSHIPS_SUFFIX)]
            if sum(archive.getinfo(part_name).file_size for part_name in (_CONTENT_TYPES_PART, *relationship_part_names)) > (
                MAX_PACKAGE_XML_TOTAL_BYTES
            ):
                msg = "its declarations of parts are larger than any Office file's"
                raise ReturnedFileTypeError(msg)
            content_types_bytes = _read_part(archive=archive, part_name=_CONTENT_TYPES_PART)
            # Each relationship part is judged as it is read, so no more than one is held at a time.
            attaches_a_template = any(
                _attaches_a_template(data=_read_part(archive=archive, part_name=part_name)) for part_name in relationship_part_names
            )
    except (zipfile.BadZipFile, zipfile.LargeZipFile, NotImplementedError, RuntimeError, EOFError, ValueError, OSError, zlib.error) as exc:
        # An encrypted part (`RuntimeError`), a compression this Python lacks (`NotImplementedError`), or a damaged zip,
        # its compressed data included (`zlib.error`).
        msg = f"it is an archive this host cannot read ({type(exc).__name__})"
        raise ReturnedFileTypeError(msg) from exc
    declared = _read_content_types(data=content_types_bytes)
    declared_types = [content_type.lower() for content_type in (*declared.default_types, *declared.override_types)]
    if any(marker in declared_type for declared_type in declared_types for marker in _MACRO_MARKERS) or any(
        marker in part_name for part_name in lowered_part_names for marker in _MACRO_MARKERS
    ):
        msg = "it holds macros, which a returned file may not hold whatever its extension"
        raise ReturnedFileTypeError(msg)
    if any(marker in declared_type for declared_type in declared_types for marker in _EMBEDDING_MARKERS) or any(
        marker in part_name for part_name in lowered_part_names for marker in _EMBEDDING_PART_MARKERS
    ):
        msg = "it embeds other files, objects or controls, which can hold macros and which a returned file may not hold"
        raise ReturnedFileTypeError(msg)
    if attaches_a_template:
        msg = "it attaches a template, which can bring macros and which a returned file may not attach"
        raise ReturnedFileTypeError(msg)
    existing_parts = {part_name.lstrip("/") for part_name in lowered_part_names}
    office_formats = {
        _OFFICE_MAIN_PART_TYPES[content_type.lower()]
        for part_name, content_type in declared.override_types_by_part.items()
        if content_type.lower() in _OFFICE_MAIN_PART_TYPES and part_name in existing_parts
    }
    if len(office_formats) != 1:
        msg = "it is an archive, not a Word, Excel or PowerPoint file"
        raise ReturnedFileTypeError(msg)
    return office_formats.pop()


def _read_part(*, archive: zipfile.ZipFile, part_name: str) -> bytes:
    """Read one small part of a package, refusing one past `MAX_PACKAGE_XML_PART_BYTES` or compressed another way than Office's.

    Office stores or deflates its parts. A bzip2 or LZMA part is refused before it is opened, since some Python releases
    decompress such a part whole whatever the size asked for. A part is read no further than the size its archive
    declares, so the declared sizes, which the caller sums, bound what is decompressed.

    Raises:
        ReturnedFileTypeError: The part is compressed another way, or larger than any Office file's.
    """
    info = archive.getinfo(part_name)
    if info.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}:
        msg = "it is an archive compressed in another way than an Office file is"
        raise ReturnedFileTypeError(msg)
    if info.file_size > MAX_PACKAGE_XML_PART_BYTES:
        msg = "its declarations of parts are larger than any Office file's"
        raise ReturnedFileTypeError(msg)
    with archive.open(info) as part_file:
        part_bytes = part_file.read(info.file_size + 1)
    if len(part_bytes) > info.file_size:
        msg = "its declarations of parts are larger than any Office file's"
        raise ReturnedFileTypeError(msg)
    return part_bytes


def _ensure_central_directory_bounded(*, data: bytes) -> None:
    """Refuse a zip whose directory of parts is larger than any Office file's, before anything reads that directory.

    Reading a zip's directory makes an object of each of its entries, so a crafted archive of a returnable size could
    hold a million of them. The end-of-directory record, which every zip ends with, says how large the directory is,
    and a ZIP64 one, which only an archive of tens of thousands of parts or of gigabytes needs, is refused outright.

    Raises:
        ReturnedFileTypeError: The zip has no end-of-directory record, needs ZIP64, or has too large a directory.
    """
    record_offset = data.rfind(_END_OF_DIRECTORY_SIGNATURE, max(0, len(data) - _END_OF_DIRECTORY_SEARCH_NB_BYTES))
    if record_offset < 0 or len(data) - record_offset < _END_OF_DIRECTORY_NB_BYTES:
        msg = "it is a damaged archive, of no type a function may return"
        raise ReturnedFileTypeError(msg)
    record = data[record_offset : record_offset + _END_OF_DIRECTORY_NB_BYTES]
    nb_entries = int.from_bytes(record[10:12], "little")
    directory_nb_bytes = int.from_bytes(record[12:16], "little")
    is_zip64 = data[max(0, record_offset - _ZIP64_LOCATOR_NB_BYTES) : record_offset].startswith(_ZIP64_LOCATOR_SIGNATURE)
    if is_zip64 or nb_entries > MAX_PACKAGE_PARTS or directory_nb_bytes > MAX_CENTRAL_DIRECTORY_BYTES:
        msg = "it is an archive of more parts than any Office file holds"
        raise ReturnedFileTypeError(msg)


class _DeclaredContentTypes(NamedTuple):
    """What `[Content_Types].xml` declares: the type of each extension, and the type of each part named apart."""

    default_types: tuple[str, ...]
    override_types_by_part: dict[str, str]

    @property
    def override_types(self) -> tuple[str, ...]:
        return tuple(self.override_types_by_part.values())


def _read_content_types(*, data: bytes) -> _DeclaredContentTypes:
    """Parse a package's declaration of its part types as Office reads it, its character references and comments included.

    An extension or a part declared twice is refused, since readers disagree on which declaration they keep.

    Raises:
        ReturnedFileTypeError: The declaration is not well-formed XML, declares a document type, or declares an extension
            or a part twice.
    """
    default_types_by_extension: dict[str, str] = {}
    override_types_by_part: dict[str, str] = {}
    duplicates: list[str] = []
    for local_name, attributes in _parse_xml_elements(data=data):
        content_type = attributes.get("ContentType")
        if content_type is None:
            continue
        if local_name == "Default":
            key = attributes.get("Extension", "").lower()
            declared = default_types_by_extension
        elif local_name == "Override":
            key = attributes.get("PartName", "").lower().lstrip("/")
            declared = override_types_by_part
        else:
            continue
        if key in declared:
            duplicates.append(key)
        declared[key] = content_type
    if duplicates:
        msg = "its declaration of part types declares one part or extension twice, which no Office file's does"
        raise ReturnedFileTypeError(msg)
    return _DeclaredContentTypes(default_types=tuple(default_types_by_extension.values()), override_types_by_part=override_types_by_part)


def _attaches_a_template(*, data: bytes) -> bool:
    """Whether a part's relationships attach a template, as a Word document's settings may, from the package or elsewhere."""
    return any(
        local_name == "Relationship" and attributes.get("Type", "").lower().endswith(_ATTACHED_TEMPLATE_TYPE_SUFFIX)
        for local_name, attributes in _parse_xml_elements(data=data)
    )


def _parse_xml_elements(*, data: bytes) -> list[tuple[str, dict[str, str]]]:
    """Every element of a package's XML part, by its local name, with its attributes as a parser reads them.

    A document type declaration is refused, so no entity can be declared, let alone expanded.

    Raises:
        ReturnedFileTypeError: The part is not well-formed XML, names an encoding this host lacks, or declares a
            document type.
    """
    elements: list[tuple[str, dict[str, str]]] = []

    def on_doctype(*_: object) -> None:
        msg = "its declarations of parts declare a document type, which no Office file's do"
        raise ReturnedFileTypeError(msg)

    def on_start_element(  # kw-only: ignore
        name: str, attributes: dict[str, str]
    ) -> None:
        # expat calls its handlers with positional arguments.
        elements.append((name.rpartition(_NAMESPACE_SEPARATOR)[2], attributes))

    parser = expat.ParserCreate(namespace_separator=_NAMESPACE_SEPARATOR)
    parser.StartDoctypeDeclHandler = on_doctype
    parser.StartElementHandler = on_start_element
    try:
        parser.Parse(data, True)
    except (expat.ExpatError, LookupError, ValueError) as exc:
        # `LookupError`: the part names an encoding this host lacks.
        msg = "its declarations of parts are not well-formed XML"
        raise ReturnedFileTypeError(msg) from exc
    return elements


def _ensure_plain_text(*, data: bytes) -> None:
    """Refuse a file that is not UTF-8 text, or that holds a NUL byte, an HTML page or XML.

    Raises:
        ReturnedFileTypeError: The file is binary, in another encoding, or markup.
    """
    if _is_markup(data=data):
        msg = "it is an HTML page or XML, not plain text"
        raise ReturnedFileTypeError(msg)
    if b"\x00" in data:
        msg = "it is a binary file of no type a function may return"
        raise ReturnedFileTypeError(msg)
    try:
        data.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        msg = "it is a binary file, or text in another encoding than UTF-8, of no type a function may return"
        raise ReturnedFileTypeError(msg) from exc


def _is_markup(*, data: bytes) -> bool:
    """Whether text is an HTML page or XML, ignoring letter case, a byte order mark and the white space around it.

    It is when it opens as a browser takes text for an HTML page, with a comment, a processing instruction such as an
    XML declaration, or a document type declaration, or when it opens with an element and ends with a tag, as an XML
    document does: `<about the budget> and more` is text, and `<note><to>x</to></note>` is not.
    """
    stripped = data.removeprefix(_UTF8_BOM).strip(_LEADING_WHITE_SPACE)
    opening = stripped[:_HEAD_NB_BYTES].lower()
    if opening.startswith(_MARKUP_PREFIXES):
        return True
    for markup_opening in _MARKUP_OPENINGS:
        if opening.startswith(markup_opening):
            following = opening[len(markup_opening) : len(markup_opening) + 1]
            if following and following in _MARKUP_TERMINATORS:
                return True
    return _XML_ELEMENT_OPENING.match(opening) is not None and stripped.endswith(b">")
