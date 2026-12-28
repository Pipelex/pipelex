"""The aliases of a list with gaps while a pipe reads the list without them: linked, read and written as those of any list."""

from typing import cast

import pytest

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.absence import AbsenceKind, AbsenceRecord
from pipelex.core.memory.exceptions import WorkingMemoryConsistencyError
from pipelex.core.memory.working_memory import MAIN_STUFF_NAME, WorkingMemory
from pipelex.core.stuffs.gap_content import GapContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff import Stuff
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.core.stuffs.text_content import TextContent
from pipelex.runtime_bridge.primitives.hydration import hydrate_working_memory

_ABSENCE = AbsenceRecord(variable_name="notes", kind=AbsenceKind.DECLARED_ABSENT, reason="Nothing to note.", producing_pipe="take_notes")


def _list_stuff(*items: str, name: str, is_with_gap: bool = False) -> Stuff:
    contents: list[StuffContent] = [TextContent(text=item) for item in items]
    if is_with_gap:
        contents.insert(1, GapContent(record=_ABSENCE))
    return StuffFactory.make_stuff(
        concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.TEXT),
        content=ListContent[StuffContent](items=contents),
        name=name,
    )


def _memory(*, is_with_gap: bool = True, aliases: list[str] | None = None) -> WorkingMemory:
    memory = WorkingMemory()
    memory.add_new_stuff(name="other", stuff=_list_stuff("x", name="other"))
    memory.add_new_stuff(name="notes", stuff=_list_stuff("a", "b", name="notes", is_with_gap=is_with_gap), aliases=aliases or ["fast"])
    return memory


def _read(memory: WorkingMemory, *, name: str) -> str:
    """The items a name reads, `-` standing for a gap, as the accessors and the templates both read them."""
    content = cast("ListContent[StuffContent]", memory.get_stuff(name).content)
    slots = "".join("-" if isinstance(item, GapContent) else item.rendered_plain() for item in content.items)
    assert len(memory.generate_context()[name]) == len(slots)
    return slots


class TestWorkingMemoryListsWithGaps:
    def test_an_alias_keeps_reading_the_gaps_and_is_an_alias_again_once_the_list_is_given_back(self) -> None:
        memory = _memory()
        before = memory.make_deep_copy()

        kept_lists = memory.hand_over_without_gaps(names=["notes"])
        assert (_read(memory, name="notes"), _read(memory, name="fast")) == ("ab", "a-b")
        assert sorted(memory.list_keys()) == ["fast", "notes", "other"]
        memory.take_back_with_gaps(kept_lists=kept_lists)

        assert (memory.root, memory.aliases) == (before.root, before.aliases)

    @pytest.mark.parametrize(("target", "read_meanwhile", "read_after"), [("notes", "ab", "a-b"), ("other", "x", "x")])
    def test_an_alias_is_linked_again_while_the_list_is_read_without_its_gaps(self, target: str, read_meanwhile: str, read_after: str) -> None:
        memory = _memory()

        kept_lists = memory.hand_over_without_gaps(names=["notes"])
        memory.add_alias("fast", target=target)
        assert _read(memory, name="fast") == read_meanwhile
        memory.take_back_with_gaps(kept_lists=kept_lists)

        assert _read(memory, name="fast") == read_after
        assert memory.aliases == {"fast": target}

    @pytest.mark.parametrize("is_with_gap", [True, False])
    def test_a_name_holding_another_value_is_never_linked(self, is_with_gap: bool) -> None:
        memory = _memory(is_with_gap=is_with_gap)

        memory.hand_over_without_gaps(names=["notes"])
        with pytest.raises(WorkingMemoryConsistencyError, match="already exists"):
            memory.add_alias("other", target="notes")
        # An alias that is given a value of its own meanwhile is no longer one.
        memory.add_new_stuff(name="fast", stuff=_list_stuff("y", name="fast"))
        with pytest.raises(WorkingMemoryConsistencyError, match="already exists"):
            memory.add_alias("fast", target="notes")
        assert _read(memory, name="fast") == "y"

    def test_an_alias_is_linked_again_on_a_worker(self) -> None:
        memory = _memory()

        kept_lists = memory.hand_over_without_gaps(names=["notes"])
        worker_memory = hydrate_working_memory(memory.dump_for_transport())
        assert (_read(worker_memory, name="notes"), _read(worker_memory, name="fast")) == ("ab", "a-b")
        worker_memory.add_alias("fast", target="notes")
        worker_memory.take_back_with_gaps(kept_lists=kept_lists)

        assert _read(worker_memory, name="fast") == "a-b"
        assert worker_memory.aliases == {"fast": "notes"}

    @pytest.mark.parametrize("is_with_gap", [True, False])
    def test_an_alias_follows_what_is_written_under_the_name_meanwhile(self, is_with_gap: bool) -> None:
        memory = _memory(is_with_gap=is_with_gap)
        kept_lists = memory.hand_over_without_gaps(names=["notes"])

        memory.add_new_stuff(name="notes", stuff=_list_stuff("z", name="notes"))
        assert _read(memory, name="fast") == "z"
        memory.take_back_with_gaps(kept_lists=kept_lists)

        assert [_read(memory, name=name) for name in ("notes", "fast")] == ["z", "z"]

    @pytest.mark.parametrize("is_with_gap", [True, False])
    def test_an_alias_of_a_name_made_absent_meanwhile_reads_its_absence(self, is_with_gap: bool) -> None:
        memory = _memory(is_with_gap=is_with_gap)
        kept_lists = memory.hand_over_without_gaps(names=["notes"])

        memory.record_resolved_absence(_ABSENCE)
        assert memory.resolve_stuff("fast") == _ABSENCE
        memory.take_back_with_gaps(kept_lists=kept_lists)

        assert memory.resolve_stuff("fast") == _ABSENCE

    def test_pipes_inside_one_another_each_give_back_what_they_took(self) -> None:
        memory = _memory(aliases=["fast", MAIN_STUFF_NAME])
        before = memory.make_deep_copy()

        outer = memory.hand_over_without_gaps(names=[MAIN_STUFF_NAME])
        inner = memory.hand_over_without_gaps(names=["notes", "fast"])
        assert [_read(memory, name=name) for name in ("notes", "fast", MAIN_STUFF_NAME)] == ["ab", "ab", "ab"]
        memory.take_back_with_gaps(kept_lists=inner)
        assert [_read(memory, name=name) for name in ("notes", "fast", MAIN_STUFF_NAME)] == ["a-b", "a-b", "ab"]
        memory.take_back_with_gaps(kept_lists=outer)

        assert (memory.root, memory.aliases) == (before.root, before.aliases)
