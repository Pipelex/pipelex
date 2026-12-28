"""What building concepts' structure classes counts: every field and hint a class holds, inherited ones included."""

import pytest

from pipelex.core.concepts.concept_blueprint import ConceptBlueprint
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.libraries.concept_class_work import ConceptToBuild, count_concept_class_items


def _refining(*, refined_ref: str, hints: dict[str, str] | None = None) -> ConceptToBuild:
    blueprint = ConceptBlueprint(description="A narrower kind", refines=refined_ref, hints=hints)
    return ConceptToBuild(blueprint=blueprint, refined_ref=refined_ref, cross_package_base_class_name=None)


class TestConceptClassWork:
    @pytest.mark.parametrize("blueprint", ["An idea", ConceptBlueprint(description="An idea")])
    def test_a_described_concept_counts_as_one_refining_text(self, blueprint: ConceptBlueprint | str):
        concepts = [("notes.Idea", ConceptToBuild(blueprint, None, None)), ("notes.BrightIdea", _refining(refined_ref="notes.Idea"))]
        refining_text = count_concept_class_items(concepts=[("notes.Idea", _refining(refined_ref="native.Text"))])
        assert refining_text > len(TextContent.model_fields)
        assert count_concept_class_items(concepts=concepts[:1]) == refining_text
        # The concept refining it holds the same fields, and derives from one concept more.
        assert count_concept_class_items(concepts=concepts) == refining_text + refining_text + 1

    def test_a_refining_concept_holds_what_it_inherits(self):
        letter = ConceptBlueprint(description="A letter", structure={"sender": "Who", "body": "What"}, hints={"intent": "prose"})
        concepts = [
            ("notes.Letter", ConceptToBuild(letter, None, None)),
            ("notes.Complaint", _refining(refined_ref="notes.Letter", hints={"intent": "title"})),
            ("notes.UrgentComplaint", _refining(refined_ref="notes.Complaint")),
        ]
        # Itself, two fields and a hint; then with one more hint and one refined concept; then with two refined concepts.
        assert count_concept_class_items(concepts=concepts) == 4 + 6 + 7

    def test_a_refined_native_concept_counts_its_fields(self):
        field_count = len(ImageContent.model_fields)
        assert count_concept_class_items(concepts=[("notes.Photo", _refining(refined_ref="native.Image"))]) == 1 + field_count + 1

    def test_a_refined_concept_nothing_holds_counts_only_as_refined(self):
        assert count_concept_class_items(concepts=[("notes.Photo", _refining(refined_ref="album->shots.Photo"))]) == 2
