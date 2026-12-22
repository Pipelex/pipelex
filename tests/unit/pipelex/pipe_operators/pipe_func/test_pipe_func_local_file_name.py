from pathlib import Path

import pytest

from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.file_content import FileContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.pipe_operators.func.pipe_func_input_files import (
    local_file_name,
)
from tests.unit.pipelex.pipe_operators.pipe_func.input_files_helpers import BARE_ZIP_HEAD, PNG_HEAD, XLSX_HEAD, XLSX_MIME_TYPE


class TestLocalFileName:
    @pytest.mark.parametrize(
        ("content", "head", "read_mime_type", "expected"),
        [
            pytest.param(DocumentContent(url="https://x.example/a", filename="Q3 budget.xlsx"), b"", None, "Q3 budget.xlsx", id="kept"),
            pytest.param(DocumentContent(url="https://x.example/a", filename="../../etc/passwd.txt"), b"", None, "passwd.txt", id="climbing"),
            pytest.param(DocumentContent(url="https://x.example/a", filename="C:\\Users\\me\\a.pdf"), b"", None, "a.pdf", id="windows_path"),
            pytest.param(DocumentContent(url="https://x.example/a", filename=".."), b"", "application/pdf", "document.pdf", id="dots"),
            pytest.param(DocumentContent(url="https://x.example/a", filename="budget"), b"", XLSX_MIME_TYPE, "budget.xlsx", id="type_read"),
            pytest.param(
                DocumentContent(url="https://x.example/a", filename="budget v1.2", mime_type=XLSX_MIME_TYPE),
                b"",
                None,
                "budget v1.2.xlsx",
                id="a_number_is_no_extension",
            ),
            pytest.param(
                DocumentContent(url="https://x.example/export?id=4", mime_type=XLSX_MIME_TYPE),
                BARE_ZIP_HEAD,
                "application/zip",
                "document.xlsx",
                id="a_workbook_served_as_a_zip",
            ),
            pytest.param(
                DocumentContent(url="https://x.example/export?id=4", mime_type="application/pdf"),
                BARE_ZIP_HEAD,
                "application/zip",
                "document.zip",
                id="a_zip_declared_as_another_type",
            ),
            pytest.param(ImageContent(url="https://x.example/a"), PNG_HEAD, None, "image.png", id="image_by_its_bytes"),
            pytest.param(AudioContent(url="https://x.example/a"), b"", "audio/mpeg", "audio.mp3", id="audio"),
            pytest.param(DocumentContent(url="https://x.example/dir/Annual%20report.pdf?sig=abc"), b"", None, "Annual report.pdf", id="http_name"),
            pytest.param(DocumentContent(url="https://x.example/report.php"), b"", "application/pdf", "document.pdf", id="http_script"),
            pytest.param(DocumentContent(url="https://x.example/a%2F..%2Fb.pdf"), b"", None, "b.pdf", id="http_encoded_separator"),
            pytest.param(DocumentContent(url="https://x.example/a", filename="manifest.json"), b"", None, "manifest.json", id="manifest"),
            pytest.param(DocumentContent(url="https://x.example/a", filename="a\x00b\n.pdf"), b"", None, None, id="control_characters"),
            pytest.param(DocumentContent(url="https://x.example/a", filename="a\ud800.pdf"), b"", None, None, id="lone_surrogate"),
            pytest.param(DocumentContent(url="https://x.example/a"), b"", None, "document", id="nothing_known"),
        ],
    )
    def test_the_name_is_safe_and_keeps_or_gains_its_extension(
        self, tmp_path: Path, content: FileContent, head: bytes, read_mime_type: str | None, expected: str | None
    ) -> None:
        name = local_file_name(content=content, head=head, read_mime_type=read_mime_type)

        if expected is not None:
            assert name == expected
        assert Path(name).name == name
        assert "\x00" not in name
        (tmp_path / name).write_bytes(b"")
        assert [path.suffix for path in tmp_path.iterdir()] == [Path(name).suffix]

    @pytest.mark.parametrize(
        ("path", "expected"),
        [
            # Extensions that name a format the type table lacks are a file's name as much as the others.
            ("dir/budget.xlsm?sig=1", "budget.xlsm"),
            ("dir/Annual%20report.docm", "Annual report.docm"),
            ("dir/sales.parquet", "sales.parquet"),
            ("dir/budget.xlsx", "budget.xlsx"),
            # An address that says nothing of the file it serves lends it no name.
            ("report.php", "document.xlsx"),
            ("report.PHP", "document.xlsx"),
            ("export.aspx", "document.xlsx"),
            ("view.jsp", "document.xlsx"),
            ("download", "document.xlsx"),
            ("v1.2", "document.xlsx"),
            ("budget.v2", "document.xlsx"),
        ],
    )
    def test_an_address_lends_its_last_segment_when_it_ends_in_a_known_extension(self, path: str, expected: str) -> None:
        content = DocumentContent(url=f"https://x.example/{path}")

        assert local_file_name(content=content, head=XLSX_HEAD, read_mime_type=None) == expected

    def test_a_long_name_is_cut_and_keeps_its_extension(self) -> None:
        name = local_file_name(content=DocumentContent(url="https://x.example/a", filename="é" * 400 + ".xlsx"), head=b"", read_mime_type=None)

        assert len(name.encode("utf-8")) <= 255
        assert name.endswith(".xlsx")

    @pytest.mark.parametrize(
        ("filename", "head", "mime_type", "expected"),
        [
            pytest.param("budget.v2", XLSX_HEAD, None, "budget.v2.xlsx", id="a_version"),
            pytest.param("report.final", XLSX_HEAD, None, "report.final.xlsx", id="a_word"),
            pytest.param("Budget 2026.Q4", XLSX_HEAD, None, "Budget 2026.Q4.xlsx", id="a_quarter"),
            pytest.param("budget.v2", BARE_ZIP_HEAD, XLSX_MIME_TYPE, "budget.v2.xlsx", id="a_zip_declared_a_workbook"),
            pytest.param("photo.old", PNG_HEAD, None, "photo.old.png", id="an_image"),
            pytest.param("report.draft", b"%PDF-1.7\n", None, "report.draft.pdf", id="a_pdf"),
            # Bytes that identify nothing, or only some archive, leave the name as it is.
            pytest.param("a.log", b"2026-12-14 started\n", "text/plain", "a.log", id="a_log"),
            pytest.param("a.geojson", b'{"type": "Feature"}', "application/json", "a.geojson", id="a_json_format"),
            pytest.param("budget.v2", b"a,b\n1,2\n", XLSX_MIME_TYPE, "budget.v2", id="a_text_declared_a_workbook"),
            pytest.param("plan.mycustom", BARE_ZIP_HEAD, "application/zip", "plan.mycustom", id="some_zip"),
            # An extension the type table knows, whatever the bytes say.
            pytest.param("notes.md", XLSX_HEAD, None, "notes.md", id="a_known_extension"),
            # The extension is looked for in the name once cleaned.
            pytest.param("notes.md ", XLSX_HEAD, None, "notes.md", id="a_trailing_space"),
            # Extensions that name a format the type table lacks.
            *(
                pytest.param(f"a.{extension}", XLSX_HEAD, None, f"a.{extension}", id=extension)
                for extension in ("xlsm", "XLSM", "xltx", "xltm", "xlsb", "docm", "dotx", "pptm", "parquet")
            ),
            pytest.param("a.nef", b"II*\x00\x08\x00\x00\x00", None, "a.nef", id="a_raw_photo_read_as_tiff"),
            pytest.param("a.jfif", b"\xff\xd8\xff\xe0\x00\x10JFIF", None, "a.jfif", id="jfif"),
            pytest.param("a.gz", b"\x1f\x8b\x08\x00", None, "a.gz", id="gz"),
        ],
    )
    def test_a_suffix_that_names_no_format_gains_the_extension_the_bytes_give(
        self, filename: str, head: bytes, mime_type: str | None, expected: str
    ) -> None:
        content = DocumentContent(url="https://x.example/a", filename=filename, mime_type=mime_type)

        assert local_file_name(content=content, head=head, read_mime_type=None) == expected
