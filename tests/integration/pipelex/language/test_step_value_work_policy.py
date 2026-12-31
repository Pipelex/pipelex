"""A value a step makes or types again, whose text the work policy refuses to search for its pattern.

No input names it, so the run ends with the policy's own refusal, as when the policy refuses any other work of a step.
"""

# No `from __future__ import annotations`: the function a `PipeFunc` calls has its annotations read when it is bound.
from collections.abc import AsyncGenerator, Callable
from typing import Any

import pytest
import pytest_asyncio
from mthds.protocol.problem.registry import CoreCode, RetryVerdict
from pydantic import ValidationError, create_model
from pytest_mock import MockerFixture

from pipelex.base_exceptions import PipelexError
from pipelex.cogt.content_generation.exceptions import DryRunObjectFidelityError
from pipelex.cogt.content_generation.object_revalidation import revalidate_leaf_data
from pipelex.cogt.llm.structured_output import StructureMethod
from pipelex.core.concepts.contract_fact_projection import constrained_annotation
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.text_content import TextContent
from pipelex.errors.problem import PipelexProblem, ProblemView
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.interpreter_hub import clear_current_library, get_current_library_id_or_none, get_library_manager
from pipelex.language.contract_facts import ContractFactKey, PatternSearchBudget, charging_pattern_searches_to
from pipelex.pipe_run.exceptions import PipeJobError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.pipeline.validate_bundle import validate_bundle
from pipelex.runtime_bridge.primitives.hydration import hydrate_working_memory
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.registries.func_registry import pipe_func
from pipelex.system.work_policy import WorkMeasure, WorkPlace
from tests.helpers import google_structured_request
from tests.helpers.recording_work_policy import REFUSAL, recording_work_policy
from tests.helpers.structured_transport import HttpClients, StubTransport, make_google_worker

_MODULE = "tests.integration.pipelex.language.test_step_value_work_policy"
_LIMIT = 10
_LIMITS = {WorkPlace.PATTERN_SEARCH: _LIMIT}
_WITHIN = "a" * _LIMIT
_PAST = "a" * (_LIMIT + 1)
_BROKEN = "ABC"
"""A text the policy lets be searched, which does not match the pattern."""

_MTHDS = f"""
domain = "step_values_test"
description = "Steps that make notes whose words follow a pattern"
main_pipe = "construct_note"

[concept.Note]
description = "A note"

[concept.Note.structure]
word = {{ type = "text", description = "The word", required = true, pattern = "^[a-z]+$" }}

[concept.Sheet]
description = "A sheet"

[concept.Sheet.structure]
word = {{ type = "concept", concept_ref = "native.Text", description = "The word", required = true, pattern = "^[a-z]+$" }}

[pipe.construct_note]
type = "PipeCompose"
description = "Build a note from a text"
inputs = {{ free = "Text" }}
output = "Note"

[pipe.construct_note.construct]
word = {{ from = "free" }}

[pipe.combine_sheet]
type = "PipeParallel"
description = "Combine a text into a sheet"
inputs = {{ free = "Text" }}
output = "Sheet"
branches = [{{ pipe = "copy_word", result = "word" }}]

[pipe.copy_word]
type = "PipeCompose"
description = "Copy a text"
inputs = {{ free = "Text" }}
output = "Text"
template = "$free"

[pipe.call_function]
type = "PipeFunc"
description = "Build a note in a function"
inputs = {{ free = "Text" }}
output = "Text"
function_name = "{_MODULE}.step_values_build_note"

[pipe.write_note]
type = "PipeLLM"
description = "Write a note"
inputs = {{ free = "Text" }}
output = "Note"
prompt = "Write a note about $free"

[pipe.write_notes]
type = "PipeLLM"
description = "Write notes"
inputs = {{ free = "Text" }}
output = "Note[]"
prompt = "Write notes about $free"
"""

