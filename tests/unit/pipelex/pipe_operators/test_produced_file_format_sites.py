"""The file-format sites an operator checks its produced value against: a declared output's ride its spec, so a pipe sent to
a worker in its serialized form checks the same files; a `Dynamic` output's are those of the concept the step resolved.
"""

from typing import Callable

from pytest_mock import MockerFixture

from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.concept_blueprint import ConceptBlueprint
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.concept_meaning_resolution import resolve_meaning_facts
from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint, ConceptStructureBlueprintFieldType
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.pipe_machinery.pipe_factory import PipeFactory
from pipelex.pipe_operators.llm.pipe_llm import PipeLLM
from pipelex.pipe_operators.llm.pipe_llm_blueprint import PipeLLMBlueprint


def _concepts() -> dict[str, Concept]:
    """A PDF-only contract, and a claim holding one in its `contract` field."""
    built = [
        ConceptFactory.make_from_blueprint(
            domain_code="claims",
            concept_code="Contract",
            blueprint_or_string_description=ConceptBlueprint(description="A contract", refines="Document", file_formats=["pdf"]),
        ),
        ConceptFactory.make_from_blueprint(
            domain_code="claims",
            concept_code="Claim",
            blueprint_or_string_description=ConceptBlueprint(
                description="A claim",
                structure={
                    "contract": ConceptStructureBlueprint(
                        description="The contract", type=ConceptStructureBlueprintFieldType.CONCEPT, concept_ref="Contract"
                    ),
                },
            ),
        ),
    ]
    return {concept.concept_ref: concept for concept in resolve_meaning_facts(concepts=built, visible_concepts_by_ref={})}


def _make_pipe(*, output: str) -> PipeLLM:
    blueprint = PipeLLMBlueprint(description="A produced-files test pipe", inputs={"user_text": "native.Text"}, output=output, prompt="$user_text")
    return PipeFactory[PipeLLM].make_from_blueprint(domain_code="claims", pipe_code="draft_claim", blueprint=blueprint)


class TestProducedFileFormatSites:
    def test_a_declared_output_s_sites_survive_the_pipe_s_serialized_form(self, load_empty_library: Callable[[], str]):
        """A worker receives the pipe serialized, its concepts without their resolved facts: the file fields its output spec
        carries are what the check walks, so the nested contract is still checked there.
        """
        load_empty_library()
        claim = _concepts()["claims.Claim"]
        pipe = _make_pipe(output="native.Text")
        pipe = pipe.model_copy(update={"output": StuffSpec(concept=claim, file_format_fields=claim.file_format_fields)})

        restored = PipeLLM.model_validate(pipe.model_dump(mode="json", serialize_as_any=True))

        assert restored.output.concept.file_format_fields is None
        sites = restored.produced_file_format_sites(produced_concept=restored.output.concept)
        assert sites.site_at(path=("contract",)) == (["pdf"], "contract.mime_type")

    def test_a_dynamic_output_is_checked_against_the_concept_the_step_resolved(self, load_empty_library: Callable[[], str]):
        load_empty_library()
        contract = _concepts()["claims.Contract"]
        pipe = _make_pipe(output="native.Dynamic")

        sites = pipe.produced_file_format_sites(produced_concept=contract)

        assert sites.site_at(path=()) == (["pdf"], "mime_type")

    def test_a_dynamic_output_s_concept_that_crossed_a_process_is_read_from_the_library(
        self, load_empty_library: Callable[[], str], mocker: MockerFixture
    ):
        """A concept serialized across a process boundary travels without its resolved facts: the run's library holds them."""
        load_empty_library()
        contract = _concepts()["claims.Contract"]
        travelled = Concept.model_validate(contract.model_dump(mode="json", serialize_as_any=True))
        assert travelled.meaning_facts is None
        library = mocker.patch("pipelex.pipe_operators.pipe_operator.get_concept_library").return_value
        library.get_optional_concept.return_value = contract
        pipe = _make_pipe(output="native.Dynamic")

        sites = pipe.produced_file_format_sites(produced_concept=travelled)

        assert sites.site_at(path=()) == (["pdf"], "mime_type")
        library.get_optional_concept.assert_called_once_with("claims.Contract")
