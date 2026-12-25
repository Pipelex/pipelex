"""What a pipe stores besides its result: how the writes of several alternatives merge, and how many entries writes are made of."""

from collections import UserList
from collections.abc import Iterator

from typing_extensions import override

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.pipe_machinery.memory_writes import AlternativeWrites, MemoryWrite, SlotTaint, merge_alternative_writes, size_of_writes


class _Alternatives(UserList[AlternativeWrites]):
    """Alternatives counting how many times they are gone through."""

    nb_passes = 0

    @override
    def __iter__(self) -> Iterator[AlternativeWrites]:
        self.nb_passes += 1
        return super().__iter__()


def _write(*, concept_code: NativeConceptCode = NativeConceptCode.TEXT, is_always_written: bool = True) -> MemoryWrite:
    concept = ConceptFactory.make_native_concept(native_concept_code=concept_code)
    return MemoryWrite(stuff_spec=StuffSpec(concept=concept), is_always_written=is_always_written)


class TestMemoryWrites:
    def test_a_name_is_always_written_when_every_alternative_always_writes_it(self) -> None:
        merged = merge_alternative_writes(
            alternatives=[
                AlternativeWrites(label="outcome 'first'", writes={"shared": _write(), "own": _write(), "sometimes": _write()}),
                AlternativeWrites(
                    label="outcome 'second'", writes={"late": _write(), "sometimes": _write(is_always_written=False), "shared": _write()}
                ),
            ]
        )

        assert {name: memory_write.is_always_written for name, memory_write in merged.items()} == {
            "shared": True,
            "own": False,
            "sometimes": False,
            "late": False,
        }
        assert list(merged) == ["shared", "own", "sometimes", "late"], "names come in the order the alternatives first store them"

    def test_alternatives_storing_a_name_under_different_concepts_disagree(self) -> None:
        merged = merge_alternative_writes(
            alternatives=[
                AlternativeWrites(label="outcome 'first'", writes={"kept": _write()}),
                AlternativeWrites(label="outcome 'silent'", writes={}),
                AlternativeWrites(label="outcome 'second'", writes={"kept": _write(concept_code=NativeConceptCode.NUMBER)}),
            ]
        )

        assert merged["kept"].stuff_spec is None
        assert merged["kept"].disagreement is not None
        assert [stored_spec.stored_by for stored_spec in merged["kept"].disagreement.stored_specs] == ["outcome 'first'", "outcome 'second'"]

    def test_the_alternatives_are_gone_through_as_often_however_many_names_they_store(self) -> None:
        few, many = (
            _Alternatives(AlternativeWrites(label=f"outcome '{index}'", writes={f"name_{index}": _write()}) for index in range(nb_alternatives))
            for nb_alternatives in (2, 50)
        )

        assert len(merge_alternative_writes(alternatives=few)) == 2
        assert len(merge_alternative_writes(alternatives=many)) == 50
        assert few.nb_passes == many.nb_passes

    def test_the_size_of_writes_counts_names_disagreeing_values_and_the_way_an_absence_took(self) -> None:
        disagreeing = merge_alternative_writes(
            alternatives=[
                AlternativeWrites(label="outcome 'first'", writes={"kept": _write()}),
                AlternativeWrites(label="outcome 'second'", writes={"kept": _write(concept_code=NativeConceptCode.NUMBER)}),
            ]
        )
        absence = SlotTaint(source="step 1", origin_slot_name="note", chain=("first", "second", "third"))
        maybe_absent = _write().model_copy(update={"absence": absence})

        assert size_of_writes(writes={}) == 0
        assert size_of_writes(writes={"plain": _write()}) == 1
        assert size_of_writes(writes=disagreeing) == 1 + 2
        assert size_of_writes(writes={"maybe": maybe_absent}) == 1 + 3