_COPY_MTHDS = """
domain = "copied_note_test"
description = "A note whose word follows a pattern"
main_pipe = "copy_note"

[concept.Note]
description = "A note"

[concept.Note.structure]
word = { type = "text", description = "The word", required = true, pattern = "^[a-z]+$" }

[pipe.copy_note]
type = "PipeCompose"
description = "Copy the note"
inputs = { note = "Note" }
output = "Text"
template = "$note"
"""

_BuiltNote = create_model("_BuiltNote", word=(constrained_annotation(annotation=str, facts={ContractFactKey.PATTERN: "^[a-z]+$"}), ...))


@pipe_func()
def step_values_build_note(working_memory: WorkingMemory) -> TextContent:
    note = _BuiltNote.model_validate({"word": working_memory.get_stuff_as_str(name="free")})
    return TextContent(text=note.model_dump()["word"])


async def _failure_of_run(*, pipe_code: str, free: str) -> PipelexProblem:
    """The problem a caller reads of the run of one step, given or answered a text its value then holds."""
    runner = PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE)
    with pytest.raises(PipelexError) as exc_info:
        await runner.execute(mthds_contents=[_MTHDS], pipe_code=pipe_code, inputs={"free": free})
    return exc_info.value.to_problem(view=ProblemView.CALLER)


def _assert_is_the_policys_refusal(*, problem: PipelexProblem) -> None:
    assert problem.code == PipelexErrorCode.DEPLOYMENT_WORK_REFUSED
    assert problem.retry == RetryVerdict.NO
    assert problem.params is not None
    assert problem.params.as_wire() == {"place": WorkPlace.PATTERN_SEARCH, "reason": REFUSAL.reason, "advice": REFUSAL.advice}
    assert REFUSAL.reason in problem.detail
    assert REFUSAL.advice in problem.detail
    assert _PAST not in problem.model_dump_json()


def _note_answer(word: str, /) -> dict[str, Any]:
    return {"word": word}


def _notes_answer(word: str, /) -> dict[str, Any]:
    return {"items": [_note_answer(_WITHIN), _note_answer(word)]}


@pytest_asyncio.fixture(loop_scope="function")
async def loaded_method() -> AsyncGenerator[None, None]:
    """The method loaded and current, as where a run's memory is typed again."""
    await validate_bundle(mthds_contents=[_COPY_MTHDS])
    yield
    library_id = get_current_library_id_or_none()
    if library_id is not None:
        get_library_manager().teardown(library_id=library_id)
        clear_current_library()


def _memory_raw(*, word: str) -> dict[str, Any]:
    return {"root": {"note": {"stuff_code": "note", "concept": "copied_note_test.Note", "content": {"word": word}}}, "aliases": {}}


