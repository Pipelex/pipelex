"""The concepts an example of a method may name for each input: the declared one, and every one that refines it."""

from collections.abc import Callable

from pytest_mock import MockerFixture

from pipelex.interpreter_hub import get_concept_library, get_library_manager, get_required_pipe
from pipelex.libraries.concept.concept_library import ConceptLibrary
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.pipeline.manifest_presentation import example_input_slots

_BILLING = '''
domain      = "billing"
description = "Bills of the shop"

[concept]
Bill = "A bill"

[concept.PaidBill]
description = "A bill already paid"
refines     = "Bill"

[concept.LatePaidBill]
description = "A bill paid after its date"
refines     = "PaidBill"

[concept.Remark]
description = "A remark on a bill"
refines     = "Text"

[pipe.main]
type        = "PipeCompose"
description = "Tell a bill"
inputs      = { bill = "Bill", paid = "PaidBill?", remark = "Text", remarks = "Remark[]" }
output      = "Text"
template    = """
$bill
@?paid
$remark
$remarks
"""
'''

# A concept of the same code in another domain, so the bare code names two.
_ARCHIVE = """
domain      = "archive"
description = "Archives of the shop"

[concept]
PaidBill = "A bill kept in the archive"
"""


class TestExampleInputSlots:
    def test_an_example_may_name_the_concepts_a_look_at_every_one_accepts(self, load_empty_library: Callable[[], str]) -> None:
        library_id = load_empty_library()
        blueprints = [MthdsParser.make_pipelex_bundle_blueprint(mthds_content=content) for content in (_ARCHIVE, _BILLING)]
        get_library_manager().load_from_blueprints(library_id=library_id, blueprints=blueprints)
        pipe = get_required_pipe(pipe_code="billing.main")
        concept_library = get_concept_library()
        names = {name for concept in concept_library.list_concepts() for name in (concept.concept_ref, concept.simple_concept_ref)}

        slots = example_input_slots(pipe=pipe)

        for input_name, stuff_spec in pipe.inputs.items:
            accepted = {stuff_spec.concept.concept_ref, stuff_spec.concept.simple_concept_ref}
            for candidate in concept_library.list_concepts():
                if concept_library.is_compatible(tested_concept=candidate, wanted_concept=stuff_spec.concept):
                    accepted.update({candidate.concept_ref, candidate.simple_concept_ref})
            assert {name for name in names if name in slots[input_name].accepted_concepts} == accepted
            assert "billing.Unheard" not in slots[input_name].accepted_concepts
        assert "billing.LatePaidBill" in slots["bill"].accepted_concepts
        assert "native.Image" not in slots["bill"].accepted_concepts
        assert {name: (slot.required, slot.is_variable_list) for name, slot in slots.items()} == {
            "bill": (True, False),
            "paid": (False, False),
            "remark": (True, False),
            "remarks": (True, True),
        }

    def test_a_concept_is_compared_when_an_example_names_it(self, load_empty_library: Callable[[], str], mocker: MockerFixture) -> None:
        """The library's concepts are not each compared with each input, whatever the examples name."""
        library_id = load_empty_library()
        blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=_BILLING)
        get_library_manager().load_from_blueprints(library_id=library_id, blueprints=[blueprint])
        pipe = get_required_pipe(pipe_code="billing.main")
        compatibility_spy = mocker.spy(ConceptLibrary, "is_compatible")

        slots = example_input_slots(pipe=pipe)
        assert compatibility_spy.call_count == 0

        assert [("billing.PaidBill" in slots["bill"].accepted_concepts) for _ in range(3)] == [True] * 3
        assert compatibility_spy.call_count == 1
