import zipfile
from pathlib import Path

import pytest
from mthds.protocol.file_formats import FileFormat

from pipelex.pipe_operators.func.exceptions import ReturnedFileTypeError
from pipelex.pipe_operators.func.pipe_func_returned_file_types import judge_returned_file_bytes
from tests.unit.pipelex.pipe_operators.pipe_func.returned_files_helpers import (
    MACRO_ENABLED_WORKBOOK_TYPE,
    WORKBOOK_TYPE,
    image_bytes,
    macro_enabled_workbook_bytes,
    plain_zip_bytes,
    presentation_bytes,
    repacked_workbook,
    rewritten_workbook,
    with_forged_entry_count,
    word_bytes,
    workbook_bytes,
    workbook_with_corrupt_content_types_bytes,
    workbook_with_hidden_vba_project_bytes,
    workbook_with_macro_sheet_bytes,
    workbook_with_second_content_types_bytes,
    zip_of_many_parts_bytes,
)

OLE_OBJECT_TYPE = "application/vnd.openxmlformats-officedocument.oleObject"
ATTACHED_TEMPLATE_RELATIONSHIPS = (
    b'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    b'<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/attachedTemplate"'
    b' Target="https://example.com/template.dotm" TargetMode="External"/></Relationships>'
)


def _judge(*, tmp_path: Path, data: bytes, is_named_csv: bool = False) -> FileFormat:
    del tmp_path
    return judge_returned_file_bytes(data=data, is_named_csv=is_named_csv)


