"""A PipeLLM whose prompt prints the sources of a search prints them as text and sends none of them to its model.

The sources of a `SearchResult` cite web pages: each is a `Document` whose format is a web page, as the search
providers build it, and no model reads one. Each run here is live up to the model's own check of the files it is
handed, which refuses a document in a format the model does not read.
"""

from typing import Any

import pytest
from pytest_mock import MockerFixture
from typing_extensions import override

from pipelex.cogt.llm.llm_job import LLMJob
from pipelex.cogt.llm.llm_worker_abstract import LLMWorkerAbstract
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.pipeline.exceptions import PipelineInputFormatUnsupportedError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tools.typing.pydantic_utils import BaseModelTypeVar

_FIRST_PAGE = "https://news.example.com/first"
_SECOND_PAGE = "https://news.example.com/second"

_BUNDLE = """
domain = "search_sources"
description = "Prompts that cite what a search found"

[concept.PressReview]
description = "What the press says of a company"
refines = "SearchResult"

[concept.Report]
description = "A report resting on a search"
[concept.Report.structure]
title = {{ type = "text", description = "The report's title", required = true }}
search = {{ type = "concept", concept_ref = "native.SearchResult", description = "The search it rests on" }}
page = {{ type = "concept", concept_ref = "native.Document", description = "The page it is published as" }}

[pipe.write_brief]
type = "PipeLLM"
description = "Write a brief"
inputs = {{ search = "SearchResult", review = "PressReview", report = "Report" }}
output = "Text"
model = "gemini-3.5-flash-lite"
system_prompt = \"\"\"
You write briefs. {system_prompt}
\"\"\"
prompt = \"\"\"
$search.answer $review.answer $report.title
{prompt}
\"\"\"
"""


def _web_page(url: str) -> dict[str, Any]:
    return {"url": url, "mime_type": "text/html", "title": f"Title of {url}", "snippet": f"Snippet of {url}"}


def _search_result() -> dict[str, Any]:
    return {"answer": "They grew.", "sources": [_web_page(_FIRST_PAGE), _web_page(_SECOND_PAGE)]}


class _PdfReadingWorker(LLMWorkerAbstract):
    """A worker for a model that reads PDFs, whose provider half records the prompt that got past the checks."""

    def __init__(self) -> None:
        inference_model = InferenceModelSpec(
            backend_name="stand_in",
            name="stand-in-pdf-reader",
            sdk="stand_in",
            model_type=ModelType.LLM,
            model_id="stand-in-pdf-reader",
            inputs=["text", "images", "pdf"],
            outputs=["text"],
            costs={},
            thinking_mode=ThinkingMode.NONE,
            max_tokens=None,
            max_prompt_images=None,
        )
        LLMWorkerAbstract.__init__(self, inference_model=inference_model, reporting_delegate=None)
        self.jobs: list[LLMJob] = []

    @override
    async def _gen_text(self, llm_job: LLMJob) -> str:
        self.jobs.append(llm_job)
        return "A brief."

    @override
    async def _gen_object(self, llm_job: LLMJob, *, schema: type[BaseModelTypeVar]) -> BaseModelTypeVar:
        raise NotImplementedError


@pytest.mark.asyncio(loop_scope="class")
class TestPipeLLMSearchSources:
    async def _run(self, mocker: MockerFixture, *, prompt: str, system_prompt: str = "") -> _PdfReadingWorker:
        worker = _PdfReadingWorker()
        mocker.patch("pipelex.cogt.content_generation.llm_generate.get_llm_worker", return_value=worker)
        await PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE).execute(
            mthds_contents=[_BUNDLE.format(prompt=prompt, system_prompt=system_prompt)],
            pipe_code="write_brief",
            inputs={
                "search": {"concept": "native.SearchResult", "content": _search_result()},
                "review": {"concept": "search_sources.PressReview", "content": _search_result()},
                "report": {
                    "concept": "search_sources.Report",
                    "content": {"title": "Growth", "search": _search_result(), "page": _web_page(_FIRST_PAGE)},
                },
            },
        )
        return worker

    @pytest.mark.parametrize(
        ("prompt", "system_prompt"),
        [
            pytest.param("$search.sources", "", id="inline"),
            pytest.param("@search.sources", "", id="block"),
            pytest.param("{{ search.sources }}", "", id="jinja2"),
            pytest.param("", "$search.sources", id="system_prompt"),
            pytest.param("$report.search.sources", "", id="in_a_field_of_a_structure"),
            pytest.param("$review.sources", "", id="of_a_concept_refining_search_result"),
        ],
    )
    async def test_the_sources_of_a_search_are_printed_and_not_sent(self, mocker: MockerFixture, prompt: str, system_prompt: str) -> None:
        worker = await self._run(mocker, prompt=prompt, system_prompt=system_prompt)

        (llm_job,) = worker.jobs
        assert llm_job.llm_prompt.user_documents == []
        printed = f"{llm_job.llm_prompt.system_text}\n{llm_job.llm_prompt.user_text}"
        assert _FIRST_PAGE in printed
        assert _SECOND_PAGE in printed
        assert "[Document 1]" not in printed

    async def test_a_web_page_in_a_document_field_is_still_refused(self, mocker: MockerFixture) -> None:
        """Only the sources of a search are citations: a document a structure holds is a file to send, in a format the model must read."""
        with pytest.raises(PipelineInputFormatUnsupportedError, match=r"'report\.page' is an HTML page"):
            await self._run(mocker, prompt="$report.page")
