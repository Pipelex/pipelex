"""The document analyzer follows a dotted reference through the structure of the input it starts from."""

from collections.abc import Callable

import pytest

from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.interpreter_hub import get_library_manager
from pipelex.kernel.prompt_references import DocumentReferenceKind
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.pipe_operators.shared.template_document_analyzer import TemplateDocumentAnalyzer
from pipelex.runtime_hub import get_class_registry

_DOMAIN = "claim_fields"

_BUNDLE = """
domain = "claim_fields"
description = "Claims whose files are fields of a structure"

[concept.SignedForm]
description = "A form somebody signed"
refines = "native.Document"

[concept.Visit]
description = "An inspector's visit"
[concept.Visit.structure]
report = { type = "concept", concept_ref = "native.Document", description = "The inspector's report" }

[concept.Inspection]
description = "An inspection"
[concept.Inspection.structure]
visit = { type = "concept", concept_ref = "claim_fields.Visit", description = "The visit" }

[concept.Claim]
description = "A parcel claim"
[concept.Claim.structure]
title = { type = "text", description = "The claim's title", required = true }
form = { type = "concept", concept_ref = "native.Document", description = "The claim form", required = true }
signed_form = { type = "concept", concept_ref = "claim_fields.SignedForm", description = "The signed form" }
photo = { type = "concept", concept_ref = "native.Image", description = "The damage" }
annexes = { type = "list", item_type = "concept", item_concept_ref = "native.Document", description = "The annexes" }
visits = { type = "list", item_type = "concept", item_concept_ref = "claim_fields.Visit", description = "Every visit" }
inspection = { type = "concept", concept_ref = "claim_fields.Inspection", description = "The inspection" }

[concept.PressReview]
description = "What the press says of a parcel"
refines = "native.SearchResult"

[concept.Report]
description = "A report resting on searches and on files of its own"
[concept.Report.structure]
search = { type = "concept", concept_ref = "native.SearchResult", description = "The search it rests on" }
review = { type = "concept", concept_ref = "claim_fields.PressReview", description = "The press review" }
sources = { type = "list", item_type = "concept", item_concept_ref = "native.Document", description = "The files it rests on" }
"""


class DocumentAnalyzerInsert(StructuredContent):
    page: DocumentContent


class DocumentAnalyzerBinder(StructuredContent):
    sheets: ListContent[DocumentContent]
    cover: DocumentContent | TextContent
    note: TextContent | DocumentContent | None
    notes: TextContent | list[DocumentContent]
    loose: list[TextContent | DocumentContent]
    insert: TextContent | DocumentAnalyzerInsert


_CLASS_BACKED_CONCEPT = """
[concept.Binder]
description = "A binder of sheets"
structure = "DocumentAnalyzerBinder"
"""


