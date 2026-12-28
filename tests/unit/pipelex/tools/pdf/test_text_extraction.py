"""The text of a PDF is read page by page, with its document closed before the call ends, whether its pages load or not."""

import asyncio

import pytest
from pypdfium2 import PdfDocument, PdfiumError
from pytest_mock import MockerFixture

from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.work_policy import WorkMeasure, WorkPlace
from pipelex.tools.pdf import pypdfium2_renderer as renderer_module
from pipelex.tools.pdf.pypdfium2_renderer import pypdfium2_renderer
from tests.helpers.recorded_work_policy import amounts_asked, recorded_work_policy
from tests.unit.pipelex.tools.pdf.pdf_builder import blank_pages_pdf, pdf_with_a_page_that_does_not_load, text_pages_pdf


@pytest.mark.asyncio(loop_scope="class")
class TestTextExtraction:
    async def test_the_document_is_closed_when_a_page_does_not_load(self, mocker: MockerFixture):
        close_document = mocker.spy(renderer_module.pdfium.PdfDocument, "close")

        with pytest.raises(PdfiumError):
            await pypdfium2_renderer.extract_text_from_pdf_pages(pdf_input=pdf_with_a_page_that_does_not_load())

        assert close_document.call_count == 1

    async def test_the_document_is_closed_once_its_text_is_read(self, mocker: MockerFixture):
        close_document = mocker.spy(PdfDocument, "close")

        texts = await pypdfium2_renderer.extract_text_from_pdf_pages(pdf_input=blank_pages_pdf(page_sizes=[(100, 100), (50, 50)]))

        assert texts == ["", ""]
        assert close_document.call_count == 1

    async def test_the_work_policy_is_asked_with_the_text_read_so_far(self):
        with recorded_work_policy() as requests:
            texts = await pypdfium2_renderer.extract_text_from_pdf_pages(pdf_input=text_pages_pdf(page_texts=["First", "Second page"]))

        assert texts == ["First", "Second page"]
        assert amounts_asked(requests=requests, place=WorkPlace.PDF_TEXT, measure=WorkMeasure.ITEMS) == [2, 2, 2, 2]
        assert amounts_asked(requests=requests, place=WorkPlace.PDF_TEXT, measure=WorkMeasure.CHARACTERS) == [0, 5, 5, 16]

    async def test_a_refusal_ends_the_reading_and_closes_the_document(self, mocker: MockerFixture):
        close_document = mocker.spy(PdfDocument, "close")
        read_page = mocker.spy(renderer_module.PyPdfium2Renderer, "_extract_page_text_sync")

        with (
            recorded_work_policy(limits={(WorkPlace.PDF_TEXT, WorkMeasure.CHARACTERS): 10}),
            pytest.raises(WorkRefusedError, match="At most 10 characters here"),
        ):
            await pypdfium2_renderer.extract_text_from_pdf_pages(pdf_input=text_pages_pdf(page_texts=["First", "Second page", "Third"]))

        assert read_page.call_count == 2
        assert close_document.call_count == 1

    async def test_another_document_is_read_between_the_pages_of_a_long_one(self):
        long_document = text_pages_pdf(page_texts=[f"Page {number}" for number in range(200)])
        ended: list[str] = []

        async def read(*, name: str, data: bytes) -> None:
            await pypdfium2_renderer.extract_text_from_pdf_pages(pdf_input=data)
            ended.append(name)

        long_read = asyncio.create_task(read(name="long", data=long_document))
        await asyncio.sleep(0)
        await asyncio.gather(long_read, read(name="short", data=text_pages_pdf(page_texts=["Note"])))

        assert ended == ["short", "long"]