@pytest.mark.asyncio(loop_scope="function")
class TestStepValueWorkPolicy:
    @pytest.mark.parametrize("pipe_code", ["construct_note", "combine_sheet", "call_function"])
    async def test_a_value_a_step_builds_ends_the_run_with_the_refusal_of_the_policy(self, pipe_code: str) -> None:
        with recording_work_policy(limits=_LIMITS, limited_measure=WorkMeasure.CHARACTERS):
            problem = await _failure_of_run(pipe_code=pipe_code, free=_PAST)
        _assert_is_the_policys_refusal(problem=problem)

    @pytest.mark.parametrize(
        ("pipe_code", "expected_code"),
        [
            ("construct_note", CoreCode.PIPE_OUTPUT_INVALID),
            ("combine_sheet", CoreCode.PIPE_OUTPUT_INVALID),
            ("call_function", CoreCode.PIPE_FUNCTION_RAISED),
        ],
    )
    async def test_a_value_breaking_its_pattern_keeps_the_error_of_its_step(self, pipe_code: str, expected_code: CoreCode) -> None:
        with recording_work_policy(limits=_LIMITS, limited_measure=WorkMeasure.CHARACTERS):
            problem = await _failure_of_run(pipe_code=pipe_code, free=_BROKEN)
        assert problem.code == expected_code

    @pytest.mark.parametrize(
        ("pipe_code", "answer_of"),
        [
            pytest.param("write_note", _note_answer, id="object"),
            pytest.param("write_notes", _notes_answer, id="list"),
        ],
    )
    @pytest.mark.parametrize(("word", "is_refused_by_policy"), [(_PAST, True), (_BROKEN, False)])
    async def test_a_model_is_asked_again_for_a_broken_pattern_and_never_for_a_refused_text(
        self,
        mocker: MockerFixture,
        pipe_code: str,
        answer_of: Callable[[str], dict[str, Any]],
        word: str,
        is_refused_by_policy: bool,
    ) -> None:
        structure_method = StructureMethod.INSTRUCTOR_GENAI_TOOLS

        def make_answer(body: dict[str, Any]) -> dict[str, Any]:
            schema_name = body["tools"][0]["functionDeclarations"][0]["name"]
            response = google_structured_request.make_response(structure_method=structure_method, schema_name=schema_name, payload=answer_of(word))
            return response.model_dump(mode="json", by_alias=True, exclude_none=True)

        transport = StubTransport(make_answer=make_answer)
        async with transport.make_httpx_client() as httpx_client, transport.make_httpx2_client() as httpx2_client:
            worker = make_google_worker(mocker, structure_method, HttpClients(httpx_client=httpx_client, httpx2_client=httpx2_client))
            # The job is prepared already, and the stand-in for the model has no price to prepare it with
            mocker.patch.object(worker, "_before_job")
            mocker.patch.object(worker.inference_model, "backend_name", "google")
            mocker.patch("pipelex.cogt.content_generation.llm_generate.get_llm_worker", return_value=worker)
            with recording_work_policy(limits=_LIMITS, limited_measure=WorkMeasure.CHARACTERS):
                problem = await _failure_of_run(pipe_code=pipe_code, free="anything")
        if is_refused_by_policy:
            _assert_is_the_policys_refusal(problem=problem)
            assert len(transport.bodies) == 1
        else:
            assert problem.code == CoreCode.MODEL_OUTPUT_SCHEMA_MISMATCH
            assert len(transport.bodies) > 1

    @pytest.mark.usefixtures("loaded_method")
    async def test_a_value_typed_again_is_refused_by_the_policy_itself(self) -> None:
        with recording_work_policy(limits=_LIMITS, limited_measure=WorkMeasure.CHARACTERS):
            assert hydrate_working_memory(_memory_raw(word=_WITHIN)).get_stuff(name="note") is not None
            with pytest.raises(WorkRefusedError) as exc_info:
                hydrate_working_memory(_memory_raw(word=_PAST))
            with pytest.raises(PipeJobError, match="'note': word"):
                hydrate_working_memory(_memory_raw(word=_BROKEN))
        assert (exc_info.value.reason, exc_info.value.advice) == (REFUSAL.reason, REFUSAL.advice)

    async def test_a_leafs_object_is_refused_by_the_policy_and_a_mock_by_its_class(self) -> None:
        """What a model wrote crossed a worker's boundary as data, and a dry run's mock takes the same path."""
        with recording_work_policy(limits=_LIMITS, limited_measure=WorkMeasure.CHARACTERS):
            with pytest.raises(WorkRefusedError):
                revalidate_leaf_data({"word": _PAST}, object_class=_BuiltNote, is_mock_built=False)
            with pytest.raises(DryRunObjectFidelityError):
                revalidate_leaf_data({"word": _PAST}, object_class=_BuiltNote, is_mock_built=True)

    async def test_the_innermost_budget_decides_who_refuses_the_text(self) -> None:
        """An input read, or a default checked, while a step's value is built is refused by its class, which names its field."""
        step_budget = PatternSearchBudget.for_output(lets_work_refusals_out=True)
        with recording_work_policy(limits=_LIMITS, limited_measure=WorkMeasure.CHARACTERS), charging_pattern_searches_to(budget=step_budget):
            with pytest.raises(WorkRefusedError):
                _BuiltNote.model_validate({"word": _PAST})
            with charging_pattern_searches_to(budget=PatternSearchBudget.for_input()), pytest.raises(ValidationError, match="word"):
                _BuiltNote.model_validate({"word": _PAST})
