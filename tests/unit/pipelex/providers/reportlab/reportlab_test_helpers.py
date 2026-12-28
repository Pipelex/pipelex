import base64
import io
import re
from functools import cache
from typing import NamedTuple

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from PIL import Image as PilImage
from typing_extensions import override

from pipelex.cogt.doc_gen.doc_gen_format import DocGenFormat, DocGenSource
from pipelex.cogt.doc_gen.layout_tree import LayoutBlock, LayoutDocument, MarkdownBlock
from pipelex.cogt.doc_gen.render_job import LoadedResource, RenderJob, RenderResources
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.providers.reportlab.reportlab_pdf_renderer import ReportlabPdfWorker

TEST_FILENAME = "test-document.pdf"
TEST_TITLE = "Test document"


class ResourceRead(NamedTuple):
    uri: str
    position: str


class StubRenderResources(RenderResources):
    """Decodes `data:` URLs with the type each declares, or answers every read with `answer`, and records each read.

    `answer_mime_type` is the type an answer comes with.
    """

    def __init__(self, *, answer: bytes | None = None, answer_mime_type: str | None = None):
        self.reads: list[ResourceRead] = []
        self._answer = answer
        self._answer_mime_type = answer_mime_type

    @override
    def load(self, *, uri: str, position: str) -> LoadedResource:
        self.reads.append(ResourceRead(uri=uri, position=position))
        if self._answer is not None:
            return LoadedResource(data=self._answer, mime_type=self._answer_mime_type)
        header, _, payload = uri.partition(",")
        assert header.startswith("data:"), f"the stub reads data URLs only, not {uri[:40]}"
        assert header.endswith(";base64"), f"the stub reads base64 data URLs only, not {uri[:40]}"
        declared_type = header.removeprefix("data:").removesuffix(";base64")
        return LoadedResource(data=base64.b64decode(payload), mime_type=declared_type or None)


def reportlab_pdf_model() -> InferenceModelSpec:
    """The `reportlab-pdf` model as the kit's `internal.toml` declares it."""
    return InferenceModelSpec(
        backend_name="internal",
        name="reportlab-pdf",
        sdk="reportlab",
        model_type=ModelType.DOC_GEN,
        model_id="print-pdf",
        inputs=["layout"],
        outputs=["pdf"],
        costs={},
        thinking_mode=ThinkingMode.NONE,
        max_tokens=None,
        max_prompt_images=None,
    )


@cache
def get_test_renderer() -> ReportlabPdfWorker:
    return ReportlabPdfWorker(inference_model=reportlab_pdf_model())


def render_layout(*, blocks: list[LayoutBlock], title: str = TEST_TITLE, resources: RenderResources | None = None) -> bytes:
    layout = LayoutDocument(title=title, blocks=blocks)
    job = RenderJob(format=DocGenFormat.PDF, source=DocGenSource.LAYOUT, filename=TEST_FILENAME, title=title, layout=layout)
    rendered = get_test_renderer().render(job=job, resources=resources or StubRenderResources())
    return rendered.data


def render_markdown(*, markdown_text: str) -> bytes:
    return render_layout(blocks=[MarkdownBlock(markdown=markdown_text)])


def page_texts(*, pdf_data: bytes) -> list[str]:
    """The text of every page, its lines separated by line feeds."""
    pdf = pdfium.PdfDocument(pdf_data)
    try:
        texts: list[str] = []
        for page_index in range(len(pdf)):
            page_text: str = pdf[page_index].get_textpage().get_text_bounded()  # pyright: ignore[reportUnknownMemberType]
            texts.append(page_text.replace("\r\n", "\n"))
        return texts
    finally:
        pdf.close()


def document_text(*, pdf_data: bytes) -> str:
    return "\n".join(page_texts(pdf_data=pdf_data))


def pdf_title(*, pdf_data: bytes) -> str:
    pdf = pdfium.PdfDocument(pdf_data)
    try:
        return str(pdf.get_metadata_dict()["Title"])
    finally:
        pdf.close()


def image_count(*, pdf_data: bytes) -> int:
    """How many images the pages draw: ReportLab stores identical pixels once, so the file's image objects may be fewer."""
    pdf = pdfium.PdfDocument(pdf_data)
    try:
        count = 0
        for page_index in range(len(pdf)):
            page_images = pdf[page_index].get_objects(filter=(pdfium_c.FPDF_PAGEOBJ_IMAGE,))  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            count += len(list(page_images))  # pyright: ignore[reportUnknownArgumentType]
        return count
    finally:
        pdf.close()


def link_targets(*, pdf_data: bytes) -> list[str]:
    """The target of every link annotation: ReportLab writes them uncompressed, as `/URI (target)`."""
    return [target.decode("latin-1") for target in re.findall(rb"/URI \(([^)]*)\)", pdf_data)]


def embedded_font_names(*, pdf_data: bytes) -> set[str]:
    """The base font names, without their subset prefix, such as 'OpenSans-Bold'."""
    return {name.decode("latin-1").split("+")[-1] for name in re.findall(rb"/BaseFont /([A-Za-z0-9+\-]+)", pdf_data)}


def image_bytes(*, width: int, height: int, image_format: str, color: tuple[int, int, int] = (40, 90, 200)) -> bytes:
    buffer = io.BytesIO()
    PilImage.new("RGB", (width, height), color).save(buffer, image_format)
    return buffer.getvalue()


def png_bytes(*, width: int, height: int, color: tuple[int, int, int] = (40, 90, 200)) -> bytes:
    return image_bytes(width=width, height=height, image_format="PNG", color=color)


def png_data_url(*, width: int, height: int, color: tuple[int, int, int] = (40, 90, 200)) -> str:
    return "data:image/png;base64," + base64.b64encode(png_bytes(width=width, height=height, color=color)).decode("ascii")
