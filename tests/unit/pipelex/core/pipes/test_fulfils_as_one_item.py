import pytest

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.pipes.variable_multiplicity import AuthoredPresence


def _spec(
    *, multiplicity: bool | int | None, concept_code: NativeConceptCode = NativeConceptCode.TEXT, presence: AuthoredPresence = AuthoredPresence.PLAIN
) -> StuffSpec:
    return StuffSpec(concept=ConceptFactory.make_native_concept(native_concept_code=concept_code), multiplicity=multiplicity, presence=presence)


class TestFulfilsAsOneItem:
    @pytest.mark.parametrize(
        ("given_multiplicity", "declared_multiplicity", "expected"),
        [
            pytest.param(None, True, True, id="one-value-under-an-open-list"),
            pytest.param(1, True, True, id="a-count-of-one-under-an-open-list"),
            pytest.param(True, True, False, id="a-list-needs-no-wrap"),
            pytest.param(3, True, False, id="a-fixed-count-needs-no-wrap"),
            pytest.param(None, 3, False, id="one-value-under-a-fixed-count"),
            # `True == 1` in Python: a count of one is the single form, never an open list.
            pytest.param(None, 1, False, id="one-value-under-a-count-of-one"),
            pytest.param(None, None, False, id="one-value-under-one-value"),
            pytest.param(True, None, False, id="a-list-under-one-value"),
        ],
    )
    def test_multiplicities(self, given_multiplicity: bool | int | None, declared_multiplicity: bool | int | None, expected: bool) -> None:
        given_spec = _spec(multiplicity=given_multiplicity)

        assert given_spec.fulfils_as_one_item(list_spec=_spec(multiplicity=declared_multiplicity)) is expected

    @pytest.mark.parametrize("concept_code", [NativeConceptCode.ANYTHING, NativeConceptCode.DYNAMIC])
    def test_one_value_that_may_be_a_list_does_not_fulfil_a_list(self, concept_code: NativeConceptCode) -> None:
        list_spec = _spec(multiplicity=True, concept_code=NativeConceptCode.ANYTHING)

        assert not _spec(multiplicity=None, concept_code=concept_code).fulfils_as_one_item(list_spec=list_spec)
        assert _spec(multiplicity=None).fulfils_as_one_item(list_spec=list_spec)

    def test_a_value_that_may_be_absent_does_not_fulfil_a_list(self) -> None:
        given_spec = _spec(multiplicity=None, presence=AuthoredPresence.OPTIONAL)

        assert not given_spec.fulfils_as_one_item(list_spec=_spec(multiplicity=True))
