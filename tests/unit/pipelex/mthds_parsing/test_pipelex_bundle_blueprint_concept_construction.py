from pipelex.mthds_parsing.pipelex_bundle_blueprint import PipelexBundleBlueprint
from pipelex.pipe_operators.llm.pipe_llm_blueprint import PipeLLMBlueprint


class TestPipelexBundleBlueprintConceptConstruction:
    """Construction smoke tests for concept references in PipelexBundleBlueprint.

    A bundle no longer validates same-domain concept references per file: a concept declared in a
    sibling file may be referenced here, so construction always succeeds regardless of declaration.
    `tests/unit/pipelex/libraries/test_concept_reference_validation.py` covers reference resolution against the
    merged library. These tests pin the references qualified by a domain, the bundle's own or another one.
    """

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
