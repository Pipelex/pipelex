"""An input declared `Dynamic` that holds a file is refused by every operator whose prompt would print the file as text."""

import json
from typing import Any

import pytest
from mthds.protocol.problem.registry import CoreCode
from pytest_mock import MockerFixture

from pipelex.base_exceptions import PipelexError
from pipelex.cogt.content_generation import content_generator as content_generator_module
from pipelex.cogt.content_generation.content_generator import ContentGenerator
from pipelex.cogt.llm.llm_prompt import LLMPrompt
from pipelex.errors.problem import ProblemView
from pipelex.kernel.exceptions import UndeclaredPromptFileError
from pipelex.pipeline.exceptions import PipelineExecutionError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.system.pipe_run_mode import PipeRunMode
from tests.integration.pipelex.pipes.operator.pipe_judge.cases import PipeJudgeLoadCases

_IMAGE_URL = "https://files.example.com/corner.png"
_DOCUMENT_URL = "https://files.example.com/form.pdf"
_IMAGE: dict[str, Any] = {"concept": "native.Image", "content": {"url": _IMAGE_URL, "mime_type": "image/png", "caption": "A crushed corner"}}
_DOCUMENT: dict[str, Any] = {"concept": "native.Document", "content": {"url": _DOCUMENT_URL, "mime_type": "application/pdf", "title": "Claim form"}}
_CLAIM: dict[str, Any] = {
    "concept": "dynamic_files.Claim",
    "content": {"title": "Crushed corner", "form": {"url": _DOCUMENT_URL, "mime_type": "application/pdf"}},
}
_TEXT: dict[str, Any] = {"concept": "native.Text", "content": {"text": "One corner is crushed."}}

_HEADER = """
domain = "dynamic_files"
description = "Pipes whose input may hold anything"

[concept.Claim]
description = "A parcel claim"
[concept.Claim.structure]
title = { type = "text", description = "The claim's title", required = true }
form = { type = "concept", concept_ref = "native.Document", description = "The claim form" }
"""


def _llm(*, prompt: str, system_prompt: str = "You review claims.") -> str:
    return f"""{_HEADER}
[pipe.review]
type = "PipeLLM"
description = "Review the evidence"
inputs = {{ evidence = "Dynamic" }}
output = "Text"
model = "gemini-3.5-flash-lite"
system_prompt = {json.dumps(system_prompt)}
prompt = {json.dumps(prompt)}
"""


def _img_gen(*, prompt: str, negative_prompt: str = "blur") -> str:
    return f"""{_HEADER}
[pipe.review]
type = "PipeImgGen"
description = "Draw the evidence"
inputs = {{ evidence = "Dynamic" }}
output = "Image"
model = "$gen-image-testing-img2img"
prompt = {json.dumps(prompt)}
negative_prompt = {json.dumps(negative_prompt)}
"""


def _judge(*, prompt: str, question: str = "Is the damage serious?") -> str:
    return f"""{_HEADER}
[pipe.review]
type = "PipeJudge"
description = "Judge the evidence"
inputs = {{ evidence = "Dynamic" }}
output = "YesNo"
model = "{PipeJudgeLoadCases.JUDGMENT_MODEL}"
prompt = {json.dumps(prompt)}
question = {json.dumps(question)}
"""


async def _run(*, bundle: str, evidence: dict[str, Any], pipe_run_mode: PipeRunMode = PipeRunMode.DRY) -> None:
    await PipelexMTHDSProtocol(pipe_run_mode=pipe_run_mode).execute(mthds_contents=[bundle], pipe_code="review", inputs={"evidence": evidence})


def _refusal_of(error: BaseException) -> UndeclaredPromptFileError:
    """The refusal a failed run reports, which is among the causes of the error the run raises."""
    cause: BaseException | None = error
    while cause is not None and not isinstance(cause, UndeclaredPromptFileError):
        cause = cause.__cause__
    assert cause is not None, f"The run failed for another reason: {error}"
    return cause


