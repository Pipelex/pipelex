"""The turns fetches take are shared out between the callers waiting for one."""

from __future__ import annotations

import asyncio

import pytest

from pipelex.methods.fetch_turns import FetchTurns


class TestFetchTurns:
    def test_a_caller_with_many_fetches_waiting_does_not_hold_back_another(self) -> None:
        turns = FetchTurns(max_running=2)
        busy = [turns.ask(caller_id="busy") for _ in range(5)]
        other = turns.ask(caller_id="other")
        assert [turn.is_given for turn in busy] == [True, True, False, False, False]
        assert not other.is_given

        turns.end(turn=busy[0])

        # The other caller asked last, and has no fetch running, so the turn that freed is its own.
        assert other.is_given
        assert not busy[2].is_given
        turns.end(turn=other)
        assert busy[2].is_given
        assert not busy[3].is_given

    @pytest.mark.parametrize("busy_callers", [["busy"], ["busy", "busier"]])
    def test_callers_with_a_backlog_do_not_serve_it_before_a_newcomer(self, busy_callers: list[str]) -> None:
        """One turn per busy caller: at each turn that frees, its caller has as few fetches running as the newcomer."""
        turns = FetchTurns(max_running=len(busy_callers))
        running = [turns.ask(caller_id=caller_id) for caller_id in busy_callers]
        backlog = [turns.ask(caller_id=caller_id) for _ in range(5) for caller_id in busy_callers]
        newcomer = turns.ask(caller_id="newcomer")

        turns.end(turn=running[0])

        assert newcomer.is_given
        assert not any(turn.is_given for turn in backlog)
        turns.end(turn=newcomer)
        assert [turn.is_given for turn in backlog].count(True) == 1

    def test_equal_callers_are_served_in_the_order_they_asked(self) -> None:
        turns = FetchTurns(max_running=1)
        running = turns.ask(caller_id=None)
        waiting = [turns.ask(caller_id=caller_id) for caller_id in ("second", "first", "second")]

        given: list[int] = []
        turn = running
        for _ in waiting:
            turns.end(turn=turn)
            given_index = next(index for index, asked in enumerate(waiting) if asked.is_given and index not in given)
            given.append(given_index)
            turn = waiting[given_index]

        assert given == [0, 1, 2]

    def test_a_turn_states_the_fetches_its_caller_has(self) -> None:
        turns = FetchTurns(max_running=1)
        first = turns.ask(caller_id="caller")
        turns.ask(caller_id="other")
        second = turns.ask(caller_id="caller")
        turns.end(turn=first)

        assert (first.caller_fetch_count, second.caller_fetch_count) == (1, 2)
        assert turns.ask(caller_id="caller").caller_fetch_count == 2

    def test_a_turn_given_up_while_waiting_is_never_given(self) -> None:
        turns = FetchTurns(max_running=1)
        running = turns.ask(caller_id="caller")
        given_up = turns.ask(caller_id="caller")
        assert not given_up.wait(timeout_seconds=0.01)
        turns.end(turn=given_up)
        next_turn = turns.ask(caller_id="caller")

        turns.end(turn=running)

        assert not given_up.is_given
        assert next_turn.is_given

    @pytest.mark.asyncio
    async def test_a_coroutine_waits_for_its_turn_off_the_event_loop(self) -> None:
        turns = FetchTurns(max_running=1)
        running = turns.ask(caller_id=None)
        waiting = turns.ask(caller_id=None)
        assert not await waiting.wait_async(timeout_seconds=0.01)

        waiter = asyncio.create_task(waiting.wait_async(timeout_seconds=30))
        await asyncio.sleep(0)
        await asyncio.to_thread(turns.end, turn=running)

        assert await waiter
