"""Hints on the input-form descriptor (spec: intent-hints.md + mthds-input-form-descriptor.md):
effective merges visible on the wire, intent feeding `kind` on applicable sites only, list/item
duplication, and preserved-content riding.
"""

import pytest

from pipelex.core.concepts.concept_blueprint import ConceptBlueprint
from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint, ConceptStructureBlueprintFieldType
from pipelex.pipeline.input_form import FieldKind, FormPosition, InputFormDeriver, NumberField
from tests.helpers.input_form import as_kind, as_list, fields_by_name

_CONCEPTS: dict[str, ConceptBlueprint | str] = {
    # Description-only concept: text-valued, no-hint kind is `prose`.
    "docs.Essay": ConceptBlueprint(description="an essay", hints={"intent": "prose"}),
    "docs.Title": ConceptBlueprint(description="a title", hints={"intent": "label"}),
    # Chain: base declares label, refiner overrides with prose; a second refiner inherits.
    "docs.Badge": ConceptBlueprint(description="a badge", hints={"intent": "label", "emphasis": "base"}),
    "docs.SpecialBadge": ConceptBlueprint(description="a special badge", refines="docs.Badge", hints={"intent": "prose"}),
    "docs.PlainBadge": ConceptBlueprint(description="a plain badge", refines="docs.Badge"),
    # Document-valued: `webpage` keeps the `document` kind and rides for the renderer.
    "docs.WebPage": ConceptBlueprint(description="a web page", refines="native.Document", hints={"intent": "webpage"}),
    # Image-valued: `webpage` does not apply, and still rides as preserved content.
    "docs.Picture": ConceptBlueprint(description="a picture", refines="native.Image", hints={"intent": "webpage"}),
    # Number-valued chain.
    "docs.Score": ConceptBlueprint(description="a score", refines="native.Number", hints={"intent": "rating"}),
    # Structured concept: neither text- nor number-valued.
    "docs.Card": ConceptBlueprint(
        description="a card",
        structure={
            "title": ConceptStructureBlueprint(description="the title", type=ConceptStructureBlueprintFieldType.TEXT, hints={"intent": "label"}),
            "body": ConceptStructureBlueprint(description="the body", type=ConceptStructureBlueprintFieldType.TEXT),
            "stars": ConceptStructureBlueprint(description="the stars", type=ConceptStructureBlueprintFieldType.INTEGER, hints={"intent": "rating"}),
            "essay": ConceptStructureBlueprint(
                description="the essay", type=ConceptStructureBlueprintFieldType.CONCEPT, concept_ref="docs.Essay", hints={"intent": "label"}
            ),
            "tags": ConceptStructureBlueprint(
                description="the tags", type=ConceptStructureBlueprintFieldType.LIST, item_type="text", hints={"intent": "label"}
            ),
        },
        hints={"intent": "prose"},
    ),
}


def _deriver() -> InputFormDeriver:
    return InputFormDeriver(concepts=dict(_CONCEPTS), position=FormPosition.INPUT, node_budget=100000)


class TestConceptEffectiveHints:
    @pytest.mark.parametrize(
        ("concept_ref", "expected_kind", "expected_hints"),
        [
            pytest.param("docs.Essay", FieldKind.PROSE, {"intent": "prose"}, id="prose_on_text"),
            pytest.param("docs.Title", FieldKind.TEXT, {"intent": "label"}, id="label_on_text"),
            # Own `intent` wins; `emphasis` inherited, not cleared.
            pytest.param("docs.SpecialBadge", FieldKind.PROSE, {"intent": "prose", "emphasis": "base"}, id="refiner_overrides_key_by_key"),
            pytest.param("docs.PlainBadge", FieldKind.TEXT, {"intent": "label", "emphasis": "base"}, id="hintless_refiner_inherits"),
            # The intents below ride along without changing the kind the concept's value gives.
            pytest.param("docs.Score", FieldKind.NUMBER, {"intent": "rating"}, id="rating_on_number"),
            pytest.param("docs.WebPage", FieldKind.DOCUMENT, {"intent": "webpage"}, id="webpage_on_document"),
            pytest.param("docs.Picture", FieldKind.IMAGE, {"intent": "webpage"}, id="webpage_on_image"),
            pytest.param("docs.Card", FieldKind.OBJECT, {"intent": "prose"}, id="prose_on_object"),
        ],
    )
    def test_concept_hints_give_the_node_its_kind_and_ride_on_it(self, concept_ref: str, expected_kind: FieldKind, expected_hints: dict[str, str]):
        node = _deriver().derive_concept(name="value", concept_ref=concept_ref)
        assert node.kind is expected_kind
        assert node.hints == expected_hints


class TestStructureFieldHints:
    def test_field_hints_stamped_and_feed_kind(self):
        card = _deriver().derive_concept(name="card", concept_ref="docs.Card")
        fields = fields_by_name(card)
        assert fields["title"].kind is FieldKind.TEXT
        assert fields["title"].hints == {"intent": "label"}
        assert fields["body"].hints is None
        assert fields["body"].kind is FieldKind.TEXT

    def test_rating_on_integer_field_rides_without_changing_kind(self):
        card = _deriver().derive_concept(name="card", concept_ref="docs.Card")
        fields = fields_by_name(card)
        stars = as_kind(fields["stars"], NumberField)
        assert stars.integer is True
        assert stars.hints == {"intent": "rating"}

    def test_concept_typed_field_site_wins_over_concept_layer(self):
        card = _deriver().derive_concept(name="card", concept_ref="docs.Card")
        fields = fields_by_name(card)
        # Essay's concept layer says prose; the field site says label — the site wins.
        assert fields["essay"].hints == {"intent": "label"}
        assert fields["essay"].kind is FieldKind.TEXT

    def test_list_field_hints_ride_list_and_item(self):
        card = _deriver().derive_concept(name="card", concept_ref="docs.Card")
        fields = fields_by_name(card)
        tags = as_list(fields["tags"])
        assert tags.hints == {"intent": "label"}
        assert tags.item.hints == {"intent": "label"}
        # The item is the text-valued site: the label intent flips ITS kind.
        assert tags.item.kind is FieldKind.TEXT

    def test_prose_intent_on_time_field_rides_without_changing_kind(self):
        """A `time` field is a text node with `format: "time"`, which is time-valued: the text intents do not apply to it."""
        concepts: dict[str, ConceptBlueprint | str] = {
            "docs.Slot": ConceptBlueprint(
                description="a slot",
                structure={
                    "at": ConceptStructureBlueprint(description="the time", type=ConceptStructureBlueprintFieldType.TIME, hints={"intent": "prose"})
                },
            )
        }
        slot = InputFormDeriver(concepts=concepts, position=FormPosition.INPUT, node_budget=100000).derive_concept(
            name="slot", concept_ref="docs.Slot"
        )
        at_field = fields_by_name(slot)["at"]
        assert at_field.kind is FieldKind.TEXT
        assert at_field.hints == {"intent": "prose"}


class TestHintFreeByteIdentity:
    def test_hint_free_derivation_carries_no_hints_key(self):
        concepts: dict[str, ConceptBlueprint | str] = {
            "docs.Plain": ConceptBlueprint(
                description="plain",
                structure={"note": ConceptStructureBlueprint(description="a note", type=ConceptStructureBlueprintFieldType.TEXT)},
            )
        }
        node = InputFormDeriver(concepts=concepts, position=FormPosition.INPUT, node_budget=100000).derive_concept(
            name="plain", concept_ref="docs.Plain"
        )
        assert "hints" not in node.model_dump()
        assert all("hints" not in field for field in node.model_dump()["fields"])
