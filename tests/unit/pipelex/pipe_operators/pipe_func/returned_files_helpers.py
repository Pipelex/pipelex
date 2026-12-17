"""Files a function may write and return, built in memory for the tests of the returned files."""

import warnings
import zipfile
from io import BytesIO

import docx
import openpyxl
import pptx
from PIL import Image

XLSX_MIME_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
VBA_PROJECT_TYPE = "application/vnd.ms-office.vbaProject"
MACRO_ENABLED_WORKBOOK_TYPE = "application/vnd.ms-excel.sheet.macroEnabled.main+xml"
WORKBOOK_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"


def workbook_bytes() -> bytes:
    workbook = openpyxl.Workbook()
    workbook.worksheets[0].append(["Rent", 900])
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def word_bytes() -> bytes:
    document = docx.Document()
    document.add_paragraph("A letter")
    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def presentation_bytes() -> bytes:
    presentation = pptx.Presentation()
    buffer = BytesIO()
    presentation.save(buffer)
    return buffer.getvalue()


def image_bytes(*, image_format: str) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (2, 2)).save(buffer, format=image_format)
    return buffer.getvalue()


def rewritten_workbook(*, content_types_old: str | None = None, content_types_new: str | None = None, extra_part: str | None = None) -> bytes:
    """A workbook whose declaration of part types is changed, or that holds one more part, as a macro-bearing file does."""
    source = zipfile.ZipFile(BytesIO(workbook_bytes()))
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename == "[Content_Types].xml" and content_types_old is not None and content_types_new is not None:
                data = data.decode("utf-8").replace(content_types_old, content_types_new).encode("utf-8")
            archive.writestr(info.filename, data)
        if extra_part is not None:
            archive.writestr(extra_part, b"\x00binary macro project")
    return buffer.getvalue()


def macro_enabled_workbook_bytes() -> bytes:
    """What Excel writes as an `.xlsm`: the main part declared macro-enabled, beside a VBA project."""
    return rewritten_workbook(content_types_old=WORKBOOK_TYPE, content_types_new=MACRO_ENABLED_WORKBOOK_TYPE, extra_part="xl/vbaProject.bin")


def workbook_with_hidden_vba_project_bytes() -> bytes:
    """An `.xlsx` whose declaration says it holds a VBA project under a part name that does not say so."""
    return rewritten_workbook(
        content_types_old="</Types>",
        content_types_new=f'<Override PartName="/xl/custom.dat" ContentType="{VBA_PROJECT_TYPE}"/></Types>',
        extra_part="xl/custom.dat",
    )


def workbook_with_macro_sheet_bytes() -> bytes:
    """An `.xlsx` holding an Excel 4.0 macro sheet."""
    return rewritten_workbook(extra_part="xl/macrosheets/sheet1.xml")


def plain_zip_bytes() -> bytes:
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("report.txt", b"some text")
    return buffer.getvalue()


def workbook_with_second_content_types_bytes(*, second_content_types: bytes) -> bytes:
    """A workbook holding a second `[Content_Types].xml`, the one most zip readers take, after its own."""
    buffer = BytesIO(workbook_bytes())
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # zipfile warns of the duplicate name, which is the point
        with zipfile.ZipFile(buffer, "a") as archive:
            archive.writestr("[Content_Types].xml", second_content_types)
    return buffer.getvalue()


def workbook_with_corrupt_content_types_bytes() -> bytes:
    """A workbook whose compressed declaration of part types is damaged."""
    data = bytearray(workbook_bytes())
    archive = zipfile.ZipFile(BytesIO(bytes(data)))
    info = archive.getinfo("[Content_Types].xml")
    name_length = int.from_bytes(data[info.header_offset + 26 : info.header_offset + 28], "little")
    extra_length = int.from_bytes(data[info.header_offset + 28 : info.header_offset + 30], "little")
    data_start = info.header_offset + 30 + name_length + extra_length
    data[data_start : data_start + 8] = b"\xff" * 8
    return bytes(data)


def zip_of_many_parts_bytes(*, nb_parts: int) -> bytes:
    """A zip holding a valid workbook's declaration of types beside a great many empty parts."""
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", zipfile.ZipFile(BytesIO(workbook_bytes())).read("[Content_Types].xml"))
        for part_index in range(nb_parts):
            archive.writestr(f"p{part_index}", b"")
    return buffer.getvalue()


def repacked_workbook(
    *,
    content_types_old: str | None = None,
    content_types_new: str | None = None,
    extra_parts: dict[str, bytes] | None = None,
    compress_type: int = zipfile.ZIP_DEFLATED,
) -> bytes:
    """A workbook repacked with another compression, its declaration of part types changed or more parts added."""
    source = zipfile.ZipFile(BytesIO(workbook_bytes()))
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=compress_type) as archive:
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename == "[Content_Types].xml" and content_types_old is not None and content_types_new is not None:
                data = data.decode("utf-8").replace(content_types_old, content_types_new).encode("utf-8")
            archive.writestr(info.filename, data)
        for part_name, part_data in (extra_parts or {}).items():
            archive.writestr(part_name, part_data)
    return buffer.getvalue()


def with_forged_entry_count(*, data: bytes, nb_entries: int) -> bytes:
    """A zip whose end-of-directory record claims another number of entries than its directory holds."""
    forged = bytearray(data)
    end_of_directory = forged.rfind(b"PK\x05\x06")
    forged[end_of_directory + 8 : end_of_directory + 12] = nb_entries.to_bytes(2, "little") * 2
    return bytes(forged)