class TestTemplateDocumentAnalyzerFields:
    def _references(
        self,
        load_empty_library: Callable[[], str],
        *,
        template_source: str,
        input_specs: dict[str, str],
        bundle: str = _BUNDLE,
    ) -> list[tuple[str, DocumentReferenceKind]]:
        blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=bundle, mthds_source="claims.mthds")
        get_library_manager().load_from_blueprints(library_id=load_empty_library(), blueprints=[blueprint])
        references = TemplateDocumentAnalyzer.analyze_template_for_documents(
            template_source=template_source, input_specs=input_specs, domain_code=_DOMAIN
        )
        return [(reference.variable_path, reference.kind) for reference in references]

    @pytest.mark.parametrize(
        ("template_source", "expected_path", "expected_kind"),
        [
            pytest.param("Form: $claim.form", "claim.form", DocumentReferenceKind.DIRECT, id="inline"),
            pytest.param("@claim.form", "claim.form", DocumentReferenceKind.DIRECT, id="block"),
            pytest.param("{{ claim.form }}", "claim.form", DocumentReferenceKind.DIRECT, id="jinja2"),
            pytest.param("$claim.signed_form", "claim.signed_form", DocumentReferenceKind.DIRECT, id="refined_document_that_is_optional"),
            pytest.param("{{ claim.signed_form|default('none') }}", "claim.signed_form", DocumentReferenceKind.DIRECT, id="default"),
            pytest.param("{{ claim.form if claim.title else 'none' }}", "claim.form", DocumentReferenceKind.DIRECT, id="conditional"),
            pytest.param(
                "{% set form = claim.form %}{% set shown = form %}{{ shown }}", "claim.form", DocumentReferenceKind.DIRECT, id="through_two_set_names"
            ),
            pytest.param("{% with form = claim.form %}{{ form }}{% endwith %}", "claim.form", DocumentReferenceKind.DIRECT, id="through_a_with"),
            pytest.param(
                "{% macro show(file) %}{{ file }}{% endmacro %}{{ show(claim.form) }}",
                "claim.form",
                DocumentReferenceKind.DIRECT,
                id="through_a_macro",
            ),
            pytest.param("$claim.inspection.visit.report", "claim.inspection.visit.report", DocumentReferenceKind.DIRECT, id="three_levels_down"),
            pytest.param(
                "{% if claim.annexes %}$claim.annexes{% endif %}", "claim.annexes", DocumentReferenceKind.DIRECT_LIST, id="printed_under_its_guard"
            ),
        ],
    )
    def test_a_printed_document_field_is_a_reference(
        self, load_empty_library: Callable[[], str], template_source: str, expected_path: str, expected_kind: DocumentReferenceKind
    ) -> None:
        assert self._references(load_empty_library, template_source=template_source, input_specs={"claim": "Claim"}) == [
            (expected_path, expected_kind)
        ]

    @pytest.mark.parametrize(
        ("template_source", "input_spec", "expected"),
        [
            pytest.param(
                "{% for annex in claim.annexes %}{{ annex }}{% endfor %}",
                "Claim",
                [("claim.annexes[]", DocumentReferenceKind.DIRECT)],
                id="list_of_documents",
            ),
            pytest.param(
                "{% for visit in claim.visits %}{{ visit.report }}{% endfor %}",
                "Claim",
                [("claim.visits[].report", DocumentReferenceKind.DIRECT)],
                id="list_of_structures",
            ),
            pytest.param(
                "{% for one in claim %}{{ one.form }}{{ one.annexes }}{% for visit in one.visits %}{{ visit.report }}{% endfor %}{% endfor %}",
                "Claim[]",
                [
                    ("claim[].form", DocumentReferenceKind.DIRECT),
                    ("claim[].annexes", DocumentReferenceKind.DIRECT_LIST),
                    ("claim[].visits[].report", DocumentReferenceKind.DIRECT),
                ],
                id="list_input",
            ),
            pytest.param(
                "{% for claim in claim %}{{ claim.form }}{% endfor %}",
                "Claim[]",
                [("claim[].form", DocumentReferenceKind.DIRECT)],
                id="loop_variable_named_as_the_input",
            ),
        ],
    )
    def test_a_document_printed_in_a_loop_is_a_reference_crossing_the_list(
        self, load_empty_library: Callable[[], str], template_source: str, input_spec: str, expected: list[tuple[str, DocumentReferenceKind]]
    ) -> None:
        assert self._references(load_empty_library, template_source=template_source, input_specs={"claim": input_spec}) == expected

    @pytest.mark.parametrize(
        ("template_source", "input_spec"),
        [
            pytest.param("$claim.title", "Claim", id="text_field"),
            pytest.param("$claim.photo", "Claim", id="image_field"),
            pytest.param("$claim.inspection", "Claim", id="structure_holding_a_document"),
            pytest.param("$claim.missing.form", "Claim", id="unknown_field"),
            pytest.param("$claim.form.title", "Claim", id="field_of_the_document"),
            pytest.param("$claim.visits.report", "Claim", id="field_of_a_list"),
            pytest.param("$claim.form", "Claim[]", id="field_of_a_list_input"),
            pytest.param("$claim.form", "Dynamic", id="dynamic"),
            pytest.param("$claim.form", "Anything", id="anything"),
            pytest.param("$claim.url", "Document", id="field_of_a_document_input"),
            pytest.param("{% if claim.form %}yes{% endif %}", "Claim", id="presence_check"),
            pytest.param("{% if claim.form == none %}no form{% endif %}", "Claim", id="comparison"),
            pytest.param("{{ claim.form and 'A form was filed.' }}", "Claim", id="presence_check_in_an_and"),
            pytest.param("{{ claim.annexes|length }}", "Claim", id="count"),
            pytest.param("{{ claim.annexes|map(attribute='title')|join(', ') }}", "Claim", id="titles_of_a_list"),
            pytest.param("{{ claim.annexes[0] }}", "Claim", id="one_item_of_a_list"),
            pytest.param("{% for annex in claim.annexes %}{{ annex.title }}{% endfor %}", "Claim", id="titles_in_a_loop"),
            pytest.param("{% for visit in claim.visits %}{{ visit }}{% endfor %}", "Claim", id="structures_in_a_loop"),
            pytest.param("{% for annex in claim.annexes[:1] %}{{ annex.title }}{% endfor %}", "Claim", id="loop_over_a_slice"),
            pytest.param("{% for annex in claim.annexes or [] %}{{ annex.title }}{% endfor %}", "Claim", id="loop_over_a_list_or_none"),
            pytest.param("{% set annexes = claim.annexes %}{% for annex in annexes %}{{ annex.title }}{% endfor %}", "Claim", id="set_then_loop"),
        ],
    )
    def test_any_other_read_is_no_reference(self, load_empty_library: Callable[[], str], template_source: str, input_spec: str) -> None:
        assert self._references(load_empty_library, template_source=template_source, input_specs={"claim": input_spec}) == []

    @pytest.mark.parametrize(
        ("template_source", "input_spec"),
        [
            pytest.param("$source.sources", "SearchResult", id="of_the_input"),
            pytest.param("$source.search.sources", "Report", id="of_a_field"),
            pytest.param("$source.sources", "PressReview", id="of_a_concept_refining_it"),
            pytest.param("$source.review.sources", "Report", id="of_a_field_holding_a_concept_refining_it"),
            pytest.param("{% for page in source.sources %}{{ page }}{% endfor %}", "SearchResult", id="each_in_a_loop"),
            pytest.param("{% for report in source %}{{ report.search.sources }}{% endfor %}", "Report[]", id="of_an_item_of_a_list"),
        ],
    )
    def test_the_sources_of_a_search_are_no_reference(self, load_empty_library: Callable[[], str], template_source: str, input_spec: str) -> None:
        """They cite web pages, which no model reads as files, though each is typed as a document."""
        assert self._references(load_empty_library, template_source=template_source, input_specs={"source": input_spec}) == []

    def test_a_field_named_sources_of_another_structure_is_a_reference(self, load_empty_library: Callable[[], str]) -> None:
        assert self._references(load_empty_library, template_source="$report.sources", input_specs={"report": "Report"}) == [
            ("report.sources", DocumentReferenceKind.DIRECT_LIST)
        ]

    @pytest.mark.parametrize(
        ("field_path", "expected_kind"),
        [
            pytest.param("sheets", DocumentReferenceKind.DIRECT_LIST, id="list_content"),
            pytest.param("cover", DocumentReferenceKind.DIRECT, id="document_first_in_a_union"),
            pytest.param("note", DocumentReferenceKind.DIRECT, id="document_second_in_a_union"),
            pytest.param("notes", DocumentReferenceKind.DIRECT_LIST, id="list_in_a_union"),
            pytest.param("loose", DocumentReferenceKind.DIRECT_LIST, id="union_in_a_list"),
            pytest.param("insert.page", DocumentReferenceKind.DIRECT, id="past_a_union"),
        ],
    )
    def test_a_field_a_python_class_types_is_followed(
        self, load_empty_library: Callable[[], str], field_path: str, expected_kind: DocumentReferenceKind
    ) -> None:
        """A structure class written in Python may type a field in ways a method's own structure cannot, a union in any order included."""
        library_id = load_empty_library()
        get_class_registry().register_class(DocumentAnalyzerBinder)

        references = self._references(
            lambda: library_id, template_source=f"$binder.{field_path}", input_specs={"binder": "Binder"}, bundle=_BUNDLE + _CLASS_BACKED_CONCEPT
        )

        assert references == [(f"binder.{field_path}", expected_kind)]
