from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from mthds.protocol.problem.models import ProblemLocation
from mthds.protocol.problem.registry import CoreCode
from pydantic import ValidationError, create_model

from pipelex.base_exceptions import PipelexError
from pipelex.cogt.content_generation.dry_run_factory import DryRunFactory
from pipelex.cogt.content_generation.schema_to_model_factory import SchemaToModelFactory
from pipelex.core.concepts.contract_fact_projection import constrained_annotation
from pipelex.errors.problem import ProblemView
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.interpreter_hub import clear_current_library, get_current_library_id_or_none, get_library_manager
from pipelex.language.contract_facts import (
    ContractFactKey,
    FactSiteType,
    PatternSearchBudget,
    charging_pattern_searches_to,
    constraint_break_message,
    value_findings,
)
from pipelex.pipe_run.exceptions import PipeJobError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.pipeline.validate_bundle import validate_bundle
from pipelex.runtime_bridge.primitives.hydration import hydrate_working_memory
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.work_policy import WorkMeasure, WorkPlace, scoped_run_work_policy
from tests.helpers.pattern_search_clock import SearchClock
from tests.helpers.recording_work_policy import REFUSAL, RecordingWorkPolicy, recording_work_policy

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

    from pytest_mock import MockerFixture

    from pipelex.errors.problem import PipelexProblem

_LIMIT = 10
_LIMITS = {WorkPlace.PATTERN_SEARCH: _LIMIT}
_FACTS: dict[str, Any] = {ContractFactKey.PATTERN: "^[a-z]+$"}
_WITHIN = "a" * _LIMIT
_PAST = "a" * (_LIMIT + 1)
_REFUSED = f"{REFUSAL.reason} {REFUSAL.advice}"

_NOTES_MTHDS = """
domain = "searched_notes_test"
description = "Notes whose words follow a pattern"
main_pipe = "read_notes"

[concept.Note]
description = "A note"

[concept.Note.structure]
word = { type = "text", description = "The word", required = true, pattern = "^[a-z]+$" }

[pipe.read_notes]
type = "PipeCompose"
description = "Read the notes"
inputs = { plain = { concept = "Text", pattern = "^[a-z]+$" }, note = "Note", notes = "Note[]", free = "Text" }
output = "Text"
template = "$plain $note.word $notes $free"
"""
_NOTE = "searched_notes_test.Note"
_INPUTS: dict[str, Any] = {"plain": "abc", "note": {"word": "abc"}, "notes": [{"word": "abc"}], "free": "abc"}


def _searched_characters(*, policy: RecordingWorkPolicy) -> list[int]:
    return policy.amounts_at(place=WorkPlace.PATTERN_SEARCH, measure=WorkMeasure.CHARACTERS)


async def _refusal_of_run(*, inputs: dict[str, Any]) -> PipelexProblem:
    """The problem a caller reads of a run whose inputs, those given replacing the accepted ones, are refused."""
    runner = PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE)
    with pytest.raises(PipelexError) as exc_info:
        await runner.execute(mthds_contents=[_NOTES_MTHDS], inputs={**_INPUTS, **inputs})
    return exc_info.value.to_problem(view=ProblemView.CALLER)


@pytest.fixture
def restored_library() -> Generator[None, None, None]:
    """Tear down the library a validation leaves open."""
    yield
    library_id = get_current_library_id_or_none()
    if library_id is not None:
        get_library_manager().teardown(library_id=library_id)
        clear_current_library()


