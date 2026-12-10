"""An operator's produced file in none of its output's file formats fails the step as `pipe.output_invalid` (spec:
mthds-format.md, "File Formats").
"""

import base64
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pytest_mock import MockerFixture

from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.core.concepts.file_format_sites import FileFormatSites
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.pipe_operators.exceptions import PipeOutputFileFormatError
from pipelex.pipe_operators.produced_file_formats import ensure_produced_files_in_formats
from pipelex.system.job_metadata import JobMetadata, RunMetadata
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tools.uri.file_heads import FileHead

PDF_BYTES = Path("tests/data/documents/solar_system.pdf").read_bytes()
PNG_BYTES = Path("tests/data/images/logo-tiny.png").read_bytes()
JOB_METADATA = JobMetadata(
    run_metadata=RunMetadata(storage_scope="org_a/run_1", read_scope="org_a", user_id="test_user", pipeline_run_id="run_1"),
    started_at=datetime.now(UTC),
)
COGT_RUN_PARAMS = CogtRunParams(run_mode=PipeRunMode.LIVE)


def _sites(*, formats: list[str] | None) -> FileFormatSites:
    return FileFormatSites(root_formats=formats, root_fields=None)


def _data_url(*, mime_type: str, raw_bytes: bytes) -> str:
    return f"data:{mime_type};base64,{base64.b64encode(raw_bytes).decode('ascii')}"


async def _check(*, formats: list[str] | None, content: DocumentContent) -> None:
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
        "url",
        [
            pytest.param("https://example.com/letter", id="address"),
            pytest.param("data:application/pdf,not-base64", id="data-url-no-reader-takes"),
        ],
    )
    async def test_a_file_whose_bytes_are_not_read_here_is_not_refused_on_its_declaration(self, mocker: MockerFixture, url: str):
        """An address is left to whoever fetches it, and a data URL no reader takes has no bytes to judge: neither fails
        the step on its declared type, and neither reaches the read leaf.
        """
        leaf = mocker.patch("pipelex.pipe_operators.produced_file_formats.get_content_generator")
        content = DocumentContent(url=url, mime_type="image/png")
        await _check(formats=["pdf"], content=content)
        leaf.assert_not_called()

    async def test_a_data_url_is_judged_on_its_leading_bytes_only(self):
        """Only the head is decoded: a payload whose tail is not base64 is still judged on the head it carries."""
        head_chars = base64.b64encode(PNG_BYTES[:8190]).decode("ascii")
        content = DocumentContent(url=f"data:application/octet-stream;base64,{head_chars}{'!' * 64}")
        with pytest.raises(PipeOutputFileFormatError):
            await _check(formats=["pdf"], content=content)

    async def test_an_output_with_no_formats_checks_nothing(self, mocker: MockerFixture):
        leaf = mocker.patch("pipelex.pipe_operators.produced_file_formats.get_content_generator")
        content = DocumentContent(url="pipelex-storage://org_b/secret.png")
        await _check(formats=None, content=content)
        leaf.assert_not_called()

    @pytest.mark.parametrize(
        ("reported_media_type", "head", "is_refused"),
        [
            pytest.param("application/pdf", PNG_BYTES[:64], False, id="recorded-type-decides-before-the-bytes"),
            pytest.param(None, PNG_BYTES[:64], True, id="no-recorded-type-the-bytes-decide"),
            pytest.param("image/png", PDF_BYTES[:64], True, id="recorded-type-outside-the-formats"),
        ],
    )
    async def test_a_stored_file_is_read_by_the_leaf_and_judged_on_its_recorded_type(
        self, mocker: MockerFixture, reported_media_type: str | None, head: bytes, is_refused: bool
    ):
        """The step reads no storage itself: the leaf reads the head under the run's read scope, with the type the
        provider recorded, which decides before the bytes do.
        """
        leaf = mocker.patch("pipelex.pipe_operators.produced_file_formats.get_content_generator").return_value
        leaf.read_file_heads = mocker.AsyncMock(return_value=[FileHead.make(head=head, reported_media_type=reported_media_type)])
        content = DocumentContent(url="pipelex-storage://org_a/run_1/letter.bin", mime_type="application/pdf")
        if is_refused:
            with pytest.raises(PipeOutputFileFormatError):
                await _check(formats=["pdf"], content=content)
        else:
            await _check(formats=["pdf"], content=content)
        leaf.read_file_heads.assert_awaited_once()
        leaf_call = leaf.read_file_heads.await_args
        assert leaf_call is not None
        assert [uri_reference.uri for uri_reference in leaf_call.kwargs["uri_references"]] == ["pipelex-storage://org_a/run_1/letter.bin"]
        assert leaf_call.kwargs["job_metadata"] is JOB_METADATA
