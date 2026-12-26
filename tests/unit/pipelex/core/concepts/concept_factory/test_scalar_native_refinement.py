import pytest

from pipelex.core.concepts.concept_blueprint import ConceptBlueprint
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.stuffs.date_content import DateContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.yes_no_content import YesNoContent
from pipelex.libraries.concept.concept_library import ConceptLibrary


class TestScalarNativeRefinement:
    """A domain concept refining a native scalar resolves that scalar's content class via the generic machinery."""

    @pytest.mark.parametrize(
        ("domain_code", "concept_code", "refines", "native_concept_code", "content_class"),
        [
            pytest.param("billing", "DueDate", "Date", NativeConceptCode.DATE, DateContent, id="date"),
            pytest.param("urgency", "IsUrgent", "YesNo", NativeConceptCode.YES_NO, YesNoContent, id="yes_no"),
        ],
    )
    def test_refining_a_native_scalar_resolves_its_content_class(
        self, domain_code: str, concept_code: str, refines: str, native_concept_code: NativeConceptCode, content_class: type[StuffContent]
    ):
        """`refines = "Date"` builds a concept whose structure class inherits from DateContent, and so on for each native."""
        concept = ConceptFactory.make_from_blueprint(
            domain_code=domain_code,
            concept_code=concept_code,
            blueprint_or_string_description=ConceptBlueprint(description=f"A concept refining {refines}", refines=refines),
        )

        library = ConceptLibrary.make_empty()
        structure_class = library.get_structure_class(concept=concept)
        assert issubclass(structure_class, content_class)

        native_concept = ConceptFactory.make_native_concept(native_concept_code=native_concept_code)
        assert library.is_compatible(tested_concept=concept, wanted_concept=native_concept, strict=True)
