from typing import Any

import pytest

from pipelex.core.concepts.choice_options import ChoiceOptionTable, ChoiceOptionValue
from pipelex.core.concepts.concept_meaning_facts import ConceptFieldFacts, ConceptMeaningFacts
from pipelex.language.contract_facts import Tone


class TestConceptMeaningFacts:
    def test_stating_nothing_makes_no_facts(self) -> None:
        """A concept stating nothing, its fields included, has no facts at all, rather than a model of empty members."""
        silent_field = ConceptFieldFacts.make(hints={}, unit=None, choices=None)
        assert silent_field is None
        assert ConceptMeaningFacts.make(hints=None, unit=None, fields={"summary": silent_field}) is None
        assert ConceptMeaningFacts.make(hints={}, unit=None, fields=None) is None

    @pytest.mark.parametrize(
        ("choices", "expected_choices"),
        [
            (["low", "high"], [{"value": "low"}, {"value": "high"}]),
            (
                [ChoiceOptionTable(value="low", label="Low", tone=Tone.CAUTION), ChoiceOptionTable(value="high", description="Plenty")],
                [{"value": "low", "label": "Low", "tone": "caution"}, {"value": "high", "description": "Plenty"}],
            ),
        ],
        ids=["string_options", "option_tables"],
    )
    def test_members_hold_only_what_is_stated(self, choices: list[ChoiceOptionValue], expected_choices: list[dict[str, Any]]) -> None:
        """Every member, and every word of an option, is present only when stated, in declaration order."""
        facts = ConceptMeaningFacts.make(
            hints={"part": "outcome"},
            unit=None,
            fields={
                "level": ConceptFieldFacts.make(hints=None, unit=None, choices=choices),
                "remark": ConceptFieldFacts.make(hints=None, unit=None, choices=None),
                "cost": ConceptFieldFacts.make(hints={"part": "evidence"}, unit="USD", choices=None),
            },
        )
        assert facts is not None
        members = facts.registry_members()
        assert members == {
            "hints": {"part": "outcome"},
            "fields": {"level": {"choices": expected_choices}, "cost": {"hints": {"part": "evidence"}, "unit": "USD"}},
        }
        assert list(members["fields"]) == ["level", "cost"]
