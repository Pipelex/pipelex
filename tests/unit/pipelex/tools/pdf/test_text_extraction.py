"""The text of a PDF is read with its document closed before the call ends, whether its pages load or not."""

import pytest
from pypdfium2 import PdfDocument, PdfiumError
from pytest_mock import MockerFixture

from pipelex.tools.pdf import pypdfium2_renderer as renderer_module
from pipelex.tools.pdf.pypdfium2_renderer import pypdfium2_renderer
from tests.unit.pipelex.tools.pdf.pdf_builder import blank_pages_pdf, pdf_with_a_page_that_does_not_load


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
