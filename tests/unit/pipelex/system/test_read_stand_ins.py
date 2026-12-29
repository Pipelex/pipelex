"""The stand-ins a validation's dry run gives for the texts its method's values name by an address: who sees them, and for how long."""

import asyncio

import pytest

from pipelex.base_exceptions import PipelexUnexpectedError
from pipelex.system.read_stand_ins import (
    ReadStandIns,
    ensure_reads_not_stood_in,
    get_read_stand_ins,
    get_read_stand_ins_for,
    reading_if_given,
    scoped_read_stand_ins,
)

STAND_INS = ReadStandIns(text="a stand-in", json_text='{"a": "stand-in"}')
OTHER_STAND_INS = ReadStandIns(text="another stand-in", json_text="{}")


@pytest.mark.asyncio(loop_scope="class")
class TestReadStandIns:
    async def test_they_are_in_scope_only_inside_the_block(self) -> None:
        assert get_read_stand_ins() is None
        with scoped_read_stand_ins(read_stand_ins=STAND_INS):
            assert get_read_stand_ins() == STAND_INS
            with scoped_read_stand_ins(read_stand_ins=OTHER_STAND_INS):
                assert get_read_stand_ins() == OTHER_STAND_INS
            assert get_read_stand_ins() == STAND_INS
        assert get_read_stand_ins() is None

    async def test_a_block_that_raises_leaves_none_in_scope(self) -> None:
        msg = "stopped"
        with pytest.raises(ValueError, match=msg), scoped_read_stand_ins(read_stand_ins=STAND_INS):
            raise ValueError(msg)
        assert get_read_stand_ins() is None

    async def test_the_tasks_and_threads_of_the_block_see_them(self) -> None:
        async def seen_by_a_task() -> ReadStandIns | None:
            await asyncio.sleep(0)
            return get_read_stand_ins()

        with scoped_read_stand_ins(read_stand_ins=STAND_INS):
            by_tasks = await asyncio.gather(seen_by_a_task(), seen_by_a_task())
            by_thread = await asyncio.to_thread(get_read_stand_ins)
        assert by_tasks == [STAND_INS, STAND_INS]
        assert by_thread == STAND_INS

    async def test_a_task_beside_the_block_neither_sees_them_nor_ends_them(self) -> None:
        opened = asyncio.Event()
        looked = asyncio.Event()

        async def validation() -> ReadStandIns | None:
            with scoped_read_stand_ins(read_stand_ins=STAND_INS):
                opened.set()
                await looked.wait()
                return get_read_stand_ins()

        async def run_beside_it() -> ReadStandIns | None:
            await opened.wait()
            seen = get_read_stand_ins()
            looked.set()
            return seen

        seen_by_validation, seen_beside_it = await asyncio.gather(validation(), run_beside_it())
        assert seen_by_validation == STAND_INS
        assert seen_beside_it is None

    async def test_a_reader_with_no_stand_in_is_a_fault_only_inside_the_block(self) -> None:
        ensure_reads_not_stood_in(what="a local file")
        with scoped_read_stand_ins(read_stand_ins=STAND_INS), pytest.raises(PipelexUnexpectedError, match="a local file"):
            ensure_reads_not_stood_in(what="a local file")

    async def test_an_address_the_caller_gave_has_no_stand_in(self) -> None:
        given = STAND_INS.model_copy(update={"given_addresses": frozenset({"notes/given.txt"})})
        with scoped_read_stand_ins(read_stand_ins=given):
            assert get_read_stand_ins_for(address="notes/given.txt") is None
            assert get_read_stand_ins_for(address="notes/other.txt") == given
            with reading_if_given(address="notes/given.txt"):
                ensure_reads_not_stood_in(what="a local file")
            with reading_if_given(address="notes/other.txt"), pytest.raises(PipelexUnexpectedError):
                ensure_reads_not_stood_in(what="a local file")
            assert get_read_stand_ins() == given
