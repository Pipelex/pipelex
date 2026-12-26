from typing import TYPE_CHECKING, cast

import pytest
from mthds.protocol.problem.registry import CoreCode, MethodCycleKind

from pipelex.libraries.exceptions import LibraryLoadingError
from pipelex.libraries.pipe_loops import PipeLoop, check_pipe_loops_have_exits, find_loop_of_each_pipe, find_loop_without_exit

if TYPE_CHECKING:
    from pipelex.pipe_machinery.pipe_abstract import PipeAbstract


class _CallingPipe:
    """A pipe as the loop check reads it: its references, and the outcomes it chooses among when it is a condition."""

    def __init__(self, code: str, *, calls: list[str] | None = None, outcomes: list[str] | None = None):
        self.code = code
        self.pipe_ref = f"loops.{code}"
        self.visit_key = self.pipe_ref
        self._calls = set(calls or [])
        self._outcomes = None if outcomes is None else set(outcomes)

    def pipe_dependencies(self) -> set[str]:
        if self._outcomes is not None:
            return {outcome for outcome in self._outcomes if outcome not in {"continue", "fail"}}
        return set(self._calls)

    def chosen_outcomes(self) -> set[str] | None:
        return self._outcomes


def _loop_codes(*pipes: _CallingPipe) -> list[str] | None:
    pipes_by_code = {pipe.code: pipe for pipe in pipes}
    loop = find_loop_without_exit(
        pipes=cast("list[PipeAbstract]", list(pipes)),
        resolve_pipe=lambda ref: cast("PipeAbstract | None", pipes_by_code.get(ref)),
    )
    return None if loop is None else [pipe.code for pipe in loop]


def _loop_of_each(*pipes: _CallingPipe) -> dict[str, PipeLoop | None]:
    """The loop of each pipe reached from the first one, by code."""
    pipes_by_code = {pipe.code: pipe for pipe in pipes}
    loops_by_key = find_loop_of_each_pipe(
        pipe=cast("PipeAbstract", pipes[0]),
        resolve_pipe=lambda ref: cast("PipeAbstract | None", pipes_by_code.get(ref)),
    )
    return {key.removeprefix("loops."): loop for key, loop in loops_by_key.items()}


