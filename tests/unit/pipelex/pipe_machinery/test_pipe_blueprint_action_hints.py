"""A pipe's `action` and its own `hints` table (spec: mthds-format.md, "What a Step Does"; intent-hints.md, "Hints on a Pipe")."""

import pytest
from pydantic import ValidationError

from pipelex.pipe_operators.llm.pipe_llm_blueprint import PipeLLMBlueprint


def _pipe(**kwargs: object) -> PipeLLMBlueprint:
    return PipeLLMBlueprint.model_validate({"type": "PipeLLM", "description": "Read the NDA", "output": "Text", "prompt": "Read it", **kwargs})


class TestPipeActionAndHints:
    def test_action_and_hints_ride_the_blueprint_after_activity(self):
        blueprint = _pipe(activity="Reading the NDA", action="Read the NDA", hints={"task": "extraction", "stage": "intake"})
        dumped = blueprint.model_dump()
        assert dumped["action"] == "Read the NDA"
        # Sorted by key, as every map whose keys the schema does not fix.
        assert list(dumped["hints"]) == ["stage", "task"]
        keys = list(dumped)
        assert keys.index("action") == keys.index("activity") + 1
        assert keys.index("hints") == keys.index("action") + 1

    def test_a_pipe_stating_neither_keeps_its_serialized_shape(self):
        dumped = _pipe().model_dump()
        assert "action" not in dumped
        assert "hints" not in dumped

    def test_an_empty_hints_table_is_no_hints(self):
        assert "hints" not in _pipe(hints={}).model_dump()

    @pytest.mark.parametrize("action", ["", "Read the NDA\nthen sign it"])
    def test_an_empty_or_multiline_action_is_refused(self, action: str):
        with pytest.raises(ValidationError):
            _pipe(action=action)

    def test_an_unknown_pipe_word_is_accepted(self):
        """Hints are non-normative: an unknown word is warned about by the lint, never refused."""
        assert _pipe(hints={"stage": "wrapping_up"}).hints == {"stage": "wrapping_up"}
