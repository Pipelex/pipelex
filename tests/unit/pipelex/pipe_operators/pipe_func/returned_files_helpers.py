"""Files a function may write and return, built in memory for the tests of the returned files."""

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