class TestReturnedFileTypes:
    @pytest.mark.parametrize(
        ("data", "expected"),
        [
            (b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n", FileFormat.PDF),
            (image_bytes(image_format="PNG"), FileFormat.PNG),
            (image_bytes(image_format="JPEG"), FileFormat.JPEG),
            (image_bytes(image_format="GIF"), FileFormat.GIF),
            (image_bytes(image_format="WEBP"), FileFormat.WEBP),
            (workbook_bytes(), FileFormat.XLSX),
            (word_bytes(), FileFormat.DOCX),
            (presentation_bytes(), FileFormat.PPTX),
            ("Name;Amount\nRent;900\nCafé;4\n".encode(), FileFormat.TXT),
            (b"", FileFormat.TXT),
        ],
        ids=["pdf", "png", "jpeg", "gif", "webp", "xlsx", "docx", "pptx", "text", "empty"],
    )
    def test_each_returnable_format_is_read_from_the_bytes(self, tmp_path: Path, data: bytes, expected: FileFormat) -> None:
        assert _judge(tmp_path=tmp_path, data=data) == expected

    def test_text_named_as_a_csv_file_is_one(self, tmp_path: Path) -> None:
        assert _judge(tmp_path=tmp_path, data=b"Name,Amount\nRent,900\n", is_named_csv=True) == FileFormat.CSV

    @pytest.mark.parametrize(
        ("data", "reason_part"),
        [
            (macro_enabled_workbook_bytes(), "macros"),
            (workbook_with_hidden_vba_project_bytes(), "macros"),
            (workbook_with_macro_sheet_bytes(), "macros"),
            (plain_zip_bytes(), "archive"),
            (b"<!DOCTYPE html><html><body>Hi</body></html>", "HTML"),
            (b"  \n<script>alert(1)</script>", "HTML"),
            (b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"/>', "HTML page or XML"),
            (b"<svg onload='alert(1)'/>", "XML"),
            (b"<note><to>Ann</to></note>\n", "XML"),
            (b'<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" "x"><svg><script>alert(1)</script></svg>', "XML"),
            (b"<img src=x onerror=alert(1)>", "XML"),
            (b"MZ\x90\x00\x03\x00\x00\x00\x04\x00", "binary"),
            ("A letter".encode("utf-16"), "binary"),
            (b"\x7fELF\x02\x01\x01\x00", "binary"),
        ],
        ids=[
            "macro-enabled workbook",
            "hidden VBA project",
            "macro sheet",
            "plain zip",
            "HTML page",
            "script",
            "SVG with declaration",
            "SVG",
            "XML",
            "SVG with doctype",
            "HTML tag",
            "Windows executable",
            "UTF-16 text",
            "ELF executable",
        ],
    )
    def test_a_file_of_no_returnable_type_or_holding_macros_is_refused(self, tmp_path: Path, data: bytes, reason_part: str) -> None:
        with pytest.raises(ReturnedFileTypeError) as exc_info:
            _judge(tmp_path=tmp_path, data=data)

        assert reason_part in exc_info.value.reason

    def test_a_template_workbook_is_not_a_workbook(self, tmp_path: Path) -> None:
        template = rewritten_workbook(content_types_old="spreadsheetml.sheet.main+xml", content_types_new="spreadsheetml.template.main+xml")

        with pytest.raises(ReturnedFileTypeError):
            _judge(tmp_path=tmp_path, data=template)

    def test_text_opening_like_a_word_is_plain_text(self, tmp_path: Path) -> None:
        assert _judge(tmp_path=tmp_path, data=b"<about the budget> and more") == FileFormat.TXT

    @pytest.mark.parametrize(
        ("data", "reason_part"),
        [
            pytest.param(
                rewritten_workbook(
                    content_types_old="</Types>",
                    content_types_new='<Override PartName="/xl/x.bin" ContentType="application/vnd.ms-office.vbaProj&#101;ct"/></Types>',
                    extra_part="xl/x.bin",
                ),
                "macros",
                id="macro type written with a character reference",
            ),
            pytest.param(
                workbook_with_second_content_types_bytes(
                    second_content_types=(
                        '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                        f'<Override PartName="/xl/workbook.xml" ContentType="{MACRO_ENABLED_WORKBOOK_TYPE}"/></Types>'
                    ).encode()
                ),
                "two parts of one name",
                id="second declaration of part types",
            ),
            pytest.param(
                rewritten_workbook(
                    content_types_old=f'ContentType="{WORKBOOK_TYPE}"/>',
                    content_types_new=f'ContentType="application/xml"/><!-- ContentType="{WORKBOOK_TYPE}" -->',
                ),
                "archive",
                id="main type in a comment",
            ),
            pytest.param(zip_of_many_parts_bytes(nb_parts=0), "archive", id="main part declared and missing"),
            pytest.param(zip_of_many_parts_bytes(nb_parts=10_001), "more parts", id="too many parts"),
            pytest.param(workbook_with_corrupt_content_types_bytes(), "cannot read", id="damaged compressed declaration"),
            pytest.param(repacked_workbook(compress_type=zipfile.ZIP_BZIP2), "compressed in another way", id="bzip2 parts"),
            pytest.param(repacked_workbook(compress_type=zipfile.ZIP_LZMA), "compressed in another way", id="lzma parts"),
            pytest.param(
                rewritten_workbook(
                    content_types_old="</Types>",
                    content_types_new=f'<Override PartName="/xl/workbook.xml" ContentType="{MACRO_ENABLED_WORKBOOK_TYPE}"/></Types>',
                ),
                "twice",
                id="part declared twice",
            ),
            pytest.param(
                rewritten_workbook(content_types_old="<Types", content_types_new='<?xml version="1.0" encoding="x-no-such-encoding"?><Types'),
                "not well-formed",
                id="unknown encoding",
            ),
            pytest.param(
                repacked_workbook(
                    content_types_old="</Types>",
                    content_types_new=f'<Default Extension="bin" ContentType="{OLE_OBJECT_TYPE}"/></Types>',
                    extra_parts={"xl/embeddings/oleObject1.bin": b"\xd0\xcf\x11\xe0"},
                ),
                "embeds",
                id="embedded OLE object",
            ),
            pytest.param(
                repacked_workbook(extra_parts={"xl/embeddings/Book2.xlsx": b"PK"}),
                "embeds",
                id="embedded package",
            ),
            pytest.param(
                repacked_workbook(extra_parts={"xl/_rels/settings.xml.rels": ATTACHED_TEMPLATE_RELATIONSHIPS}),
                "attaches a template",
                id="attached template",
            ),
            pytest.param(
                repacked_workbook(extra_parts={f"xl/_rels/part{part_index}.xml.rels": b" " * 1_000_000 for part_index in range(9)}),
                "larger than any Office file",
                id="relationship parts too large together",
            ),
            pytest.param(
                with_forged_entry_count(data=zip_of_many_parts_bytes(nb_parts=10_001), nb_entries=1),
                "more parts",
                id="entry count forged",
            ),
        ],
    )
    def test_a_package_is_read_as_office_reads_it(self, tmp_path: Path, data: bytes, reason_part: str) -> None:
        with pytest.raises(ReturnedFileTypeError) as exc_info:
            _judge(tmp_path=tmp_path, data=data)

        assert reason_part in exc_info.value.reason
