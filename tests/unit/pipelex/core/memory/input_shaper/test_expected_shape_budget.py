"""The example of an expected shape, in a refused input's message, an inputs template or an output rendering, is bounded.

A concept whose fields each hold several fields of the next concept describes an example that multiplies at every level.
A refusal quotes that example, so past the budget a nested concept is named, `ClassName(...)`, rather than expanded.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from pydantic import create_model

from pipelex.config import get_config
from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.concept_provider_abstract import ConceptProviderAbstract
from pipelex.core.concepts.concept_representation_generator import ConceptRepresentationFormat
from pipelex.core.concepts.expected_shape_budget import expected_shape_field_budget
from pipelex.core.memory.exceptions import NullInputError
from pipelex.core.memory.input_shaper import InputShaper
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.interpreter_hub import get_concept_library

if TYPE_CHECKING:
    from pytest_mock import MockerFixture


def _make_branching_levels(*, width: int, depth: int) -> type[StructuredContent]:
    """A chain of classes in which each level holds `width` fields of the next level."""
    leaf_class: type[StructuredContent] = create_model("ShapeLeaf", __base__=StructuredContent, label=(str, ...))
    level_classes: list[type[StructuredContent]] = [leaf_class]
    for level_index in range(depth):
        field_definitions: dict[str, Any] = {f"part_{field_index}": (level_classes[-1], ...) for field_index in range(width)}
        level_classes.append(create_model(f"ShapeLevel{level_index}", __base__=StructuredContent, **field_definitions))
    return level_classes[-1]


class TestExpectedShapeBudget:
    def test_a_refused_input_of_a_deep_branching_concept_quotes_a_bounded_shape(self, mocker: MockerFixture) -> None:
        top_class = _make_branching_levels(width=4, depth=12)
        concept = Concept(
            code="ShapeBranching", domain_code="shape_budget", description="A deep branching concept", structure_class_name=top_class.__name__
        )
        library = get_concept_library()
        stub = mocker.Mock(spec=ConceptProviderAbstract, wraps=library)
        stub.get_structure_class.return_value = top_class
        input_specs = InputStuffSpecs(root={"payload": StuffSpec(concept=concept)})

        payload_input: dict[str, Any] = {"payload": None}
        with pytest.raises(NullInputError) as exc_info:
            InputShaper.shape(payload_input, input_specs=input_specs, concept_provider=stub, read_scope=None)

        message = str(exc_info.value)
        assert "Expected shape:" in message
        assert "ShapeLevel" in message
        assert "(...)" in message
        budget = get_config().interpreter.method_limits.max_expected_shape_fields
        assert message.count('"part_') + message.count('"label"') <= budget + 4 * 12

    def test_the_inputs_template_of_a_deep_branching_concept_is_bounded(self, mocker: MockerFixture) -> None:
        top_class = _make_branching_levels(width=4, depth=12)
        concept = Concept(
            code="ShapeBranching", domain_code="shape_budget", description="A deep branching concept", structure_class_name=top_class.__name__
        )
        stub = mocker.Mock(spec=ConceptProviderAbstract, wraps=get_concept_library())
        stub.get_structure_class.return_value = top_class
        input_specs = InputStuffSpecs(root={"payload": StuffSpec(concept=concept)})

        template_text = input_specs.render_inputs(concept_provider=stub, max_fields=get_config().interpreter.method_limits.max_expected_shape_fields)

        assert "ShapeLevel" in template_text
        assert "(...)" in template_text
        budget = get_config().interpreter.method_limits.max_expected_shape_fields
        assert template_text.count('"part_') + template_text.count('"label"') <= budget + 4 * 12

    def test_the_python_rendering_of_a_deep_branching_output_is_bounded(self, mocker: MockerFixture) -> None:
        top_class = _make_branching_levels(width=4, depth=12)
        concept = Concept(
            code="ShapeBranching", domain_code="shape_budget", description="A deep branching concept", structure_class_name=top_class.__name__
        )
        stub = mocker.Mock(spec=ConceptProviderAbstract, wraps=get_concept_library())
        stub.get_structure_class.return_value = top_class

        rendered = StuffSpec(concept=concept).render_stuff_spec(
            concept_provider=stub, output_format=ConceptRepresentationFormat.PYTHON, max_fields=expected_shape_field_budget()
        )

        rendered_text = str(rendered)
        assert "(...)" in rendered_text
        budget = get_config().interpreter.method_limits.max_expected_shape_fields
        assert rendered_text.count("part_") + rendered_text.count("label=") <= budget + 4 * 12
