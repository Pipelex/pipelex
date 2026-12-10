import pytest

from pipelex.core.concepts.concept import Concept
from pipelex.language.intent_hints import HintSiteValueKind
from pipelex.libraries.concept_value_kinds import CrateConceptKinds


class TestHeldConceptValueKinds:
    @pytest.mark.parametrize(
        "refines",
        [
            pytest.param("native.Text", id="first-load-refines-text"),
            # A load that finds the concept's placeholder class already registered builds it with no `refines`.
            pytest.param(None, id="placeholder-class-already-registered"),
        ],
    )
    def test_a_held_description_only_concept_is_text_valued(self, refines: str | None):
        """A description-only concept the library holds is text-valued, as the crate judges a declared one, however its
        load built it, so valid facts or `choices` on a site it types are not refused.
        """
        held_notice = Concept(
            domain_code="dep_domain",
            code="Notice",
            description="A notice",
            structure_class_name="dep_domain__Notice",
            refines=refines,
            is_described_only=True,
        )
        kinds = CrateConceptKinds(concepts={}, held_concepts={"dep->dep_domain.Notice": held_notice})
        assert kinds.kind_of(concept_ref="dep->dep_domain.Notice") == HintSiteValueKind.TEXT_VALUED
