"""A PipeLLM whose prompt reads a document through a field of a structured input sends that document to its model."""

from typing import Any

import pytest
from pytest_mock import MockerFixture

from pipelex.cogt.content_generation import content_generator as content_generator_module
from pipelex.cogt.document.prompt_document import PromptDocumentUri
from pipelex.cogt.llm.llm_prompt import LLMPrompt
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.system.pipe_run_mode import PipeRunMode

_COVER = "https://files.example.com/cover.pdf"
_FORM = "https://files.example.com/form.pdf"
_FIRST_ANNEX = "https://files.example.com/annex-1.pdf"
_SECOND_ANNEX = "https://files.example.com/annex-2.pdf"
_REPORT = "https://files.example.com/report.pdf"

_CONCEPTS = """
domain = "claim_files"
description = "Claims whose files are fields of a structure"

[concept.Inspection]
description = "An inspector's visit"
[concept.Inspection.structure]
inspector = { type = "text", description = "Who inspected", required = true }
report = { type = "concept", concept_ref = "native.Document", description = "The inspector's report" }

[concept.Claim]
description = "A parcel claim"
[concept.Claim.structure]
title = { type = "text", description = "The claim's title", required = true }
form = { type = "concept", concept_ref = "native.Document", description = "The claim form" }
annexes = { type = "list", item_type = "concept", item_concept_ref = "native.Document", description = "The annexes" }
inspection = { type = "concept", concept_ref = "claim_files.Inspection", description = "The inspection" }
"""


def _bundle(*, prompt: str, system_prompt: str) -> str:
    return f"""{_CONCEPTS}
[pipe.review_claim]
type = "PipeLLM"
description = "Review a claim"
inputs = {{ claim = "Claim", cover = "Document" }}
output = "Text"
model = "gemini-3.5-flash-lite"
system_prompt = \"\"\"
{system_prompt}
\"\"\"
prompt = \"\"\"
$cover
{prompt}
\"\"\"
"""


def _document(url: str) -> dict[str, Any]:
    return {"url": url, "mime_type": "application/pdf", "title": f"Title of {url}"}


def _whole_claim() -> dict[str, Any]:
    return {
        "title": "Crushed corner",
        "form": _document(_FORM),
        "annexes": [_document(_FIRST_ANNEX), _document(_SECOND_ANNEX)],
        "inspection": {"inspector": "Ada", "report": _document(_REPORT)},
    }


