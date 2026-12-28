"""An operator's produced file in none of its output's file formats fails the step as `pipe.output_invalid` (spec:
mthds-format.md, "File Formats").
"""

import base64
import io
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pytest_mock import MockerFixture

from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.core.concepts.file_format_sites import FileFormatSites
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.exceptions import RepeatedValuesOverLimitError
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.pipe_operators import produced_file_formats
from pipelex.pipe_operators.exceptions import PipeOutputFileFormatError
from pipelex.pipe_operators.produced_file_formats import ensure_produced_files_in_formats
from pipelex.system.job_metadata import JobMetadata, RunMetadata
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tools.uri.file_head import FileHead

PDF_BYTES = Path("tests/data/documents/solar_system.pdf").read_bytes()
PNG_BYTES = Path("tests/data/images/logo-tiny.png").read_bytes()
JPEG_BYTES = Path("tests/data/images/solar_system.jpg").read_bytes()
CSV_BYTES = Path("tests/data/documents/Team-Scores.csv").read_bytes()


def _bare_zip_bytes() -> bytes:
    """A zip archive holding a plain text entry, which no Office format names."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("notes.txt", "not a pdf")
    return buffer.getvalue()


JOB_METADATA = JobMetadata(
    run_metadata=RunMetadata(storage_scope="org_a/run_1", read_scope="org_a", user_id="test_user", pipeline_run_id="run_1"),
    started_at=datetime.now(UTC),
)
COGT_RUN_PARAMS = CogtRunParams(run_mode=PipeRunMode.LIVE)


def _sites(*, formats: list[str] | None) -> FileFormatSites:
    return FileFormatSites(root_formats=formats, root_fields=None)


def _data_url(*, mime_type: str, raw_bytes: bytes) -> str:
    return f"data:{mime_type};base64,{base64.b64encode(raw_bytes).decode('ascii')}"


async def _check(*, formats: list[str] | None, content: DocumentContent | ImageContent | ListContent[Any]) -> None:
    await ensure_produced_files_in_formats(
        pipe_code="print_letter",
        output_concept_ref="native.Document",
        sites=_sites(formats=formats),
        content=content,
        job_metadata=JOB_METADATA,
        cogt_run_params=COGT_RUN_PARAMS,
    )


@pytest.mark.asyncio(loop_scope="class")
class TestProducedFileFormats:
    async def test_a_file_in_its_output_formats_passes(self):
        content = DocumentContent(url=_data_url(mime_type="application/pdf", raw_bytes=PDF_BYTES), mime_type="application/pdf")
        await _check(formats=["pdf"], content=content)

    async def test_a_file_outside_its_output_formats_fails_the_step(self):
        content = DocumentContent(url=_data_url(mime_type="application/octet-stream", raw_bytes=PNG_BYTES), mime_type="application/pdf")
        with pytest.raises(PipeOutputFileFormatError) as raised:
            await _check(formats=["pdf"], content=content)
        assert raised.value.own_error_code == "pipe.output_invalid"
        assert raised.value.problem_params() == {"pipe": "print_letter", "output_concept": "native.Document", "fields": ["mime_type"]}

    @pytest.mark.parametrize(
        ("file_head", "is_refused"),
        [
            pytest.param(FileHead.make(head=PDF_BYTES[:64], recorded_media_type=None, read_media_type="application/pdf"), False, id="answers-a-pdf"),
            pytest.param(FileHead.make(head=PNG_BYTES[:64], recorded_media_type=None, read_media_type="image/png"), True, id="answers-a-png"),
            pytest.param(FileHead.make(head=PNG_BYTES[:64], recorded_media_type=None, read_media_type=None), True, id="no-type-its-bytes-are-a-png"),
            pytest.param(FileHead.make_failed(read_failure="its address cannot be fetched"), True, id="cannot-be-fetched"),
        ],
    )
    async def test_an_address_is_judged_on_the_head_its_fetch_answers(self, mocker: MockerFixture, file_head: FileHead, is_refused: bool):
        """Nothing else reads a produced address before it leaves the step, so the leaf fetches its head and the step judges
        it on the type the fetch answers with, never on the type the value declares.
        """
        leaf = mocker.patch("pipelex.kernel.file_format_judgment.get_content_generator").return_value
        leaf.read_file_heads = mocker.AsyncMock(return_value=[file_head])
        content = DocumentContent(url="https://example.com/letter", mime_type="application/pdf")
        if is_refused:
            with pytest.raises(PipeOutputFileFormatError) as raised:
                await _check(formats=["pdf"], content=content)
            assert raised.value.problem_params()["fields"] == ["mime_type"]
        else:
            await _check(formats=["pdf"], content=content)
        leaf_call = leaf.read_file_heads.await_args
        assert leaf_call is not None
        assert [uri_reference.uri for uri_reference in leaf_call.kwargs["uri_references"]] == ["https://example.com/letter"]

    @pytest.mark.parametrize(
        "url",
        [
            pytest.param("data:application/pdf,not-base64", id="data-url-no-reader-takes"),
            pytest.param("data:application/pdf;base64,%%%%not-base64%%%%", id="payload-that-is-not-base64"),
        ],
    )
    async def test_a_data_url_that_cannot_be_read_fails_the_step(self, mocker: MockerFixture, url: str):
        """Its bytes are in the value and cannot be read, so it was never judged: a constrained output refuses it."""
        leaf = mocker.patch("pipelex.kernel.file_format_judgment.get_content_generator")
        with pytest.raises(PipeOutputFileFormatError) as raised:
            await _check(formats=["pdf"], content=DocumentContent(url=url, mime_type="application/pdf"))
        assert raised.value.problem_params()["fields"] == ["mime_type"]
        assert "unread" in str(raised.value)
        leaf.assert_not_called()

    @pytest.mark.parametrize(
        "read_failure",
        [
            pytest.param("it names no stored file", id="missing-object"),
            pytest.param("the local file cannot be read", id="unreadable-local-file"),
        ],
    )
    async def test_a_stored_file_the_leaf_could_not_read_fails_the_step(self, mocker: MockerFixture, read_failure: str):
        leaf = mocker.patch("pipelex.kernel.file_format_judgment.get_content_generator").return_value
        leaf.read_file_heads = mocker.AsyncMock(return_value=[FileHead.make_failed(read_failure=read_failure)])
        content = DocumentContent(url="pipelex-storage://org_a/run_1/letter.pdf", mime_type="application/pdf")
        with pytest.raises(PipeOutputFileFormatError) as raised:
            await _check(formats=["pdf"], content=content)
        assert read_failure in str(raised.value)

    async def test_a_wrapped_data_url_is_judged_on_its_head(self):
        """A payload wrapped over lines is read, not skipped: PNG bytes fail a PDF-only output."""
        encoded = base64.b64encode(PNG_BYTES).decode("ascii")
        wrapped = "\n".join(encoded[index : index + 76] for index in range(0, len(encoded), 76))
        content = DocumentContent(url=f"data:application/octet-stream;base64,{wrapped}", mime_type="application/pdf")
        with pytest.raises(PipeOutputFileFormatError):
            await _check(formats=["pdf"], content=content)

    async def test_a_bare_zip_named_as_a_pdf_fails_a_pdf_output(self, mocker: MockerFixture):
        """The bytes identify a container that nothing narrows, so the name does not make it a PDF."""
        leaf = mocker.patch("pipelex.kernel.file_format_judgment.get_content_generator").return_value
        leaf.read_file_heads = mocker.AsyncMock(return_value=[FileHead.make(head=_bare_zip_bytes()[:64], recorded_media_type=None)])
        content = DocumentContent(url="pipelex-storage://org_a/run_1/report.pdf")
        with pytest.raises(PipeOutputFileFormatError) as raised:
            await _check(formats=["pdf"], content=content)
        assert "application/zip" in str(raised.value)

    @pytest.mark.parametrize(
        ("url", "filename", "is_refused"),
        [
            pytest.param("pipelex-storage://org_a/run_1/report.csv", None, False, id="named-by-its-storage-key"),
            pytest.param("pipelex-storage://org_a/run_1/report.bin", "report.csv", False, id="named-by-its-filename"),
            pytest.param("pipelex-storage://org_a/run_1/report.bin", None, True, id="no-name-is-unknown"),
        ],
    )
    async def test_a_stored_output_falls_back_on_its_storage_key_name(self, mocker: MockerFixture, url: str, filename: str | None, is_refused: bool):
        """A text file's bytes identify nothing: with no declaration, the name it is stored under says it is a CSV, as the
        input normalizer reads the same file given as an input.
        """
        leaf = mocker.patch("pipelex.kernel.file_format_judgment.get_content_generator").return_value
        leaf.read_file_heads = mocker.AsyncMock(return_value=[FileHead.make(head=CSV_BYTES[:64], recorded_media_type=None)])
        content = DocumentContent(url=url, filename=filename)
        if is_refused:
            with pytest.raises(PipeOutputFileFormatError):
                await _check(formats=["csv"], content=content)
        else:
            await _check(formats=["csv"], content=content)

    async def test_a_data_url_is_judged_on_its_leading_bytes_only(self):
        """Only the head is decoded: a payload whose tail is not base64 is still judged on the head it carries."""
        head_chars = base64.b64encode(PNG_BYTES[:8190]).decode("ascii")
        content = DocumentContent(url=f"data:application/octet-stream;base64,{head_chars}{'!' * 64}")
        with pytest.raises(PipeOutputFileFormatError):
            await _check(formats=["pdf"], content=content)

    async def test_an_output_with_no_formats_checks_nothing(self, mocker: MockerFixture):
        leaf = mocker.patch("pipelex.kernel.file_format_judgment.get_content_generator")
        content = DocumentContent(url="pipelex-storage://org_b/secret.png")
        await _check(formats=None, content=content)
        leaf.assert_not_called()

    @pytest.mark.parametrize(
        ("formats", "recorded_media_type", "head", "is_refused"),
        [
            pytest.param(["png"], "image/png", JPEG_BYTES[:64], True, id="jpeg-bytes-recorded-as-png-are-a-jpeg"),
            pytest.param(["pdf"], "application/pdf", PNG_BYTES[:64], True, id="the-bytes-decide-before-the-recorded-type"),
            pytest.param(["csv"], "text/csv", CSV_BYTES[:64], False, id="the-recorded-type-decides-when-the-bytes-say-nothing"),
            pytest.param(["pdf"], None, PNG_BYTES[:64], True, id="no-recorded-type-the-bytes-decide"),
        ],
    )
    async def test_a_stored_file_is_read_by_the_leaf_and_its_recorded_type_ranks_as_a_declaration(
        self, mocker: MockerFixture, formats: list[str], recorded_media_type: str | None, head: bytes, is_refused: bool
    ):
        """The step reads no storage itself: the leaf reads the head under the run's read scope, with the type the
        provider recorded. The engine recorded it from the producer's own declaration, so it never outranks the bytes:
        JPEG bytes a producer declared and stored as `image/png` fail a PNG-only output.
        """
        leaf = mocker.patch("pipelex.kernel.file_format_judgment.get_content_generator").return_value
        leaf.read_file_heads = mocker.AsyncMock(return_value=[FileHead.make(head=head, recorded_media_type=recorded_media_type)])
        content = DocumentContent(url="pipelex-storage://org_a/run_1/letter.bin")
        if is_refused:
            with pytest.raises(PipeOutputFileFormatError):
                await _check(formats=formats, content=content)
        else:
            await _check(formats=formats, content=content)
        leaf.read_file_heads.assert_awaited_once()
        leaf_call = leaf.read_file_heads.await_args
        assert leaf_call is not None
        assert [uri_reference.uri for uri_reference in leaf_call.kwargs["uri_references"]] == ["pipelex-storage://org_a/run_1/letter.bin"]
        assert leaf_call.kwargs["job_metadata"] is JOB_METADATA

    async def test_a_file_held_many_times_in_one_site_is_judged_once(self, mocker: MockerFixture):
        judge_spy = mocker.spy(produced_file_formats, "find_files_outside_their_formats")
        shared = DocumentContent(url=_data_url(mime_type="application/pdf", raw_bytes=PDF_BYTES), mime_type="application/pdf")

        await _check(formats=["pdf"], content=ListContent[DocumentContent](items=[shared] * 20))

        assert len(judge_spy.call_args.kwargs["judged_files"]) == 1

    async def test_an_output_repeating_its_parts_past_the_limits_is_refused_before_its_files_are_walked(self, mocker: MockerFixture):
        walk_spy = mocker.spy(produced_file_formats, "iter_file_contents")
        shared = DocumentContent(url="https://example.com/letter.pdf", mime_type="application/pdf")
        content: ListContent[Any] = ListContent(items=[shared] * 10)
        for _ in range(8):
            content = ListContent(items=[content] * 10)

        with pytest.raises(RepeatedValuesOverLimitError):
            await _check(formats=["pdf"], content=content)

        walk_spy.assert_not_called()
