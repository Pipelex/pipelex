"""A model spec declares the reasoning levels its provider accepts as the `reasoning_levels` valued constraint.

The value is a non-empty list of distinct words of the reasoning scale (`none`, `minimal`, `low`, `medium`, `high`,
`xhigh`, `max`); the spec reads it back in the scale's order, and a spec declaring nothing reads back None.
"""

from typing import Any

import pytest
from pydantic import ValidationError

from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.cogt.model_backends.constraints import ValuedConstraint
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.cogt.usage.cost_category import CostCategory


def _make_spec(*, valued_constraints: dict[ValuedConstraint, Any]) -> InferenceModelSpec:
    return InferenceModelSpec(
        backend_name="test",
        name="test-model",
        sdk="test_sdk",
        model_type=ModelType.LLM,
        model_id="test-model-id",
        outputs=["text"],
        costs={CostCategory.INPUT: 1.0, CostCategory.OUTPUT: 1.0},
        thinking_mode=ThinkingMode.ADAPTIVE,
        max_tokens=None,
        max_prompt_images=None,
        valued_constraints=valued_constraints,
    )


class TestModelSpecReasoningLevels:
    def test_a_model_declaring_nothing_reads_back_none(self) -> None:
        assert _make_spec(valued_constraints={}).reasoning_levels is None

    @pytest.mark.parametrize(
        ("declared", "expected"),
        [
            (["low", "medium", "high"], ("low", "medium", "high")),
            (["high", "low", "xhigh", "medium"], ("low", "medium", "high", "xhigh")),
            (["max", "xhigh", "high", "medium", "low"], ("low", "medium", "high", "xhigh", "max")),
            (["high"], ("high",)),
        ],
    )
    def test_declared_levels_are_read_back_in_scale_order(self, declared: list[str], expected: tuple[str, ...]) -> None:
        spec = _make_spec(valued_constraints={ValuedConstraint.REASONING_LEVELS: declared})
        assert spec.reasoning_levels == expected

    @pytest.mark.parametrize(
        ("declared", "expected_message"),
        [
            ("low", "reasoning_levels='low', which must be a non-empty list of reasoning levels"),
            ([], "reasoning_levels=[], which must be a non-empty list of reasoning levels"),
            (["low", 3], "reasoning_levels=['low', 3], which must be a non-empty list of reasoning levels"),
            (["low", "ultra"], "reasoning_levels=['low', 'ultra'], which names 'ultra', not a reasoning level"),
            (["low", "low"], "reasoning_levels=['low', 'low'], which names 'low' twice"),
        ],
    )
    def test_an_invalid_declaration_is_refused(self, declared: Any, expected_message: str) -> None:
        with pytest.raises(ValidationError) as exc_info:
            _make_spec(valued_constraints={ValuedConstraint.REASONING_LEVELS: declared})
        assert expected_message in str(exc_info.value)
