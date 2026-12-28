"""What a pipe stores besides its result: how the writes of several alternatives merge, and how many entries writes are made of."""

import random
from collections import UserList
from collections.abc import Iterator

from typing_extensions import override

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.pipe_machinery.memory_writes import AbsenceWay, AlternativeWrites, MemoryWrite, SlotTaint, merge_alternative_writes, size_of_writes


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
        absence = SlotTaint(source="step 1", origin_slot_name="note").carried_on(step="first").carried_on(step="second").carried_on(step="third")
        maybe_absent = _write().model_copy(update={"absence": absence})

        assert size_of_writes(writes={}) == 0
        assert size_of_writes(writes={"plain": _write()}) == 1
        assert size_of_writes(writes=disagreeing) == 1 + 2
        assert size_of_writes(writes={"maybe": maybe_absent}) == 1 + 3

    def test_the_way_of_an_absence_tells_every_step_in_order(self) -> None:
        """A way joining the caller's and the called pipe's tells each step once, where it first comes, and what follows as it comes."""
        origin = SlotTaint(source="step 1", origin_slot_name="note")
        caller = origin.carried_on(step="ask").carried_on(step="draft")
        called = SlotTaint(source="input 'note'", origin_slot_name="note").carried_on(step="draft").carried_on(step="review")

        joined = caller.carried_through(inner_absence=called, step="answer").carried_on(step="draft")

        assert origin.chain == ()
        assert origin.describe() == "Absence origin: step 1."
        assert caller.chain == ("ask", "draft")
        assert joined.chain == ("ask", "draft", "review", "answer", "draft")
        assert joined.chain_length == 5
        assert (joined.source, joined.origin_slot_name) == ("step 1", "note")
        assert joined.describe() == "Absence origin: step 1. Propagation: ask → draft → review → answer → draft."

    def test_two_absences_that_took_the_same_steps_are_equal(self) -> None:
        origin = SlotTaint(source="step 1", origin_slot_name="note")
        inner = SlotTaint(source="input 'note'", origin_slot_name="note")
        stepped = origin.carried_on(step="ask").carried_on(step="answer")
        joined = origin.carried_through(inner_absence=inner.carried_on(step="ask"), step="answer")

        assert stepped == joined
        assert hash(stepped) == hash(joined)
        assert stepped != origin.carried_on(step="answer").carried_on(step="ask")
        assert stepped != origin

    def test_the_way_holds_the_steps_a_copy_of_each_way_would(self) -> None:
        """Any mix of steps and joins tells what putting the steps together anew at each one tells."""
        generator = random.Random(7)
        for _ in range(200):
            origin = SlotTaint(source="step 1", origin_slot_name="note")
            known: list[tuple[SlotTaint, tuple[str, ...]]] = [(origin, ())]
            for _ in range(12):
                step = f"step {generator.randrange(6)}"
                taint, steps = generator.choice(known)
                if generator.random() < 0.4:
                    inner_taint, inner_steps = generator.choice(known)
                    known.append((taint.carried_through(inner_absence=inner_taint, step=step), tuple(dict.fromkeys((*steps, *inner_steps, step)))))
                else:
                    known.append((taint.carried_on(step=step), (*steps, step)))
                if generator.random() < 0.3:
                    # A length or a chain asked for early changes nothing of the ways built on it.
                    assert known[-1][0].chain_length == len(known[-1][1])
            generator.shuffle(known)
            assert [(taint.chain, taint.chain_length) for taint, _ in known] == [(steps, len(steps)) for _, steps in known]

    def test_a_longer_way_shares_the_steps_before_it(self) -> None:
        way = AbsenceWay(last_step="first", previous=None)
        longer_way = AbsenceWay(last_step="second", previous=way)

        assert longer_way.previous is way
        assert longer_way.steps == ("first", "second")

    def test_each_join_of_a_way_holds_only_the_steps_it_adds(self) -> None:
        """However long the way, its joins hold each of its steps once between them, whichever is counted first."""
        inner_taint = SlotTaint(source="input 'note'", origin_slot_name="note").carried_on(step="inside")
        taint = SlotTaint(source="step 1", origin_slot_name="note")
        taints: list[SlotTaint] = []
        for step_index in range(300):
            nested_taint = inner_taint.carried_through(inner_absence=inner_taint, step=f"nested {step_index}")
            taint = taint.carried_on(step=f"step {step_index}").carried_through(inner_absence=nested_taint, step=f"answer {step_index}")
            taints.append(taint)

        for ordered_taints in (taints[:150], list(reversed(taints))):
            for counted_taint in ordered_taints:
                assert counted_taint.chain_length == len(counted_taint.chain)
        held_steps = [step for each_taint in taints for step in (each_taint.way.steps_added_by_join or () if each_taint.way else ())]
        assert held_steps == list(taint.chain)
        assert len(held_steps) == 1 + 300 * 3

    def test_an_absence_carried_very_far_is_told_whole(self) -> None:
        taint = SlotTaint(source="step 1", origin_slot_name="note")
        inner_taint = SlotTaint(source="input 'note'", origin_slot_name="note").carried_on(step="inside")
        for step_index in range(2500):
            taint = taint.carried_through(inner_absence=inner_taint, step="between").carried_on(step=f"step {step_index}")

        assert taint.chain_length == len(taint.chain) == 2502
