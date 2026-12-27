"""A concept refining a method package's concept inherits that concept's fields, or the load is refused.

The consumer names the package by its address, and what it refines is enough to load the package: no pipe has to call
it. The package is shipped with the load or installed in an isolated store, so nothing reaches the network. A crate
carries no package, so a load from one still builds the refining class without its base's fields.
"""

import shutil
from pathlib import Path

import pytest
from mthds.protocol.problem.registry import CoreCode

from pipelex.core.concepts.concept import Concept
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.interpreter_hub import get_library_manager, scoped_current_library
from pipelex.libraries.exceptions import LibraryLoadingError
from pipelex.libraries.library import Library
from pipelex.libraries.library_crate import LibraryCrate
from pipelex.methods.address_dependencies import AddressDependencySources
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.pipeline.pipe_io_contracts import build_pipe_io_contracts
from tests.integration.pipelex.libraries.cases import AddressRefinesCases

ALIAS = AddressRefinesCases.DEP_ALIAS
INVOICE_REF = AddressRefinesCases.INVOICE_REF


def _load_shipped(*, consumer: str, library_id: str, methods_dir: Path = AddressRefinesCases.SHIPPED_METHODS_DIR) -> None:
    """Load a consumer with the packages of `methods_dir` shipped beside it, and nothing else."""
    get_library_manager().load_from_blueprints(
        library_id=library_id,
        blueprints=[MthdsParser.make_pipelex_bundle_blueprint(mthds_content=consumer, mthds_source=AddressRefinesCases.CONSUMER_SOURCE)],
        methods_dirs=[methods_dir],
        address_dependency_sources=AddressDependencySources.SHIPPED,
    )


def _structure_class(*, library: Library, concept_ref: str) -> type[StuffContent]:
    concept_library = library.concept_library
    return concept_library.get_structure_class(concept=concept_library.get_required_concept(concept_ref))


