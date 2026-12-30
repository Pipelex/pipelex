from typing import Any, cast

import pytest
from pydantic import create_model
from pytest_mock import MockerFixture

from pipelex.core.pipes.inputs import input_contract_check
from pipelex.core.pipes.inputs.input_contract_check import (
    UNREAD_VALUE_MESSAGE,
    InputContractBreak,
    InputContractCheck,
    InputContractSlot,
    check_input_contracts_with_texts,
    find_input_contract_break,
    make_input_contract_check,
)
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.stuffs.number_content import NumberContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.language.contract_facts import PatternSearchBudget
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.work_policy import WorkMeasure, WorkPlace
from pipelex.tools.uri.uri_read_scope import UriReference
from tests.helpers.recording_work_policy import REFUSAL, recording_work_policy

_STORED_URL = "pipelex-storage://org/runs/run_1/code.txt"


def _reference() -> TextContent:
    return TextContent.model_validate({"url": _STORED_URL, "size": 3, "mime_type": "text/plain", "preview": ""})


def _check(*, values: list[TextContent | NumberContent], facts: dict[str, Any], stored: bool = False) -> InputContractCheck:
    uri_references = [UriReference(uri=_STORED_URL, position="code", input_name="code")] if stored else []
    return InputContractCheck(uri_references=uri_references, slots={"code": InputContractSlot(contract_facts=facts, values=values)})


