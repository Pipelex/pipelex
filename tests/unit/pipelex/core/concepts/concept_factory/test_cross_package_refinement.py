"""A concept refining another package's concept inherits the structure class the caller found for it.

The factory holds no library, so the class of a concept another package declares is given to it by name.
"""

from pipelex.core.concepts.concept_blueprint import ConceptBlueprint
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.runtime_hub import get_class_registry

REFINES = "github.com/invented/ledger-lib/ledger->invented_ledger.Invoice"


class InventedLedgerInvoice(StructuredContent):
    total: float


class TestCrossPackageRefinement:
    def test_the_class_inherits_the_base_it_is_given(self) -> None:
        get_class_registry().register_class(InventedLedgerInvoice)

        concept = ConceptFactory.make_from_blueprint(
            domain_code="invented_books",
            concept_code="TaxedInvoice",
            blueprint_or_string_description=ConceptBlueprint(description="A taxed invoice", refines=REFINES),
            cross_package_base_class_name=InventedLedgerInvoice.__name__,
        )

        structure_class = get_class_registry().get_required_base_model(name=concept.structure_class_name)
        assert structure_class.__bases__ == (InventedLedgerInvoice,)
        assert set(structure_class.model_fields) == {"total"}
        assert concept.refines == REFINES

    def test_with_no_base_the_class_holds_no_field(self) -> None:
        """What a load that resolves no dependency builds, such as a crate's, which carries no packages."""
        concept = ConceptFactory.make_from_blueprint(
            domain_code="invented_books",
            concept_code="UntracedInvoice",
            blueprint_or_string_description=ConceptBlueprint(description="A taxed invoice", refines=REFINES),
        )

        structure_class = get_class_registry().get_required_base_model(name=concept.structure_class_name)
        assert structure_class.__bases__ == (StructuredContent,)
        assert not structure_class.model_fields
