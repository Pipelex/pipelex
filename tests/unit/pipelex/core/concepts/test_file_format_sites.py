"""Where a value's files sit and the formats each may be, and the type a read file is judged on (spec: mthds-format.md,
"File Formats").
"""

from pathlib import Path

import pytest

from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.concept_blueprint import ConceptBlueprint
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.concept_meaning_resolution import resolve_meaning_facts
from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint, ConceptStructureBlueprintFieldType
from pipelex.core.concepts.file_format_sites import FileFormatSites, deciding_media_type
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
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


def _cross_domain_concepts() -> dict[str, Concept]:
    """A holder in `alpha` whose `contract` field holds alpha's PDF-only contract, refined in `beta`, which has a contract
    of its own taking any format: the inherited field still holds alpha's.
    """
    built = [
        ConceptFactory.make_from_blueprint(
            domain_code="alpha",
            concept_code="Contract",
            blueprint_or_string_description=ConceptBlueprint(description="A contract", refines="Document", file_formats=["pdf"]),
        ),
        ConceptFactory.make_from_blueprint(
            domain_code="alpha",
            concept_code="Holder",
            blueprint_or_string_description=ConceptBlueprint(
                description="A holder",
                structure={
                    "contract": ConceptStructureBlueprint(
                        description="The contract", type=ConceptStructureBlueprintFieldType.CONCEPT, concept_ref="Contract"
                    ),
                },
            ),
        ),
        ConceptFactory.make_from_blueprint(
            domain_code="beta",
            concept_code="Contract",
            blueprint_or_string_description=ConceptBlueprint(description="Another contract", refines="Document"),
        ),
        ConceptFactory.make_from_blueprint(
            domain_code="beta",
            concept_code="Holder",
            blueprint_or_string_description=ConceptBlueprint(description="A holder of beta", refines="alpha.Holder"),
        ),
    ]
    return {concept.concept_ref: concept for concept in resolve_meaning_facts(concepts=built, visible_concepts_by_ref={})}


class TestFileFormatSites:
    def test_a_refinement_inherits_its_base_formats(self):
        concepts = _concepts()
        assert concepts["claims.SignedContract"].meaning_facts is not None
        assert concepts["claims.SignedContract"].meaning_facts.file_formats == ["pdf", "docx"]

    def test_the_value_itself_is_named_mime_type(self):
        sites = FileFormatSites(root_formats=["pdf"], root_fields=None)
        assert sites.site_at(path=()) == (["pdf"], "mime_type")
        # An item of a plural value is judged as the value, and its position adds no segment.
        assert sites.site_at(path=(2,)) == (["pdf"], "mime_type")

    def test_a_field_takes_its_own_list_else_its_concept_s(self):
        concepts = _concepts()
        sites = FileFormatSites.make_from_concept(concept=concepts["claims.Claim"])
        assert sites.site_at(path=("contract",)) == (["pdf", "docx"], "contract.mime_type")
        assert sites.site_at(path=("scan",)) == (["pdf"], "scan.mime_type")
        assert sites.site_at(path=("photos", 0)) == (["pdf", "docx"], "photos.mime_type")
        assert sites.site_at(path=("note",)) == (None, "note.mime_type")
        assert sites.site_at(path=("unknown_field",)) == (None, "unknown_field.mime_type")

    def test_an_inherited_field_holds_the_concept_of_the_domain_declaring_it(self):
        """`beta.Holder` refines `alpha.Holder`: its `contract` field is alpha's, whose formats a bare `Contract` resolved
        in beta, which takes any format, would lose.
        """
        concepts = _cross_domain_concepts()
        sites = FileFormatSites.make_from_concept(concept=concepts["beta.Holder"])
        assert sites.site_at(path=("contract",)) == (["pdf"], "contract.mime_type")

    def test_the_sites_survive_the_spec_s_serialized_form(self):
        """A pipe sent to a worker carries its specs serialized, its concepts without their resolved facts: the sites ride
        the spec itself, so the worker checks the same files.
        """
        concepts = _concepts()
        claim = concepts["claims.Claim"]
        spec = StuffSpec(concept=claim, file_formats=None, file_format_fields=claim.file_format_fields)
        round_tripped = StuffSpec.model_validate(spec.model_dump(mode="json", serialize_as_any=True))
        assert round_tripped.concept.file_format_fields is None
        sites = FileFormatSites.make_from_stuff_spec(stuff_spec=round_tripped)
        assert sites.site_at(path=("contract",)) == (["pdf", "docx"], "contract.mime_type")
        assert sites.site_at(path=("photos", 3)) == (["pdf", "docx"], "photos.mime_type")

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

    @pytest.mark.parametrize(
        ("file_name", "head", "expected"),
        [
            pytest.param("notes.md", b"# Notes\n", "text/markdown", id="markdown"),
            pytest.param("data.csv", b"a,b\n1,2\n", "text/csv", id="csv"),
            pytest.param("logo.svg", b"<svg xmlns='http://www.w3.org/2000/svg'/>", "image/svg+xml", id="svg"),
        ],
    )
    def test_the_name_decides_last_when_nothing_else_does(self, file_name: str, head: bytes, expected: str):
        """A text file's bytes identify nothing: given no declared type, its name's extension decides before unknown."""
        content = DocumentContent(url=file_name)
        assert deciding_media_type(content=content, head=head, read_media_type=None, declared_mime_type=None, file_name=file_name) == expected

    def test_the_name_never_overrides_the_bytes_or_the_declaration(self):
        content = DocumentContent(url="scan.md")
        assert deciding_media_type(content=content, head=PDF_BYTES[:64], read_media_type=None, declared_mime_type=None, file_name="scan.md") == (
            "application/pdf"
        )
        assert (
            deciding_media_type(content=content, head=b"plain", read_media_type=None, declared_mime_type="text/csv", file_name="scan.md")
            == "text/csv"
        )

    def test_no_head_falls_back_on_the_declaration(self):
        content = DocumentContent(url="https://example.com/contract")
        assert (
            deciding_media_type(content=content, head=None, read_media_type=None, declared_mime_type="application/pdf", file_name=None)
            == "application/pdf"
        )
