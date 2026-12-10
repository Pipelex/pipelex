"""The `file_formats` rules pipelex judges with the standard's table (spec: mthds-format.md, "File Formats")."""

from typing import Any

import pytest
from mthds.protocol.file_formats import FileClass
from pydantic import ValidationError

from pipelex.core.concepts.concept_blueprint import ConceptBlueprint
from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint, ConceptStructureBlueprintFieldType
from pipelex.core.concepts.exceptions import ContractFactInvalidError
from pipelex.language.contract_facts import ContractFactReason
from pipelex.language.file_formats import (
    inapplicable_tokens,
    is_unknown_media_type,
    malformed_file_formats_message,
    media_type_is_in_formats,
    widening_tokens,
)
from pipelex.pipe_machinery.pipe_blueprint import InputSlotBlueprint


def _refusal_of(error: ValidationError) -> ContractFactInvalidError:
    """The contract-fact refusal a blueprint validator raised, which pydantic keeps in the error's context."""
    for line in error.errors():
        cause = (line.get("ctx") or {}).get("error")
        if isinstance(cause, ContractFactInvalidError):
            return cause
    msg = f"No contract-fact refusal in {error}"
    raise AssertionError(msg)


class TestFileFormatsRules:
    @pytest.mark.parametrize(
        "value",
        [
            pytest.param([], id="empty"),
            pytest.param("pdf", id="not-a-list"),
            pytest.param(["PDF"], id="case-differs"),
            pytest.param([".pdf"], id="dotted"),
            pytest.param(["pdf", "pdf"], id="repeated"),
            pytest.param(["heic"], id="unknown-token"),
            pytest.param([3], id="not-a-string"),
        ],
    )
    def test_a_malformed_list_is_named(self, value: Any):
        assert malformed_file_formats_message(value=value) is not None

    def test_a_list_of_distinct_tokens_is_well_formed(self):
        assert malformed_file_formats_message(value=["pdf", "docx", "png"]) is None

    def test_a_document_site_takes_image_formats_but_no_audio_format(self):
        assert inapplicable_tokens(formats=["pdf", "png", "mp3"], file_class=FileClass.DOCUMENT) == ["mp3"]
        assert inapplicable_tokens(formats=["png", "pdf"], file_class=FileClass.IMAGE) == ["pdf"]
        assert inapplicable_tokens(formats=["ogg", "png"], file_class=FileClass.AUDIO) == ["png"]

    def test_a_narrowing_list_names_the_tokens_it_adds(self):
        assert widening_tokens(formats=["pdf", "docx"], narrowed=["pdf"]) == ["docx"]
        assert widening_tokens(formats=["pdf"], narrowed=["pdf", "docx"]) == []
        assert widening_tokens(formats=["pdf"], narrowed=None) == []

    @pytest.mark.parametrize(
        ("media_type", "formats", "is_in"),
        [
            pytest.param("application/pdf", ["pdf"], True, id="pdf"),
            pytest.param("Application/PDF", ["pdf"], True, id="case-ignored"),
            pytest.param("text/csv; charset=utf-8", ["csv"], True, id="parameter-ignored"),
            pytest.param("image/jpg", ["jpeg"], True, id="alias"),
            pytest.param("audio/opus", ["ogg"], False, id="codec-names-no-format"),
            pytest.param("application/octet-stream", ["pdf"], False, id="octet-stream-unknown"),
            pytest.param(None, ["pdf"], False, id="none-unknown"),
            pytest.param("image/png", ["pdf"], False, id="other-format"),
        ],
    )
    def test_a_media_type_is_in_the_formats_its_table_names(self, media_type: str | None, formats: list[str], is_in: bool):
        assert media_type_is_in_formats(media_type=media_type, formats=formats) is is_in

    def test_octet_stream_and_absence_are_unknown(self):
        assert is_unknown_media_type(media_type=None)
        assert is_unknown_media_type(media_type="")
        assert is_unknown_media_type(media_type="application/octet-stream; charset=binary")
        assert not is_unknown_media_type(media_type="application/pdf")


class TestFileFormatsOnBlueprints:
    def test_a_concept_refining_document_takes_document_and_image_formats(self):
        blueprint = ConceptBlueprint(description="A contract", refines="Document", file_formats=["pdf", "docx", "png"])
        assert blueprint.file_formats == ["pdf", "docx", "png"]
        assert "file_formats" in blueprint.model_dump()

    def test_a_concept_stating_no_formats_has_no_member(self):
        assert "file_formats" not in ConceptBlueprint(description="A contract", refines="Document").model_dump()

    def test_a_malformed_list_on_a_concept_is_refused(self):
        with pytest.raises(ValidationError) as raised:
            ConceptBlueprint(description="A contract", refines="Document", file_formats=["pdf", "pdf"])
        refusal = _refusal_of(raised.value)
        assert (refusal.fact, refusal.reason) == ("file_formats", ContractFactReason.MALFORMED)

    @pytest.mark.parametrize(
        "kwargs",
        [
            pytest.param({"refines": "Text"}, id="refines-text"),
            pytest.param({}, id="description-only"),
            pytest.param({"structure": {"name": "The name"}}, id="structured"),
        ],
    )
    def test_formats_on_a_concept_holding_no_file_are_inapplicable(self, kwargs: dict[str, Any]):
        with pytest.raises(ValidationError) as raised:
            ConceptBlueprint(description="Not a file", file_formats=["pdf"], **kwargs)
        assert _refusal_of(raised.value).reason == ContractFactReason.INAPPLICABLE

    def test_a_token_of_the_wrong_class_is_inapplicable(self):
        with pytest.raises(ValidationError) as raised:
            ConceptBlueprint(description="A photo", refines="Image", file_formats=["png", "pdf"])
        refusal = _refusal_of(raised.value)
        assert refusal.reason == ContractFactReason.INAPPLICABLE
        assert "'pdf'" in str(refusal)

    def test_a_concept_refining_a_declared_concept_is_left_to_the_library(self):
        blueprint = ConceptBlueprint(description="A signed contract", refines="Contract", file_formats=["pdf"])
        assert blueprint.file_formats == ["pdf"]

    def test_formats_on_a_text_field_are_inapplicable(self):
        with pytest.raises(ValidationError) as raised:
            ConceptStructureBlueprint(description="A note", type=ConceptStructureBlueprintFieldType.TEXT, file_formats=["pdf"])
        assert _refusal_of(raised.value).reason == ContractFactReason.INAPPLICABLE

    def test_formats_on_a_list_field_are_inapplicable(self):
        with pytest.raises(ValidationError) as raised:
            ConceptStructureBlueprint(
                description="The scans",
                type=ConceptStructureBlueprintFieldType.LIST,
                item_type=ConceptStructureBlueprintFieldType.CONCEPT,
                item_concept_ref="Image",
                file_formats=["png"],
            )
        assert _refusal_of(raised.value).reason == ContractFactReason.INAPPLICABLE

    def test_formats_on_a_concept_field_wait_for_the_library(self):
        field = ConceptStructureBlueprint(
            description="The contract", type=ConceptStructureBlueprintFieldType.CONCEPT, concept_ref="Document", file_formats=["pdf"]
        )
        assert field.model_dump()["file_formats"] == ["pdf"]

    def test_an_expanded_slot_with_formats_carries_meaning(self):
        slot = InputSlotBlueprint(concept="Document", file_formats=["pdf"])
        assert slot.carries_meaning
        assert slot.model_dump()["file_formats"] == ["pdf"]

    def test_a_slot_stating_no_formats_has_no_member(self):
        assert "file_formats" not in InputSlotBlueprint(concept="Document").model_dump()
