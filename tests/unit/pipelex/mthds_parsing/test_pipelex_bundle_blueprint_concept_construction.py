from typing import Any

import pytest

from pipelex.core.concepts.concept_blueprint import ConceptBlueprint
from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint, ConceptStructureBlueprintFieldType
from pipelex.mthds_parsing.pipelex_bundle_blueprint import PipelexBundleBlueprint
from pipelex.pipe_operators.llm.pipe_llm_blueprint import PipeLLMBlueprint


class TestPipelexBundleBlueprintConceptConstruction:
    """Construction smoke tests for concept references in PipelexBundleBlueprint.

    A bundle no longer validates same-domain concept references per file: a concept declared in a
    sibling file may be referenced here, so construction always succeeds regardless of declaration.
    `tests/unit/pipelex/libraries/test_concept_reference_validation.py` covers reference resolution against the
    merged library. These tests pin the references qualified by a domain, the bundle's own or another one,
    the native concepts, which no bundle declares, and the concepts a bundle declares by their description alone.
    """

    @pytest.mark.parametrize(
        "sections",
        [
            pytest.param(
                {"pipe": {"my_pipe": PipeLLMBlueprint(type="PipeLLM", description="Test pipe", output="native.Text", prompt="Hello")}},
                id="output_with_the_native_prefix",
            ),
            pytest.param(
                {
                    "pipe": {
                        "my_pipe": PipeLLMBlueprint(
                            type="PipeLLM",
                            description="Test pipe",
                            inputs={"data": "Text", "image": "Image"},
                            output="Text",
                            prompt="Process $data and $image",
                        )
                    }
                },
                id="text_and_image_inputs",
            ),
            pytest.param({"concept": {"MyTextConcept": ConceptBlueprint(description="A text-based concept", refines="Text")}}, id="refines"),
        ],
    )
    def test_native_concepts_need_no_declaration(self, sections: dict[str, Any]):
        bundle = PipelexBundleBlueprint(domain="my_domain", description="Test bundle", **sections)

        for section_name, blueprints in sections.items():
            assert getattr(bundle, section_name) == blueprints

    @pytest.mark.parametrize(
        "field",
        [
            pytest.param(
                ConceptStructureBlueprint(description="The address", type=ConceptStructureBlueprintFieldType.CONCEPT, concept_ref="Address"),
                id="one_concept",
            ),
            pytest.param(
                ConceptStructureBlueprint(
                    description="The addresses", type=ConceptStructureBlueprintFieldType.LIST, item_type="concept", item_concept_ref="Address"
                ),
                id="list_of_concepts",
            ),
        ],
    )
    def test_a_field_holds_a_concept_declared_by_its_description_alone(self, field: ConceptStructureBlueprint):
        person = ConceptBlueprint(description="A person", structure={"name": "The person's name", "lives_at": field})
        bundle = PipelexBundleBlueprint(domain="my_domain", description="Test bundle", concept={"Address": "An address", "Person": person})

        assert bundle.concept == {"Address": "An address", "Person": person}

    def test_valid_same_domain_concept_ref_declared(self):
        """A same-domain concept ref (domain.Concept) constructs."""
        bundle = PipelexBundleBlueprint(
            domain="my_domain",
            description="Test bundle",
            concept={"MyCustomConcept": "A custom concept"},
            pipe={
                "my_pipe": PipeLLMBlueprint(
                    type="PipeLLM",
                    description="Test pipe",
                    output="my_domain.MyCustomConcept",
                    prompt="Generate something",
                ),
            },
        )
        assert bundle.concept is not None

    def test_valid_hierarchical_domain_concept_ref_output(self):
        """A hierarchical same-domain concept ref in a pipe output constructs."""
        bundle = PipelexBundleBlueprint(
            domain="legal.contracts",
            description="Test bundle",
            concept={"NonCompeteClause": "A non-compete clause concept"},
            pipe={
                "my_pipe": PipeLLMBlueprint(
                    type="PipeLLM",
                    description="Test pipe",
                    output="legal.contracts.NonCompeteClause",
                    prompt="Generate something",
                ),
            },
        )
        assert bundle.concept is not None

    def test_valid_hierarchical_domain_external_concept_ref(self):
        """An external concept ref from a different hierarchical domain constructs."""
        bundle = PipelexBundleBlueprint(
            domain="legal.contracts",
            description="Test bundle",
            pipe={
                "my_pipe": PipeLLMBlueprint(
                    type="PipeLLM",
                    description="Test pipe",
                    inputs={"score": "scoring.WeightedScore"},
                    output="Text",
                    prompt="Process $score",
                ),
            },
        )
        assert bundle.pipe is not None
