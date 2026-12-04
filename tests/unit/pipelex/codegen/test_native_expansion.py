import pytest
from annotated_types import Ge
from pydantic import BaseModel

from pipelex.codegen.native_expansion import materialize_native_concept, reflect_native_structure
from pipelex.core.concepts.concept_blueprint import ConceptStructureBlueprintType
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint, ConceptStructureBlueprintFieldType
from pipelex.core.concepts.contract_fact_blueprint import ContractFactsBlueprint
from pipelex.core.concepts.native.concept_native import NativeConceptCode

STRUCTURELESS_BY_DESIGN = {NativeConceptCode.DYNAMIC, NativeConceptCode.ANYTHING, NativeConceptCode.COMPOSITE}

# The contract facts a pinned field may carry, such as `minimum = 0` on a duration. Reflection does not read them back from
# the class's validators, since some classes bound fields the standard does not pin (a rating's scale): the probe compares
# the shapes without them, and `test_pinned_minimum_is_enforced_by_runtime_content_class` checks the class enforces them.
_CONTRACT_FACT_FIELDS = dict.fromkeys(ContractFactsBlueprint.model_fields)


def _without_contract_facts(structure: dict[str, ConceptStructureBlueprintType]) -> dict[str, ConceptStructureBlueprintType]:
    stripped: dict[str, ConceptStructureBlueprintType] = {}
    for field_name, field_blueprint in structure.items():
        if isinstance(field_blueprint, ConceptStructureBlueprint):
            stripped[field_name] = field_blueprint.model_copy(update=_CONTRACT_FACT_FIELDS)
        else:
            stripped[field_name] = field_blueprint
    return stripped


class TestNativeExpansion:
    """Materialization is a lookup into the pinned normative definitions; reflection is the consistency probe."""

    @pytest.mark.parametrize("native_code", list(NativeConceptCode))
    def test_pinned_blueprint_matches_runtime_content_class(self, native_code: NativeConceptCode):
        """The consistency guarantee: each runtime content class still matches its pinned blueprint.

        The pinned definitions (mthds spec `native-concepts.md`) are the authority for crate
        materialization; this probe reflects the runtime class and compares, so a runtime change
        that drifts from the standard fails loudly here.
        """
        pinned = materialize_native_concept(native_code)
        reflected = reflect_native_structure(native_code)
        if native_code in STRUCTURELESS_BY_DESIGN:
            assert pinned.structure is None
            assert reflected is None
        else:
            assert pinned.structure is not None, f"{native_code} must carry a pinned structure"
            assert isinstance(pinned.structure, dict)
            assert reflected == _without_contract_facts(pinned.structure), f"{native_code}: runtime content class drifted from its pinned blueprint"

    @pytest.mark.parametrize("native_code", list(NativeConceptCode))
    def test_pinned_minimum_is_enforced_by_runtime_content_class(self, native_code: NativeConceptCode):
        """Every `minimum` the standard pins on a native's number field is a bound the runtime class enforces."""
        pinned = materialize_native_concept(native_code)
        if not isinstance(pinned.structure, dict):
            return
        structure_class = native_code.structure_class
        assert structure_class is not None
        assert issubclass(structure_class, BaseModel)
        for field_name, field_blueprint in pinned.structure.items():
            if not isinstance(field_blueprint, ConceptStructureBlueprint) or field_blueprint.minimum is None:
                continue
            field_metadata = structure_class.model_fields[field_name].metadata
            assert Ge(ge=field_blueprint.minimum) in field_metadata, f"{native_code}.{field_name} does not enforce its pinned minimum"

    @pytest.mark.parametrize("native_code", list(NativeConceptCode))
    def test_pinned_description_matches_concept_factory(self, native_code: NativeConceptCode):
        """The pinned description and the runtime native concept's description are the same string (both are hashed surfaces)."""
        pinned = materialize_native_concept(native_code)
        runtime_description = ConceptFactory.make_native_concept(native_concept_code=native_code).description
        assert pinned.description == runtime_description

    def test_image_is_flat_with_paired_pixel_dimensions(self):
        """`Image` pins flat `width`/`height` integer fields — the nested size object is gone (D11 resolution)."""
        blueprint = materialize_native_concept(NativeConceptCode.IMAGE)
        assert isinstance(blueprint.structure, dict)
        assert "size" not in blueprint.structure
        assert {"url", "public_url", "mime_type", "caption", "width", "height", "filename"} <= set(blueprint.structure.keys())
        url_field = blueprint.structure["url"]
        assert isinstance(url_field, ConceptStructureBlueprint)
        assert url_field.type == ConceptStructureBlueprintFieldType.TEXT
        assert url_field.required is True
        for dimension in ("width", "height"):
            dimension_field = blueprint.structure[dimension]
            assert isinstance(dimension_field, ConceptStructureBlueprint)
            assert dimension_field.type == ConceptStructureBlueprintFieldType.INTEGER
            assert dimension_field.required is False

    def test_date_pins_real_structure_with_time_field(self):
        """`Date` is no longer structureless: `date` is a required date, `time` an optional `time` field."""
        blueprint = materialize_native_concept(NativeConceptCode.DATE)
        assert isinstance(blueprint.structure, dict)
        assert set(blueprint.structure.keys()) == {"date", "time"}
        date_field = blueprint.structure["date"]
        assert isinstance(date_field, ConceptStructureBlueprint)
        assert date_field.type == ConceptStructureBlueprintFieldType.DATE
        assert date_field.required is True
        time_field = blueprint.structure["time"]
        assert isinstance(time_field, ConceptStructureBlueprint)
        assert time_field.type == ConceptStructureBlueprintFieldType.TIME
        assert time_field.required is False

    def test_time_pins_single_required_time_field(self):
        blueprint = materialize_native_concept(NativeConceptCode.TIME)
        assert isinstance(blueprint.structure, dict)
        assert set(blueprint.structure.keys()) == {"time"}
        time_field = blueprint.structure["time"]
        assert isinstance(time_field, ConceptStructureBlueprint)
        assert time_field.type == ConceptStructureBlueprintFieldType.TIME
        assert time_field.required is True

    def test_json_dict_uses_spec_vocabulary_spellings(self):
        """The pinned JSON dict uses the spec vocabulary key type (`text`) and the reserved `Any` value marker."""
        blueprint = materialize_native_concept(NativeConceptCode.JSON)
        assert isinstance(blueprint.structure, dict)
        json_field = blueprint.structure["json_obj"]
        assert isinstance(json_field, ConceptStructureBlueprint)
        assert json_field.type == ConceptStructureBlueprintFieldType.DICT
        assert json_field.key_type == "text"
        assert json_field.value_type == "Any"
        # Optional: a JSON value is its object inline or a URL to it in storage.
        assert json_field.required is False
        assert "url" in blueprint.structure
