"""An operator's produced file in none of its output's file formats fails the step as `pipe.output_invalid` (spec:
mthds-format.md, "File Formats").
"""

import base64
from pathlib import Path

import pytest

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.pipe_operators.exceptions import PipeOutputFileFormatError
from pipelex.pipe_operators.produced_file_formats import ensure_produced_files_in_formats

PDF_BYTES = Path("tests/data/documents/solar_system.pdf").read_bytes()
PNG_BYTES = Path("tests/data/images/logo-tiny.png").read_bytes()


def _output(*, formats: list[str] | None) -> StuffSpec:
    return StuffSpec(concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.DOCUMENT), file_formats=formats)


def _data_url(*, mime_type: str, raw_bytes: bytes) -> str:
    return f"data:{mime_type};base64,{base64.b64encode(raw_bytes).decode('ascii')}"


@pytest.mark.asyncio(loop_scope="class")
class TestProducedFileFormats:
    async def test_a_file_in_its_output_formats_passes(self):
        content = DocumentContent(url=_data_url(mime_type="application/pdf", raw_bytes=PDF_BYTES), mime_type="application/pdf")
        await ensure_produced_files_in_formats(
            pipe_code="print_letter", output_spec=_output(formats=["pdf"]), content=content, lookup=lambda _key: None
        )

    async def test_a_file_outside_its_output_formats_fails_the_step(self):
        content = DocumentContent(url=_data_url(mime_type="application/octet-stream", raw_bytes=PNG_BYTES), mime_type="application/pdf")
        with pytest.raises(PipeOutputFileFormatError) as raised:
            await ensure_produced_files_in_formats(
                pipe_code="print_letter", output_spec=_output(formats=["pdf"]), content=content, lookup=lambda _key: None
            )
        assert raised.value.own_error_code == "pipe.output_invalid"
        assert raised.value.problem_params() == {"pipe": "print_letter", "output_concept": "native.Document", "fields": ["mime_type"]}

    async def test_a_file_named_by_an_address_is_not_refused_on_its_declaration(self):
        content = DocumentContent(url="https://example.com/letter", mime_type="image/png")
        await ensure_produced_files_in_formats(
            pipe_code="print_letter", output_spec=_output(formats=["pdf"]), content=content, lookup=lambda _key: None
        )

    async def test_an_output_with_no_formats_checks_nothing(self):
        content = DocumentContent(url=_data_url(mime_type="image/png", raw_bytes=PNG_BYTES))
        await ensure_produced_files_in_formats(pipe_code="print_letter", output_spec=_output(formats=None), content=content, lookup=lambda _key: None)
