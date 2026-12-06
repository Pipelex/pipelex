import pytest
from PIL import Image

from pipelex import pretty_print
from pipelex.config import pdf_reading_limits
from pipelex.tools.pdf.pypdfium2_renderer import pypdfium2_renderer
from tests.cases import DocumentTestCases


@pytest.mark.asyncio(loop_scope="class")
class TestPdfRender:
    @pytest.mark.parametrize("file_path", DocumentTestCases.PDF_FILE_PATHS)
    async def test_render_pdf_from_path(self, file_path: str):
        def _keep_size(page_view: Image.Image) -> tuple[int, int]:
            return page_view.size

        async def _keep_encoded(page_view_size: tuple[int, int]) -> tuple[int, int]:  # ruff: ignore[unused-async]
            return page_view_size

        page_view_sizes = await pypdfium2_renderer.render_page_views(
            pdf_input=file_path,
            dpi=72,
            limits=pdf_reading_limits(),
            encode_page_view=_keep_size,
            store_page_view=_keep_encoded,
        )
        assert len(page_view_sizes) > 0

    # pytest -k test_get_text_from_pdf_pages -s -vv
    @pytest.mark.parametrize("file_path", DocumentTestCases.PDF_FILE_PATHS)
    async def test_get_text_from_pdf_pages(
        self,
        pytestconfig: pytest.Config,
        file_path: str,
    ):
        texts = await pypdfium2_renderer.extract_text_from_pdf_pages(pdf_input=file_path)
        assert len(texts) > 0
        assert all(isinstance(text, str) for text in texts)
        if pytestconfig.get_verbosity() >= 2:
            full_text = "\n".join(texts)
            pretty_print(full_text, title=f"Full text from pdf '{file_path}'")