@pytest.mark.asyncio(loop_scope="class")
class TestDynamicInputFiles:
    @pytest.mark.parametrize("pipe_run_mode", [PipeRunMode.DRY, PipeRunMode.LIVE])
    @pytest.mark.parametrize(
        "bundle",
        [
            pytest.param(_llm(prompt="@evidence"), id="PipeLLM_prompt"),
            pytest.param(_llm(prompt="Review.", system_prompt="The evidence is $evidence"), id="PipeLLM_system_prompt"),
            pytest.param(_img_gen(prompt="Draw $evidence"), id="PipeImgGen_prompt"),
            pytest.param(_img_gen(prompt="Draw a parcel", negative_prompt="$evidence"), id="PipeImgGen_negative_prompt"),
            pytest.param(_judge(prompt="@evidence"), id="PipeJudge_prompt"),
            pytest.param(_judge(prompt="A parcel.", question="Does $evidence show damage?"), id="PipeJudge_question"),
        ],
    )
    async def test_an_image_is_refused_before_any_model_is_called(self, mocker: MockerFixture, bundle: str, pipe_run_mode: PipeRunMode) -> None:
        model_calls = [
            mocker.patch.object(content_generator_module, "llm_gen_text"),
            mocker.patch.object(ContentGenerator, "make_single_image"),
            mocker.patch.object(ContentGenerator, "make_judgment_answers"),
        ]

        with pytest.raises(PipelineExecutionError) as exc_info:
            await _run(bundle=bundle, evidence=_IMAGE, pipe_run_mode=pipe_run_mode)

        refusal = _refusal_of(exc_info.value)
        assert refusal.resolve_error_code() == CoreCode.METHOD_INPUT_CONCEPT_MISMATCH
        assert "'evidence'" in str(refusal)
        assert "declare 'evidence' as `Image`" in str(refusal)
        assert _IMAGE_URL not in str(refusal)
        for model_call in model_calls:
            model_call.assert_not_called()

    @pytest.mark.parametrize(
        ("bundle", "evidence", "expected_fragment"),
        [
            pytest.param(_llm(prompt="$evidence"), _DOCUMENT, "declare 'evidence' as `Document`", id="PipeLLM"),
            pytest.param(_judge(prompt="$evidence"), _DOCUMENT, "declare 'evidence' as `Document`", id="PipeJudge"),
            pytest.param(
                _judge(prompt="A parcel.", question="Is $evidence signed?"),
                _DOCUMENT,
                "never a question, so read it in `prompt`",
                id="PipeJudge_question",
            ),
            pytest.param(_img_gen(prompt="$evidence"), _DOCUMENT, "receives images only", id="PipeImgGen"),
            pytest.param(_llm(prompt="$evidence.form"), _CLAIM, "declare 'evidence' as `dynamic_files.Claim`", id="field_of_a_structure"),
        ],
    )
    async def test_a_document_is_refused_with_its_remedy(self, bundle: str, evidence: dict[str, Any], expected_fragment: str) -> None:
        with pytest.raises(PipelineExecutionError) as exc_info:
            await _run(bundle=bundle, evidence=evidence)

        assert expected_fragment in str(_refusal_of(exc_info.value))

    async def test_the_refusal_reports_the_input_and_what_to_declare(self) -> None:
        with pytest.raises(PipelexError) as exc_info:
            await _run(bundle=_llm(prompt="@evidence"), evidence=_IMAGE)

        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.METHOD_INPUT_CONCEPT_MISMATCH
        assert problem.params is not None
        assert problem.params.model_dump(exclude_none=True) == {
            "pipe": "review",
            "input": "evidence",
            "declared": "native.Dynamic",
            "expected": ["native.Image"],
        }

    @pytest.mark.parametrize("bundle", [_llm(prompt="@evidence"), _img_gen(prompt="Draw $evidence"), _judge(prompt="@evidence")])
    async def test_an_input_holding_no_file_runs(self, bundle: str) -> None:
        await _run(bundle=bundle, evidence=_TEXT)

    async def test_a_compose_template_prints_the_file_as_text(self) -> None:
        """A PipeCompose writes a text and calls no model, so a file printed in it is legitimate."""
        bundle = f"""{_HEADER}
[pipe.review]
type = "PipeCompose"
description = "Write about the evidence"
inputs = {{ evidence = "Dynamic" }}
output = "Text"
template = "See $evidence"
"""
        response = await PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE).execute(
            mthds_contents=[bundle], pipe_code="review", inputs={"evidence": _IMAGE}
        )

        assert response.pipe_output is not None
        assert _IMAGE_URL in response.pipe_output.main_stuff_as_str

    async def test_a_prompt_reading_only_the_text_of_the_file_runs(self, mocker: MockerFixture) -> None:
        render_spy = mocker.spy(content_generator_module, "render_llm_prompt")

        await _run(bundle=_llm(prompt="{% if evidence %}Seen: {{ evidence.caption }}{% endif %}"), evidence=_IMAGE)

        llm_prompt = render_spy.spy_return
        assert isinstance(llm_prompt, LLMPrompt)
        assert llm_prompt.user_text == "Seen: A crushed corner"