@pytest.mark.asyncio(loop_scope="class")
class TestPipeLLMDocumentFields:
    async def _rendered_prompt(
        self, mocker: MockerFixture, *, prompt: str, claim: dict[str, Any], system_prompt: str = "You review claims."
    ) -> tuple[LLMPrompt, list[str]]:
        """The prompt the model is handed, and the URLs of its documents in the order their tokens number them."""
        render_spy = mocker.spy(content_generator_module, "render_llm_prompt")
        await PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.DRY).execute(
            mthds_contents=[_bundle(prompt=prompt, system_prompt=system_prompt)],
            pipe_code="review_claim",
            inputs={
                "claim": {"concept": "claim_files.Claim", "content": claim},
                "cover": {"concept": "native.Document", "content": _document(_COVER)},
            },
        )
        llm_prompt = render_spy.spy_return
        assert isinstance(llm_prompt, LLMPrompt)
        return llm_prompt, [document.uri for document in llm_prompt.user_documents if isinstance(document, PromptDocumentUri)]

    @pytest.mark.parametrize(
        ("prompt", "expected_text", "expected_documents"),
        [
            pytest.param("Form: $claim.form", "Form: [Document 2]", [_FORM], id="direct_field"),
            pytest.param("Form: {{ claim.form }}", "Form: [Document 2]", [_FORM], id="direct_field_in_jinja2"),
            pytest.param("Annexes: $claim.annexes", "Annexes: [Document 2]\n[Document 3]", [_FIRST_ANNEX, _SECOND_ANNEX], id="list_field"),
            pytest.param("Report: $claim.inspection.report", "Report: [Document 2]", [_REPORT], id="two_levels_down"),
            pytest.param("{% with form = claim.form %}Form: {{ form }}{% endwith %}", "Form: [Document 2]", [_FORM], id="renamed_field"),
            pytest.param(
                "$claim.title: $claim.form, titled {{ claim.form.title }}",
                f"Crushed corner: [Document 2], titled Title of {_FORM}",
                [_FORM],
                id="a_field_of_the_document_is_still_text",
            ),
            pytest.param(
                "$claim.annexes{% for annex in claim.annexes %} {{ annex.title }}{% endfor %}",
                f"[Document 2]\n[Document 3] Title of {_FIRST_ANNEX} Title of {_SECOND_ANNEX}",
                [_FIRST_ANNEX, _SECOND_ANNEX],
                id="a_list_sent_is_still_iterated",
            ),
        ],
    )
    async def test_a_document_field_is_attached_where_the_prompt_reads_it(
        self, mocker: MockerFixture, prompt: str, expected_text: str, expected_documents: list[str]
    ) -> None:
        llm_prompt, document_urls = await self._rendered_prompt(mocker, prompt=prompt, claim=_whole_claim())

        assert document_urls == [_COVER, *expected_documents]
        assert llm_prompt.user_text is not None
        assert llm_prompt.user_text.strip() == f"[Document 1]\n{expected_text}"

    async def test_a_document_field_set_out_as_a_block_is_attached(self, mocker: MockerFixture) -> None:
        llm_prompt, document_urls = await self._rendered_prompt(mocker, prompt="@claim.form\n@claim.annexes", claim=_whole_claim())

        assert document_urls == [_COVER, _FORM, _FIRST_ANNEX, _SECOND_ANNEX]
        assert llm_prompt.user_text is not None
        assert "[Document 2]" in llm_prompt.user_text
        assert "[Document 3]\n[Document 4]" in llm_prompt.user_text
        assert "files.example.com" not in llm_prompt.user_text

    async def test_the_system_prompt_attaches_a_document_field_too(self, mocker: MockerFixture) -> None:
        """Both prompts number one sequence, the system prompt's documents first."""
        llm_prompt, document_urls = await self._rendered_prompt(
            mocker, prompt="Report: $claim.inspection.report", system_prompt="The form is $claim.form", claim=_whole_claim()
        )

        assert document_urls == [_FORM, _COVER, _REPORT]
        assert llm_prompt.system_text is not None
        assert llm_prompt.system_text.strip() == "The form is [Document 1]"
        assert llm_prompt.user_text is not None
        assert llm_prompt.user_text.strip() == "[Document 2]\nReport: [Document 3]"

    @pytest.mark.parametrize(
        ("prompt", "expected_text"),
        [
            pytest.param("{% if claim.form %}The claim has a form{% endif %}", "The claim has a form", id="presence_check"),
            pytest.param("{{ claim.annexes|length }} annexes", "2 annexes", id="count"),
            pytest.param("{% for annex in claim.annexes %}{{ annex.url }} {% endfor %}", f"{_FIRST_ANNEX} {_SECOND_ANNEX}", id="loop_over_the_list"),
            pytest.param("$claim.form.url", _FORM, id="field_of_the_document"),
        ],
    )
    async def test_a_read_that_does_not_print_the_document_attaches_nothing(self, mocker: MockerFixture, prompt: str, expected_text: str) -> None:
        llm_prompt, document_urls = await self._rendered_prompt(mocker, prompt=prompt, claim=_whole_claim())

        assert document_urls == [_COVER]
        assert llm_prompt.user_text is not None
        assert llm_prompt.user_text.strip() == f"[Document 1]\n{expected_text}"

    @pytest.mark.parametrize(
        "prompt",
        [
            pytest.param("Done.{% if claim.form %} $claim.form{% endif %}", id="direct_field"),
            pytest.param("Done.{% if claim.annexes %} $claim.annexes{% endif %}", id="list_field"),
            pytest.param("Done.{% if claim.inspection %} $claim.inspection.report{% endif %}", id="field_of_an_absent_structure"),
        ],
    )
    async def test_a_field_holding_no_document_is_left_out(self, mocker: MockerFixture, prompt: str) -> None:
        """A structure's fields are optional unless declared required, so a guarded one that holds nothing must not fail the step."""
        llm_prompt, document_urls = await self._rendered_prompt(mocker, prompt=prompt, claim={"title": "Crushed corner"})

        assert document_urls == [_COVER]
        assert llm_prompt.user_text is not None
        assert llm_prompt.user_text.strip() == "[Document 1]\nDone."