class TestInputContractCheck:
    @pytest.mark.parametrize(
        ("values", "texts", "expected"),
        [
            pytest.param([TextContent(text="AB")], [], InputContractBreak(input_name="code", message="", field="text"), id="inline-broken"),
            pytest.param([TextContent(text="ABC")], [], None, id="inline-honoured"),
            pytest.param([_reference()], ["AB"], InputContractBreak(input_name="code", message="", field="text"), id="stored-broken"),
            pytest.param([_reference()], ["ABC"], None, id="stored-honoured"),
        ],
    )
    def test_each_value_is_checked_as_its_real_value(
        self, values: list[TextContent | NumberContent], texts: list[str], expected: InputContractBreak | None
    ) -> None:
        """A stored value is checked as the text the leaf read for it, an inline one as it is."""
        found_break = find_input_contract_break(check=_check(values=values, facts={"min_length": 3}, stored=bool(texts)), texts=texts)

        if expected is None:
            assert found_break is None
        else:
            assert found_break is not None
            assert (found_break.input_name, found_break.field) == (expected.input_name, expected.field)
            assert "fewer than 3 characters" in found_break.message

    def test_a_stored_value_whose_text_was_not_read_is_refused(self) -> None:
        """A value the check holds no text for is refused rather than let through unchecked."""
        found_break = find_input_contract_break(check=_check(values=[_reference()], facts={"min_length": 3}), texts=[])

        assert found_break == InputContractBreak(input_name="code", message=UNREAD_VALUE_MESSAGE, field="text")

    @pytest.mark.parametrize(("content", "texts"), [(TextContent(text="abcd"), []), (_reference(), ["abcd"])], ids=["inline", "stored"])
    def test_a_text_the_policy_refuses_to_search_carries_its_words(self, content: TextContent, texts: list[str]) -> None:
        """The policy's reason and advice travel with the verdict, which another process may read."""
        check = _check(values=[content], facts={"pattern": "^[a-z]+$"}, stored=bool(texts))
        with recording_work_policy(limits={WorkPlace.PATTERN_SEARCH: 3}, limited_measure=WorkMeasure.CHARACTERS):
            found_break = find_input_contract_break(check=check, texts=texts)

        assert found_break is not None
        assert (found_break.input_name, found_break.field, found_break.work_refusal) == ("code", "text", REFUSAL)
        assert InputContractBreak.model_validate_json(found_break.model_dump_json()) == found_break

    @pytest.mark.parametrize("text", ["ab", "ABC"], ids=["length", "pattern"])
    def test_any_other_broken_constraint_carries_no_refusal(self, text: str) -> None:
        check = _check(values=[TextContent(text=text)], facts={"min_length": 3, "pattern": "^[a-z]+$"})
        with recording_work_policy(limits={WorkPlace.PATTERN_SEARCH: 3}, limited_measure=WorkMeasure.CHARACTERS):
            found_break = find_input_contract_break(check=check, texts=[])

        assert found_break is not None
        assert found_break.work_refusal is None

    def test_a_number_names_its_number_field(self) -> None:
        found_break = find_input_contract_break(check=_check(values=[NumberContent(number=-1)], facts={"minimum": 0}), texts=[])

        assert found_break is not None
        assert found_break.field == "number"

    @pytest.mark.asyncio
    async def test_the_verdict_carries_the_texts_read_and_the_slots_share_the_run_budget(self) -> None:
        """The texts come back for the gate to keep, and a run budget already spent refuses a pattern as not checked."""
        check = InputContractCheck(
            uri_references=[UriReference(uri=_STORED_URL, position="code", input_name="code")],
            slots={"code": InputContractSlot(contract_facts={"pattern": "^[A-Z]+$"}, values=[_reference()])},
        )

        verdict = await check_input_contracts_with_texts(check=check, texts=["ABC"], run_budget=PatternSearchBudget(seconds=0, holder="test"))

        assert verdict.texts == ["ABC"]
        assert verdict.contract_break is not None
        assert "could not be checked against the pattern" in verdict.contract_break.message

    def test_the_check_crosses_a_payload_as_it_was(self) -> None:
        """A reference stays a reference across the wire, so the leaf reads it, and an inline value stays inline."""
        check = InputContractCheck(
            uri_references=[UriReference(uri=_STORED_URL, position="code", input_name="code")],
            slots={
                "code": InputContractSlot(contract_facts={"min_length": 3}, values=[_reference(), TextContent(text="ABC"), NumberContent(number=2)])
            },
        )

        read_back = InputContractCheck.model_validate_json(check.model_dump_json())

        values = read_back.slots["code"].values
        assert isinstance(values[0], TextContent)
        assert values[0].url == _STORED_URL
        assert not values[0].is_loaded
        assert isinstance(values[1], TextContent)
        assert values[1].text == "ABC"
        assert isinstance(values[2], NumberContent)

    def test_the_check_carries_plain_values_a_process_without_the_bundle_reads(self, mocker: MockerFixture) -> None:
        """A value of a class the bundle generated travels as a plain content, and a stored text loaded here travels as its text."""
        generated_text_class = create_model("probe__Tone", __base__=TextContent)
        generated_number_class = create_model("probe__Amount", __base__=NumberContent)
        loaded_text = TextContent(text="ABC")
        loaded_text.accept_storage(url=_STORED_URL, size=3, mime_type="text/plain", preview="ABC")
        roots: dict[str, Any] = {
            "tone": generated_text_class(text="calm"),
            "amount": generated_number_class(number=2),
            "code": loaded_text,
            "notes": _reference(),
        }
        stuff_spec = cast("StuffSpec", mocker.Mock(spec=StuffSpec, contract_facts={"min_length": 3}, choice_values=None))
        constrained_specs = dict.fromkeys(roots, stuff_spec)
        check = make_input_contract_check(roots=roots, constrained_specs=constrained_specs, uri_references=[])

        read_back = InputContractCheck.model_validate_json(check.model_dump_json())

        values = {input_name: slot.values[0] for input_name, slot in read_back.slots.items()}
        assert [type(value) for value in values.values()] == [TextContent, NumberContent, TextContent, TextContent]
        assert values["tone"] == TextContent(text="calm")
        assert values["amount"] == NumberContent(number=2)
        assert values["code"] == TextContent(text="ABC")
        notes = values["notes"]
        assert isinstance(notes, TextContent)
        assert notes.url == _STORED_URL
        assert not notes.is_loaded

    def test_a_text_given_again_is_checked_once_and_what_is_checked_is_stated(self, mocker: MockerFixture) -> None:
        """The same text meets the same verdict, so a slot holding it many times costs one check."""
        break_spy = mocker.spy(input_contract_check, "contract_break")
        values: list[TextContent | NumberContent] = [*[TextContent(text="ABC")] * 5, TextContent(text="ABCDE"), NumberContent(number=3)]

        with recording_work_policy() as policy:
            found_break = find_input_contract_break(check=_check(values=values, facts={"min_length": 3}), texts=[])

        assert found_break is None
        assert break_spy.call_count == 3
        assert policy.amounts_at(place=WorkPlace.INPUT_CONTRACT_CHECK, measure=WorkMeasure.ITEMS) == [1, 2, 3]
        assert policy.amounts_at(place=WorkPlace.INPUT_CONTRACT_CHECK, measure=WorkMeasure.CHARACTERS) == [3, 8, 8]

    def test_a_refused_check_raises_before_the_value_is_checked(self, mocker: MockerFixture) -> None:
        break_spy = mocker.spy(input_contract_check, "contract_break")

        with recording_work_policy(limits={WorkPlace.INPUT_CONTRACT_CHECK: 4}), pytest.raises(WorkRefusedError):
            find_input_contract_break(check=_check(values=[TextContent(text="ABCDE")], facts={"min_length": 3}), texts=[])

        break_spy.assert_not_called()

    def test_a_text_outside_the_options_is_refused_showing_them(self) -> None:
        values: list[TextContent | NumberContent] = [TextContent(text="low"), TextContent(text="high"), TextContent(text="medium")]
        check = InputContractCheck(uri_references=[], slots={"level": InputContractSlot(choice_values=["low", "high"], values=values)})

        found_break = find_input_contract_break(check=check, texts=[])

        assert found_break is not None
        assert "medium" in found_break.message
        assert "['low', 'high']" in found_break.message
