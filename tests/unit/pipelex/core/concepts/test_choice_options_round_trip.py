from typing import Any

import pytest
from kajson import kajson

from pipelex.core.concepts.choice_options import ChoiceOptionTable, OutcomeTable, parse_choices
from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint
from pipelex.core.concepts.exceptions import ContractFactInvalidError
from pipelex.language.contract_facts import ContractFactReason, Tone
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.mthds_parsing.pipelex_bundle_blueprint import PipelexBundleBlueprint
from pipelex.pipe_controllers.condition.pipe_condition_blueprint import PipeConditionBlueprint
from pipelex.pipe_machinery.pipe_blueprint import InputSlotBlueprint

_BUNDLE = """
domain = "link_checks"
description = "Check links, with options and outcomes that carry words for people"

[concept.LinkCheck]
description = "One checked link"

[concept.LinkCheck.structure]
url    = { type = "text", description = "The page's address", required = true, format = "uri" }
status = { type = "text", description = "What the check found", required = true, choices = [
  { value = "up", label = "Up", tone = "positive" },
  { value = "redirect", label = "Redirect", description = "The page moved.", tone = "caution" },
  { value = "down", label = "Down", tone = "negative" },
  "unknown",
] }

[pipe.route]
type = "PipeCondition"
description = "Route the check"
inputs = { check = "LinkCheck" }
output = "Text"
expression = "check.status"
outcomes = { up = { pipe = "report", label = "Report", tone = "positive" }, down = "report" }
default_outcome = { pipe = "fail", label = "Failed", tone = "negative" }

[pipe.report]
type = "PipeLLM"
description = "Report on the check"
inputs = { check = "LinkCheck", audience = { concept = "Text", choices = [{ value = "team", label = "The team", tone = "neutral" }, "client"] } }
output = "Text"
prompt = "Report on $check for $audience"
"""


def _round_trip(value: Any) -> Any:
    return kajson.loads(kajson.dumps(value))  # pyright: ignore[reportUnknownMemberType]


def _status_choices(bundle: PipelexBundleBlueprint) -> list[Any]:
    assert bundle.concept is not None
    link_check = bundle.concept["LinkCheck"]
    assert not isinstance(link_check, str)
    assert isinstance(link_check.structure, dict)
    status = link_check.structure["status"]
    assert isinstance(status, ConceptStructureBlueprint)
    assert status.choices is not None
    return status.choices


class TestChoiceOptionsRoundTrip:
    def test_a_structure_field_validated_anew_keeps_its_option_tables(self) -> None:
        first = ConceptStructureBlueprint.model_validate(
            {"type": "text", "description": "A status", "choices": [{"value": "up", "label": "Up", "tone": "positive"}, "down"]}
        )
        assert first.choices is not None

        again = ConceptStructureBlueprint.model_validate({"type": "text", "description": "A status", "choices": first.choices})

        assert again == first
        assert again.choices == [ChoiceOptionTable(value="up", label="Up", tone=Tone.POSITIVE), "down"]

    def test_a_built_option_carrying_no_word_is_read_as_its_value(self) -> None:
        assert parse_choices(raw=[ChoiceOptionTable(value="up"), "down"]) == ["up", "down"]

    def test_built_options_are_held_to_the_rules_of_authored_ones(self) -> None:
        with pytest.raises(ContractFactInvalidError) as exc_info:
            parse_choices(raw=[ChoiceOptionTable(value="up", label="Same"), ChoiceOptionTable(value="down", label="Same")])
        assert exc_info.value.reason == ContractFactReason.DUPLICATE_OPTION

        with pytest.raises(ContractFactInvalidError) as exc_info:
            parse_choices(raw=[ChoiceOptionTable(value="up", label="Up"), "up"])
        assert exc_info.value.reason == ContractFactReason.DUPLICATE_OPTION

    def test_a_bundle_with_option_and_outcome_tables_survives_kajson(self) -> None:
        """The Temporal worker decodes a run's bundle with kajson, which builds each nested option before its blueprint."""
        bundle = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=_BUNDLE)

        decoded = _round_trip(bundle)

        assert isinstance(decoded, PipelexBundleBlueprint)
        assert decoded.model_dump() == bundle.model_dump()
        assert _status_choices(decoded) == [
            ChoiceOptionTable(value="up", label="Up", tone=Tone.POSITIVE),
            ChoiceOptionTable(value="redirect", label="Redirect", description="The page moved.", tone=Tone.CAUTION),
            ChoiceOptionTable(value="down", label="Down", tone=Tone.NEGATIVE),
            "unknown",
        ]
        assert decoded.pipe is not None
        report = decoded.pipe["report"]
        audience = report.inputs["audience"] if report.inputs else None
        assert isinstance(audience, InputSlotBlueprint)
        assert audience.choices == [ChoiceOptionTable(value="team", label="The team", tone=Tone.NEUTRAL), "client"]
        route = decoded.pipe["route"]
        assert isinstance(route, PipeConditionBlueprint)
        assert route.outcomes["up"] == OutcomeTable(pipe="report", label="Report", tone=Tone.POSITIVE)
        assert route.default_outcome == OutcomeTable(pipe="fail", label="Failed", tone=Tone.NEGATIVE)