class TestPipeLoops:
    def test_pipes_calling_each_other_without_a_loop_pass(self) -> None:
        assert _loop_codes(_CallingPipe("main", calls=["step"]), _CallingPipe("step")) is None

    def test_a_sequence_calling_itself_has_no_way_out(self) -> None:
        assert _loop_codes(_CallingPipe("main", calls=["step", "main"]), _CallingPipe("step")) == ["main", "main"]

    def test_a_loop_through_a_condition_leaving_to_another_pipe_passes(self) -> None:
        assert (
            _loop_codes(
                _CallingPipe("main", calls=["write", "choose"]),
                _CallingPipe("write"),
                _CallingPipe("choose", outcomes=["main", "publish"]),
                _CallingPipe("publish"),
            )
            is None
        )

    def test_a_loop_through_a_condition_that_can_continue_passes(self) -> None:
        assert _loop_codes(_CallingPipe("main", calls=["choose"]), _CallingPipe("choose", outcomes=["main", "continue"])) is None

    def test_a_condition_whose_only_other_outcome_is_fail_is_no_way_out(self) -> None:
        assert _loop_codes(_CallingPipe("main", calls=["choose"]), _CallingPipe("choose", outcomes=["main", "fail"])) == ["choose", "main", "choose"]

    def test_a_condition_whose_every_outcome_leads_back_into_the_loop_is_no_way_out(self) -> None:
        """The condition's other outcome is outside the loop it closes, but leads back into it: nothing leaves."""
        loop = _loop_codes(
            _CallingPipe("main", calls=["choose"]),
            _CallingPipe("choose", outcomes=["main", "detour"]),
            _CallingPipe("detour", calls=["main"]),
        )
        assert loop is not None
        assert loop[0] == loop[-1]
        assert set(loop) == {"main", "choose"} or set(loop) == {"main", "choose", "detour"}

    def test_a_second_loop_bypassing_the_condition_is_reported(self) -> None:
        """One loop of the component goes through the way out, the other does not: the other is refused, in order."""
        loop = _loop_codes(
            _CallingPipe("main", calls=["choose", "helper"]),
            _CallingPipe("choose", outcomes=["main", "publish"]),
            _CallingPipe("publish"),
            _CallingPipe("helper", calls=["main"]),
        )
        assert loop == ["helper", "main", "helper"]

    def test_a_way_out_through_a_nested_loop_that_has_its_own_way_out_passes(self) -> None:
        """`choose` leaves to `tail`, which can loop back to `main` but can also continue: the run can end, so the method loads."""
        assert (
            _loop_codes(
                _CallingPipe("main", calls=["write", "choose"]),
                _CallingPipe("write"),
                _CallingPipe("choose", outcomes=["main", "tail"]),
                _CallingPipe("tail", calls=["polish", "decide"]),
                _CallingPipe("polish"),
                _CallingPipe("decide", outcomes=["main", "continue"]),
            )
            is None
        )

    def test_a_way_out_through_a_nested_loop_with_no_way_out_is_refused(self) -> None:
        """`choose` leaves to `tail`, whose own condition can only go back to `main` or fail: nothing ends."""
        loop = _loop_codes(
            _CallingPipe("main", calls=["choose"]),
            _CallingPipe("choose", outcomes=["main", "tail"]),
            _CallingPipe("tail", calls=["decide"]),
            _CallingPipe("decide", outcomes=["main", "fail"]),
        )
        assert loop is not None
        assert loop[0] == loop[-1]

    def test_a_way_out_to_a_condition_off_the_loop_that_only_fails_passes(self) -> None:
        """A `fail` off every loop ends the run, as any pipe outside the loop may."""
        assert (
            _loop_codes(
                _CallingPipe("main", calls=["choose"]),
                _CallingPipe("choose", outcomes=["main", "refuse"]),
                _CallingPipe("refuse", outcomes=["fail"]),
            )
            is None
        )

    def test_a_sequence_stuck_only_by_a_loop_below_it_reports_that_loop(self) -> None:
        """`main` has a way out of its own loop but runs `inner`, a loop with none: the loop reported is `inner`'s."""
        assert _loop_codes(
            _CallingPipe("main", calls=["choose", "inner"]),
            _CallingPipe("choose", outcomes=["main", "continue"]),
            _CallingPipe("inner", calls=["inner"]),
        ) == ["inner", "inner"]

    def test_a_refused_loop_is_a_method_cycle_naming_it(self) -> None:
        pipes = [_CallingPipe("a", calls=["b"]), _CallingPipe("b", calls=["c"]), _CallingPipe("c", calls=["a"])]
        pipes_by_code = {pipe.code: pipe for pipe in pipes}
        with pytest.raises(LibraryLoadingError) as exc_info:
            check_pipe_loops_have_exits(
                pipes=cast("list[PipeAbstract]", pipes),
                resolve_pipe=lambda ref: cast("PipeAbstract | None", pipes_by_code.get(ref)),
            )
        assert exc_info.value.own_error_code == CoreCode.METHOD_CYCLE
        assert "a -> b -> c -> a" in str(exc_info.value)
        assert exc_info.value.given_params == {"kind": MethodCycleKind.PIPE, "cycle": ["a", "b", "c", "a"]}

    def test_a_pipe_reached_without_a_loop_is_on_none(self) -> None:
        assert _loop_of_each(_CallingPipe("main", calls=["step", "missing"]), _CallingPipe("step"), _CallingPipe("unreached")) == {
            "main": None,
            "step": None,
        }

    def test_loops_sharing_a_pipe_are_one(self) -> None:
        """`first` and `second` each loop through `main`, so either reaches the other; `step` is called from the loop but never calls back."""
        loops = _loop_of_each(
            _CallingPipe("main", calls=["first", "second", "step"]),
            _CallingPipe("first", outcomes=["main", "step"]),
            _CallingPipe("second", outcomes=["main", "continue"]),
            _CallingPipe("step"),
        )
        assert loops["step"] is None
        assert loops["main"] == {"loops.main": ("loops.first", "loops.second"), "loops.first": ("loops.main",), "loops.second": ("loops.main",)}
        assert loops["first"] is loops["main"]
        assert loops["second"] is loops["main"]

    def test_a_pipe_calling_itself_is_a_loop_of_its_own(self) -> None:
        """`outer` and `inner` are on two loops: the outer one calls the inner one, which never calls back."""
        loops = _loop_of_each(
            _CallingPipe("outer", outcomes=["outer", "inner"]),
            _CallingPipe("inner", outcomes=["inner", "continue"]),
        )
        assert loops == {"outer": {"loops.outer": ("loops.outer",)}, "inner": {"loops.inner": ("loops.inner",)}}