class TestCrossPackageRefines:
    @pytest.mark.parametrize(
        "consumer",
        [
            pytest.param(AddressRefinesCases.refining_only(), id="refines"),
            pytest.param(AddressRefinesCases.STRUCTURE_FIELD_ONLY, id="structure-field"),
            pytest.param(AddressRefinesCases.STRUCTURE_LIST_ITEM_ONLY, id="structure-list-item"),
        ],
    )
    def test_a_package_named_only_by_a_concept_ref_is_loaded(self, consumer: str) -> None:
        library_manager = get_library_manager()
        library_id, library = library_manager.open_library()
        try:
            _load_shipped(consumer=consumer, library_id=library_id)
            assert set(library.dependency_libraries) == {ALIAS}
        finally:
            library_manager.teardown(library_id=library_id)

    def test_a_package_named_only_by_a_pinned_refines_is_loaded_under_its_pin(self) -> None:
        library_manager = get_library_manager()
        library_id, library = library_manager.open_library()
        try:
            _load_shipped(consumer=AddressRefinesCases.refining_only().replace(f"{ALIAS}->", f"{ALIAS}@v1.0.0->"), library_id=library_id)
            with scoped_current_library(library_id=library_id):
                assert "total" in _structure_class(library=library, concept_ref="pkg_test_taxes.PkgTestTaxedInvoice").model_fields
            assert set(library.dependency_libraries) == {f"{ALIAS}@v1.0.0"}
        finally:
            library_manager.teardown(library_id=library_id)

    def test_a_structure_field_alone_gives_a_complete_class(self) -> None:
        library_manager = get_library_manager()
        library_id, library = library_manager.open_library()
        try:
            _load_shipped(consumer=AddressRefinesCases.STRUCTURE_FIELD_ONLY, library_id=library_id)
            with scoped_current_library(library_id=library_id):
                schema = _structure_class(library=library, concept_ref="pkg_test_taxes.PkgTestTaxFile").model_json_schema()
        finally:
            library_manager.teardown(library_id=library_id)

        assert set(schema["properties"]) == {"invoice"}

    def test_the_refining_class_inherits_the_package_s_class(self) -> None:
        library_manager = get_library_manager()
        library_id, library = library_manager.open_library()
        try:
            _load_shipped(consumer=AddressRefinesCases.refining_only(), library_id=library_id)
            with scoped_current_library(library_id=library_id):
                taxed_class = _structure_class(library=library, concept_ref="pkg_test_taxes.PkgTestTaxedInvoice")
                invoice_class = _structure_class(library=library, concept_ref=INVOICE_REF)
                taxed = taxed_class.model_validate({"total": 12.5, "vendor": "Atelier Morvan", "buyer": {"legal_name": "Maison Kerval"}})
                taxed_concept = library.concept_library.get_required_concept("pkg_test_taxes.PkgTestTaxedInvoice")
                invoice_concept = library.resolve_concept(INVOICE_REF)
                assert invoice_concept is not None
                is_compatible = library.concept_library.is_compatible(tested_concept=taxed_concept, wanted_concept=invoice_concept, strict=True)
                is_compatible_by_declaration = Concept.are_compatible_by_declaration(
                    concept_1=taxed_concept, concept_2=invoice_concept, concept_resolver=library.resolve_concept
                )
        finally:
            library_manager.teardown(library_id=library_id)

        assert taxed_class.__bases__ == (invoice_class,)
        assert set(taxed_class.model_fields) == {"total", "vendor", "buyer"}
        assert taxed.model_dump() == {"total": 12.5, "vendor": "Atelier Morvan", "buyer": {"legal_name": "Maison Kerval"}}
        assert taxed_concept.refines == INVOICE_REF
        assert is_compatible
        assert is_compatible_by_declaration

    def test_a_concept_refining_a_described_only_concept_holds_its_text(self) -> None:
        """The base is the package's text placeholder, as it is when a concept refines a described-only one of its own bundle."""
        library_manager = get_library_manager()
        library_id, library = library_manager.open_library()
        try:
            _load_shipped(consumer=AddressRefinesCases.refining_only(), library_id=library_id)
            with scoped_current_library(library_id=library_id):
                tax_remark_class = _structure_class(library=library, concept_ref="pkg_test_taxes.PkgTestTaxRemark")
                remark_class = _structure_class(library=library, concept_ref=f"{ALIAS}->pkg_test_invoicing.PkgTestRemark")
        finally:
            library_manager.teardown(library_id=library_id)

        assert tax_remark_class.__bases__ == (remark_class,)
        assert "text" in tax_remark_class.model_fields

    def test_the_io_contract_carries_the_inherited_properties(self) -> None:
        library_manager = get_library_manager()
        library_id, library = library_manager.open_library()
        try:
            _load_shipped(consumer=AddressRefinesCases.refining_only(), library_id=library_id)
            with scoped_current_library(library_id=library_id):
                pipe = library.pipe_library.get_required_pipe(pipe_code="pkg_test_taxes.pkg_test_tax_invoice")
                contracts = build_pipe_io_contracts(pipes=[pipe])
        finally:
            library_manager.teardown(library_id=library_id)

        output_schema = contracts["pkg_test_taxes.pkg_test_tax_invoice"].output.json_schema
        assert set(output_schema["properties"]) == {"total", "vendor", "buyer"}
        assert output_schema["required"] == ["total"]

    def test_a_crate_still_builds_the_refining_class_without_its_base(self) -> None:
        """A crate carries no package, so its load builds the class without the refined fields rather than refusing it.

        This is the fallback a crate carrying its packages will remove (L-261005-253b84).
        """
        blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=AddressRefinesCases.refining_only())
        concepts = {f"{blueprint.domain}.{concept_code}": concept for concept_code, concept in (blueprint.concept or {}).items()}
        library_manager = get_library_manager()
        library_id, library = library_manager.open_library()
        try:
            library_manager.load_from_crate(library_id=library_id, crate=LibraryCrate(concepts=concepts))
            with scoped_current_library(library_id=library_id):
                taxed_class = _structure_class(library=library, concept_ref="pkg_test_taxes.PkgTestTaxedInvoice")
            assert not library.dependency_libraries
        finally:
            library_manager.teardown(library_id=library_id)

        assert not taxed_class.model_fields

    def test_a_package_concept_refining_a_third_package_does_not_refuse_its_consumer(self, tmp_path: Path) -> None:
        """A package's own dependencies are not loaded, so what its concept refines among them is no fault of the consumer."""
        methods_dir = tmp_path / "methods"
        shutil.copytree(AddressRefinesCases.SHIPPED_METHODS_DIR, methods_dir)
        package_bundle = methods_dir / "invoicing" / "invoicing.mthds"
        declared = 'description = "A remark written on an invoice, described only"\n'
        package_text = package_bundle.read_text(encoding="utf-8")
        assert declared in package_text
        package_bundle.write_text(
            package_text.replace(declared, f'{declared}refines     = "github.com/invented/notes-lib/notes->invented_notes.Note"\n'), encoding="utf-8"
        )
        library_manager = get_library_manager()
        library_id, library = library_manager.open_library()
        try:
            _load_shipped(consumer=AddressRefinesCases.refining_only(), library_id=library_id, methods_dir=methods_dir)
            assert set(library.dependency_libraries) == {ALIAS}
        finally:
            library_manager.teardown(library_id=library_id)

    def test_every_unresolved_refines_of_a_load_is_an_item(self) -> None:
        library_manager = get_library_manager()
        library_id, _ = library_manager.open_library()
        consumer = AddressRefinesCases.refining_only().replace("PkgTestInvoice", "PkgTestReceipt").replace("PkgTestRemark", "PkgTestNote")
        try:
            with pytest.raises(LibraryLoadingError) as exc_info:
                _load_shipped(consumer=consumer, library_id=library_id)
        finally:
            library_manager.teardown(library_id=library_id)

        assert exc_info.value.resolve_error_code() == CoreCode.METHOD_CONCEPT_UNRESOLVED
        assert [item.field_path for item in exc_info.value.blueprint_validation_errors] == [
            "concept.PkgTestTaxedInvoice.refines",
            "concept.PkgTestTaxRemark.refines",
        ]

    def test_a_package_concept_holding_a_third_package_s_does_not_refuse_the_one_refining_it(self, tmp_path: Path) -> None:
        """The incomplete field is the package's own, so the class inheriting it is left for first use, as one holding it is."""
        methods_dir = tmp_path / "methods"
        shutil.copytree(AddressRefinesCases.SHIPPED_METHODS_DIR, methods_dir)
        package_bundle = methods_dir / "invoicing" / "invoicing.mthds"
        declared = "[concept.PkgTestInvoice.structure]\n"
        package_text = package_bundle.read_text(encoding="utf-8")
        assert declared in package_text
        note_field = 'note = { type = "concept", concept_ref = "github.com/invented/notes-lib/notes->invented_notes.Note", description = "A note" }\n'
        package_bundle.write_text(package_text.replace(declared, f"{declared}{note_field}"), encoding="utf-8")
        library_manager = get_library_manager()
        library_id, library = library_manager.open_library()
        try:
            _load_shipped(consumer=AddressRefinesCases.refining_only(), library_id=library_id, methods_dir=methods_dir)
            with scoped_current_library(library_id=library_id):
                taxed_class = _structure_class(library=library, concept_ref="pkg_test_taxes.PkgTestTaxedInvoice")
        finally:
            library_manager.teardown(library_id=library_id)

        assert set(taxed_class.model_fields) == {"note", "total", "vendor", "buyer"}
