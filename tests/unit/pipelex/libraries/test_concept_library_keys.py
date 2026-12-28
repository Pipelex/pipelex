from pipelex.core.concepts.concept import Concept
from pipelex.libraries.concept.concept_library import ConceptLibrary

_PACKAGE = "github.com/invented/harbour-lib"
_OTHER_PACKAGE = "github.com/invented/anchorage-lib"


def _concept(*, code: str, structure_class_name: str) -> Concept:
    return Concept(domain_code="harbour", code=code, description=f"A {code}", structure_class_name=structure_class_name)


class TestConceptLibraryKeys:
    def test_a_ref_is_held_under_the_host_key_then_each_package_s(self) -> None:
        library = ConceptLibrary.make_empty()
        library.add_dependency_concept(alias=_PACKAGE, concept=_concept(code="Vessel", structure_class_name="PackageVessel"))
        library.add_new_concept(concept=_concept(code="Vessel", structure_class_name="Vessel"))
        library.add_dependency_concept(alias=_OTHER_PACKAGE, concept=_concept(code="Vessel", structure_class_name="PackageVessel"))

        assert library.list_concept_keys_for_ref(concept_ref="harbour.Vessel") == [
            "harbour.Vessel",
            f"{_OTHER_PACKAGE}->harbour.Vessel",
            f"{_PACKAGE}->harbour.Vessel",
        ]
        assert library.list_concept_keys_for_ref(concept_ref="harbour.Berth") == []

    def test_a_structure_class_names_the_key_of_each_concept_once(self) -> None:
        library = ConceptLibrary.make_empty()
        shared_vessel = _concept(code="Vessel", structure_class_name="Vessel")
        library.add_dependency_concept(alias=_PACKAGE, concept=shared_vessel)
        library.add_dependency_concept(alias=_PACKAGE, concept=_concept(code="Barge", structure_class_name="Vessel"))
        library.add_new_concept(concept=shared_vessel)
        library.add_new_concept(concept=_concept(code="Berth", structure_class_name="Berth"))

        assert library.list_concept_keys_for_structure_class(class_name="Vessel") == [f"{_PACKAGE}->harbour.Barge", "harbour.Vessel"]
        assert library.list_concept_keys_for_structure_class(class_name="Tug") == []

    def test_the_keys_follow_every_change_to_the_library(self) -> None:
        library = ConceptLibrary.make_empty()
        library.add_new_concept(concept=_concept(code="Vessel", structure_class_name="Vessel"))
        assert library.list_concept_keys_for_structure_class(class_name="Vessel") == ["harbour.Vessel"]

        library.add_dependency_concept(alias=_PACKAGE, concept=_concept(code="Vessel", structure_class_name="Vessel"))
        assert library.list_concept_keys_for_ref(concept_ref="harbour.Vessel") == ["harbour.Vessel", f"{_PACKAGE}->harbour.Vessel"]

        library.remove_concepts_by_concept_refs(concept_refs=["harbour.Vessel"])
        assert library.list_concept_keys_for_ref(concept_ref="harbour.Vessel") == [f"{_PACKAGE}->harbour.Vessel"]
        assert library.list_concept_keys_for_structure_class(class_name="Vessel") == [f"{_PACKAGE}->harbour.Vessel"]

        library.teardown()
        assert library.list_concept_keys_for_ref(concept_ref="harbour.Vessel") == []
