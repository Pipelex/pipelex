"""Where a value's files sit and the formats each may be, and the type a read file is judged on (spec: mthds-format.md,
"File Formats").
"""

from pathlib import Path

from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.concept_blueprint import ConceptBlueprint
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.concept_meaning_resolution import resolve_meaning_facts
from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint, ConceptStructureBlueprintFieldType
from pipelex.core.concepts.file_format_sites import FileFormatSites, deciding_media_type
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.document_content import DocumentContent

PDF_BYTES = Path("tests/data/documents/solar_system.pdf").read_bytes()
PNG_BYTES = Path("tests/data/images/logo-tiny.png").read_bytes()


def _concepts() -> dict[str, Concept]:
    """A contract concept stating its formats, a signed contract narrowing them, and a claim holding both in fields."""
    blueprints: dict[str, ConceptBlueprint] = {
        "Contract": ConceptBlueprint(description="A contract", refines="Document", file_formats=["pdf", "docx"]),
        "SignedContract": ConceptBlueprint(description="A signed contract", refines="Contract"),
        "Claim": ConceptBlueprint(
            description="A claim",
            structure={
                "contract": ConceptStructureBlueprint(
                    description="The contract", type=ConceptStructureBlueprintFieldType.CONCEPT, concept_ref="SignedContract"
                ),
                "scan": ConceptStructureBlueprint(
                    description="The scan", type=ConceptStructureBlueprintFieldType.CONCEPT, concept_ref="Contract", file_formats=["pdf"]
                ),
                "photos": ConceptStructureBlueprint(
                    description="The photos",
                    type=ConceptStructureBlueprintFieldType.LIST,
                    item_type=ConceptStructureBlueprintFieldType.CONCEPT,
                    item_concept_ref="Contract",
                ),
                "note": ConceptStructureBlueprint(description="A note", type=ConceptStructureBlueprintFieldType.TEXT),
            },
        ),
    }
    built = [
        ConceptFactory.make_from_blueprint(domain_code="claims", concept_code=code, blueprint_or_string_description=blueprint)
        for code, blueprint in blueprints.items()
    ]
    return {concept.concept_ref: concept for concept in resolve_meaning_facts(concepts=built, visible_concepts_by_ref={})}


class TestFileFormatSites:
    def test_a_refinement_inherits_its_base_formats(self):
        concepts = _concepts()
        assert concepts["claims.SignedContract"].meaning_facts is not None
        assert concepts["claims.SignedContract"].meaning_facts.file_formats == ["pdf", "docx"]

    def test_the_value_itself_is_named_mime_type(self):
        concepts = _concepts()
        sites = FileFormatSites(root_formats=["pdf"], root_concept=concepts["claims.Contract"], lookup=concepts.get)
        assert sites.site_at(path=()) == (["pdf"], "mime_type")
        # An item of a plural value is judged as the value, and its position adds no segment.
        assert sites.site_at(path=(2,)) == (["pdf"], "mime_type")

    def test_a_field_takes_its_own_list_else_its_concept_s(self):
        concepts = _concepts()
        sites = FileFormatSites(root_formats=None, root_concept=concepts["claims.Claim"], lookup=concepts.get)
        assert sites.site_at(path=("contract",)) == (["pdf", "docx"], "contract.mime_type")
        assert sites.site_at(path=("scan",)) == (["pdf"], "scan.mime_type")
        assert sites.site_at(path=("photos", 0)) == (["pdf", "docx"], "photos.mime_type")
        assert sites.site_at(path=("note",)) == (None, "note.mime_type")
        assert sites.site_at(path=("unknown_field",)) == (None, "unknown_field.mime_type")


class TestDecidingMediaType:
    def test_a_usable_type_the_read_reports_decides_first(self):
        content = DocumentContent(url="data:application/pdf;base64,AAAA")
        decided = deciding_media_type(
            content=content, head=PNG_BYTES[:64], read_media_type="application/pdf", declared_mime_type=None, file_name=None
        )
        assert decided == "application/pdf"

    def test_the_bytes_decide_when_the_read_reports_octet_stream(self):
        content = DocumentContent(url="data:application/octet-stream;base64,AAAA")
        decided = deciding_media_type(
            content=content, head=PDF_BYTES[:64], read_media_type="application/octet-stream", declared_mime_type="image/png", file_name=None
        )
        assert decided == "application/pdf"

    def test_the_declaration_decides_when_the_bytes_say_nothing(self):
        content = DocumentContent(url="file.md")
        decided = deciding_media_type(content=content, head=b"# Notes\n", read_media_type=None, declared_mime_type="text/markdown", file_name=None)
        assert decided == "text/markdown"

    def test_nothing_usable_is_unknown(self):
        content = DocumentContent(url="file")
        assert deciding_media_type(content=content, head=b"hello", read_media_type=None, declared_mime_type=None, file_name=None) is None
        assert (
            deciding_media_type(content=content, head=b"hello", read_media_type=None, declared_mime_type="application/octet-stream", file_name=None)
            is None
        )

    def test_a_declared_codec_name_is_read_as_written(self):
        """Identification reads a declared `audio/opus` as `audio/ogg`; a format check reads it as no format (R9)."""
        content = AudioContent(url="file.opus")
        decided = deciding_media_type(content=content, head=b"\x00" * 16, read_media_type=None, declared_mime_type="audio/opus", file_name=None)
        assert decided == "audio/opus"

    def test_no_head_falls_back_on_the_declaration(self):
        content = DocumentContent(url="https://example.com/contract")
        assert (
            deciding_media_type(content=content, head=None, read_media_type=None, declared_mime_type="application/pdf", file_name=None)
            == "application/pdf"
        )