class TestPatternSearchWorkPolicy:
    def test_the_policy_is_asked_with_the_characters_of_each_text(self) -> None:
        with recording_work_policy(limits=_LIMITS) as policy:
            assert constraint_break_message(value="ab", facts=_FACTS) is None
            assert constraint_break_message(value=_WITHIN, facts=_FACTS) is None
            message = constraint_break_message(value=_PAST, facts=_FACTS)
        assert _searched_characters(policy=policy) == [2, _LIMIT, _LIMIT + 1]
        assert message is not None
        assert message.endswith(f"could not be checked against the pattern '^[a-z]+$': {_REFUSED}")

    def test_with_no_policy_a_long_text_has_the_verdict_of_its_pattern(self) -> None:
        assert constraint_break_message(value="a" * 200_000, facts=_FACTS) is None
        message = constraint_break_message(value="a" * 200_000 + "1", facts=_FACTS)
        assert message is not None
        assert "does not match the pattern" in message

    def test_only_a_text_about_to_be_searched_is_asked_about(self) -> None:
        """A site without a pattern asks nothing, nor does a text its length already refuses."""
        with recording_work_policy(limits=_LIMITS) as policy:
            assert constraint_break_message(value=_PAST, facts={ContractFactKey.MIN_LENGTH: 1}) is None
            message = constraint_break_message(value=_PAST, facts={**_FACTS, ContractFactKey.MAX_LENGTH: 3})
        assert message is not None
        assert "holds more than 3 characters" in message
        assert _searched_characters(policy=policy) == []

    def test_a_refused_text_spends_no_search_time(self, mocker: MockerFixture) -> None:
        clock = SearchClock.install(mocker=mocker)
        budget = PatternSearchBudget(seconds=1.0, holder="the values of one input")
        with recording_work_policy(limits=_LIMITS), charging_pattern_searches_to(budget=budget):
            assert constraint_break_message(value=_PAST, facts=_FACTS) is not None
            assert budget.remaining == 1.0
            assert clock.searched_texts == []
            assert constraint_break_message(value="ab", facts=_FACTS) is None
        assert clock.searched_texts == ["ab"]

    @pytest.mark.parametrize("text", ["ab", _PAST])
    def test_a_spent_budget_is_reported_as_it_is_without_the_policy(self, text: str) -> None:
        """No search is made once the budget is spent, so nothing is asked and the refusal names the budget."""
        budget = PatternSearchBudget(seconds=0, holder="the values of one input")
        without_policy = constraint_break_message(value=text, facts=_FACTS, pattern_budget=budget)
        with recording_work_policy(limits=_LIMITS) as policy:
            assert constraint_break_message(value=text, facts=_FACTS, pattern_budget=budget) == without_policy
            with charging_pattern_searches_to(budget=budget):
                assert constraint_break_message(value=text, facts=_FACTS) == without_policy
        assert without_policy is not None
        assert "the values of one input share were spent" in without_policy
        assert _searched_characters(policy=policy) == []

    def test_an_example_and_a_default_are_refused_in_the_words_of_the_policy(self) -> None:
        with recording_work_policy(limits=_LIMITS):
            findings = value_findings(facts={**_FACTS, ContractFactKey.EXAMPLES: [_PAST]}, site_type=FactSiteType.TEXT, default_value=_PAST)
        assert [finding.fact for finding in findings] == [ContractFactKey.EXAMPLES, ContractFactKey.PATTERN]
        assert all(finding.message.endswith(_REFUSED) for finding in findings)

    def test_a_field_is_named_by_the_class_that_validates_it(self) -> None:
        """The annotation of a structure's field, and the class rebuilt from its schema, each refuse the text for its field."""
        schema = {
            "title": "Note",
            "type": "object",
            "properties": {"word": {"title": "Word", "type": "string", "pattern": "^[a-z]+$"}},
            "required": ["word"],
        }
        rebuilt_class = SchemaToModelFactory.make_from_json_schema(schema=schema, class_name="Note")
        authored_class = create_model("Note", word=(constrained_annotation(annotation=str, facts=_FACTS), ...))
        for note_class in (rebuilt_class, authored_class):
            with recording_work_policy(limits=_LIMITS):
                note_class.model_validate({"word": _WITHIN})
                with pytest.raises(ValidationError, match="could not be checked against the pattern") as exc_info:
                    note_class.model_validate({"word": _PAST})
            assert [error["loc"] for error in exc_info.value.errors()] == [("word",)]
            assert _REFUSED in str(exc_info.value)

    def test_a_mock_text_the_policy_refuses_is_never_searched(self, mocker: MockerFixture) -> None:
        """The dry run asks before it tries a text it drew, as before it checks a value, and still gives the site a mock."""
        clock = SearchClock.install(mocker=mocker)
        note_class = create_model(
            "Note", word=(constrained_annotation(annotation=str, facts={**_FACTS, ContractFactKey.MIN_LENGTH: _LIMIT * 2}), ...)
        )
        with recording_work_policy(limits=_LIMITS) as policy:
            note = DryRunFactory.make_dry_run_factory(note_class).build(factory_use_construct=True)
        assert len(note.model_dump()["word"]) >= _LIMIT * 2
        assert max(_searched_characters(policy=policy)) > _LIMIT
        assert all(len(text) <= _LIMIT for text in clock.searched_texts)

    def test_workflow_code_asks_the_policy_of_its_run_alone(self, mocker: MockerFixture) -> None:
        mocker.patch("pipelex.system.work_policy.get_workflow_execution", return_value=mocker.MagicMock())
        run_policy = RecordingWorkPolicy(limits=_LIMITS)
        with recording_work_policy(limits={WorkPlace.PATTERN_SEARCH: 0}) as process_policy:
            assert constraint_break_message(value=_PAST, facts=_FACTS) is None
            with scoped_run_work_policy(policy=run_policy):
                assert constraint_break_message(value=_PAST, facts=_FACTS) is not None
        assert _searched_characters(policy=run_policy) == [_LIMIT + 1]
        assert process_policy.requests == []

    @pytest.mark.asyncio(loop_scope="function")
    @pytest.mark.usefixtures("restored_library")
    @pytest.mark.parametrize(
        ("inputs", "refused_input", "field"),
        [
            pytest.param({"plain": _PAST}, "plain", "text", id="direct"),
            pytest.param({"plain": {"concept": "Text", "content": _PAST}}, "plain", "text", id="direct in its envelope"),
            pytest.param({"note": {"word": _PAST}}, "note", "word", id="structured"),
            pytest.param({"note": {"concept": _NOTE, "content": {"word": _PAST}}}, "note", "word", id="structured in its envelope"),
            pytest.param({"notes": [{"word": "abc"}, {"word": _PAST}]}, "notes", "word", id="item"),
            pytest.param({"notes": {"concept": _NOTE, "content": [{"word": "abc"}, {"word": _PAST}]}}, "notes", "word", id="item in its envelope"),
        ],
    )
    async def test_a_run_input_is_refused_naming_it_in_the_words_of_the_policy(self, inputs: dict[str, Any], refused_input: str, field: str) -> None:
        """The caller reads the input and the field as for any other constraint, and the policy's reason and advice beside them."""
        with recording_work_policy(limits=_LIMITS):
            problem = await _refusal_of_run(inputs=inputs)
        assert problem.code == CoreCode.INPUT_INVALID
        assert problem.params is not None
        assert problem.params.as_wire() == {"input": refused_input, "field": field}
        assert problem.errors is not None
        (item,) = problem.errors
        assert item.code == PipelexErrorCode.DEPLOYMENT_WORK_REFUSED
        assert item.params is not None
        assert item.params.as_wire() == {"place": WorkPlace.PATTERN_SEARCH, "reason": REFUSAL.reason, "advice": REFUSAL.advice}
        assert _REFUSED in item.detail
        assert item.location == ProblemLocation(input=refused_input, field=field)
        assert _PAST not in problem.model_dump_json()

    @pytest.mark.asyncio(loop_scope="function")
    @pytest.mark.usefixtures("restored_library")
    async def test_a_row_of_a_table_is_refused_in_the_words_of_the_policy(self, tmp_path: Path) -> None:
        table_path = tmp_path / "notes.csv"
        table_path.write_text(f"word\nabc\n{_PAST}\n", encoding="utf-8")
        with recording_work_policy(limits=_LIMITS):
            problem = await _refusal_of_run(inputs={"notes": {"url": str(table_path)}})
        assert problem.code == CoreCode.INPUT_INVALID
        assert problem.params is not None
        assert problem.params.as_wire() == {"input": "notes", "field": "word"}
        assert problem.errors is not None
        assert [(item.code, item.location) for item in problem.errors] == [(PipelexErrorCode.DEPLOYMENT_WORK_REFUSED, ProblemLocation(field="word"))]

    @pytest.mark.asyncio(loop_scope="function")
    @pytest.mark.usefixtures("restored_library")
    @pytest.mark.parametrize("inputs", [{"plain": "ABC"}, {"note": {"word": "ABC"}}, {"notes": [{"word": "ABC"}]}])
    async def test_any_other_broken_constraint_names_the_input_and_the_field_alone(self, inputs: dict[str, Any]) -> None:
        """The reason of any other break may hold the pattern or the text, so the caller's problem lists nothing of it."""
        with recording_work_policy(limits=_LIMITS):
            problem = await _refusal_of_run(inputs=inputs)
        assert problem.code == CoreCode.INPUT_INVALID
        assert problem.errors is None
        assert "ABC" not in problem.model_dump_json()

    @pytest.mark.asyncio(loop_scope="function")
    @pytest.mark.usefixtures("restored_library")
    async def test_an_input_without_a_pattern_is_never_refused(self) -> None:
        runner = PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE)
        with recording_work_policy(limits=_LIMITS):
            assert (await runner.execute(mthds_contents=[_NOTES_MTHDS], inputs={**_INPUTS, "free": "a" * 500})).pipe_output is not None

    @pytest.mark.asyncio(loop_scope="function")
    @pytest.mark.usefixtures("restored_library")
    async def test_a_value_typed_again_is_refused_naming_it(self) -> None:
        await validate_bundle(mthds_contents=[_NOTES_MTHDS])
        raw_note = {"stuff_code": "note", "concept": "searched_notes_test.Note", "content": {"word": _PAST}}
        with recording_work_policy(limits=_LIMITS), pytest.raises(PipeJobError, match="'note': word"):
            hydrate_working_memory({"root": {"note": raw_note}, "aliases": {}})
