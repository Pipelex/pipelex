import pytest
from pytest_mock import MockerFixture
from typing_extensions import override

from pipelex.cogt.content_generation.assignment_models import RenderDocumentAssignment
from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.cogt.content_generation.doc_gen_generate import render_document_and_store
from pipelex.cogt.doc_gen.doc_gen_format import DocGenFormat, DocGenSource
from pipelex.cogt.doc_gen.doc_gen_setting import DocGenSetting
from pipelex.cogt.doc_gen.doc_gen_worker_abstract import DocGenWorkerAbstract
from pipelex.cogt.doc_gen.doc_gen_worker_factory import DocGenWorkerFactory
from pipelex.cogt.doc_gen.document_composition import DocumentComposition
from pipelex.cogt.doc_gen.exceptions import MarkdownFormattingBudgetError
from pipelex.cogt.doc_gen.layout_display import markdown_as_html
from pipelex.cogt.doc_gen.layout_tree import LayoutBlock, LayoutDocument, MarkdownBlock
from pipelex.cogt.doc_gen.render_job import RenderedDocument, RenderJob, RenderResources
from pipelex.config import get_config
from pipelex.system.job_metadata import JobMetadata, RunMetadata
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tools.storage.in_memory_storage_provider import InMemoryStorageProvider
from tests.helpers.markdown_documents import long_report


class _HtmlEngine(DocGenWorkerAbstract):
    """An engine that converts each Markdown block of the layout with the contract's `markdown_as_html`."""

    def __init__(self) -> None:  # pyright: ignore[reportMissingSuperCall] - the stub has no model
        pass

    @override
    def render(self, *, job: RenderJob, resources: RenderResources) -> RenderedDocument:
        texts = job.layout.markdown_texts() if job.layout is not None else []
        return RenderedDocument(data="".join(markdown_as_html(markdown=text) for text in texts).encode("utf-8"))


async def _print(*, mocker: MockerFixture, markdown_texts: list[str]) -> bytes:
    mocker.patch.object(DocGenWorkerFactory, "make_doc_gen_worker", return_value=_HtmlEngine())
    generated_content_factory = mocker.MagicMock()
    generated_content_factory.storage_provider = InMemoryStorageProvider()
    make_document_content = mocker.AsyncMock()
    generated_content_factory.make_document_content = make_document_content
    blocks: list[LayoutBlock] = [MarkdownBlock(markdown=text) for text in markdown_texts]
    assignment = RenderDocumentAssignment(
        job_metadata=JobMetadata(run_metadata=RunMetadata(user_id="u", pipeline_run_id="run_1", storage_scope="acme/runs/run_1", read_scope=None)),
        cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE),
        composition=DocumentComposition(
            format=DocGenFormat.PDF,
            source=DocGenSource.LAYOUT,
            filename="report.pdf",
            title="Report",
            layout=LayoutDocument(title="Report", blocks=blocks),
        ),
        doc_gen_setting=DocGenSetting(model="reportlab-pdf"),
    )
    await render_document_and_store(assignment, generated_content_factory=generated_content_factory)
    make_document_content.assert_awaited_once()
    data: bytes = make_document_content.mock_calls[0].kwargs["data"]
    return data


@pytest.mark.asyncio(loop_scope="class")
class TestDocGenMarkdownAllowance:
    async def test_the_markdown_an_engine_converts_to_html_is_bounded_for_the_whole_document(self, mocker: MockerFixture) -> None:
        """Each text fits on its own, and together they pass the Markdown a document may print."""
        mocker.patch.object(get_config().runtime.doc_gen_limits, "max_markdown_characters", 10_000)
        first_notes = long_report(length=6_000)
        second_notes = "# Again\n\n" + first_notes

        assert (await _print(mocker=mocker, markdown_texts=[first_notes])).startswith(b"<h2>Results of period 1</h2>")
        with pytest.raises(MarkdownFormattingBudgetError, match=r"\[runtime.doc_gen_limits\] max_markdown_characters"):
            await _print(mocker=mocker, markdown_texts=[first_notes, second_notes])
