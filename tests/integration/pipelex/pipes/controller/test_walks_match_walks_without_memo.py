import random
from collections.abc import Callable
from typing import Any, cast

import pytest
from pytest_mock import MockerFixture

from pipelex.interpreter_hub import get_library_manager, get_optional_pipe
from pipelex.libraries.library_crate_factory import LibraryCrateFactory
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.pipe_controllers import controller_walk_memo
from pipelex.pipe_controllers.controller_walk_memo import ControllerWalkMemo
from pipelex.pipe_controllers.sequence.pipe_sequence import PipeSequence
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
from tests.integration.pipelex.pipes.controller.drawn_methods import draw_method
from tests.integration.pipelex.pipes.controller.outline_methods import (
    MakeOutline,
    condition_outline,
    conditions_only_outline,
    parallel_outline,
    sequence_outline,
    single_sequence_outline,
)

_NB_METHODS_PER_SEED = 40
_CONTROLLER_MODULES = (
    "pipelex.pipe_controllers.sequence.pipe_sequence",
    "pipelex.pipe_controllers.condition.pipe_condition",
    "pipelex.pipe_controllers.parallel.pipe_parallel",
)


def _memo_keeping_nothing(*, pipe: PipeAbstract, memo: ControllerWalkMemo, visited_pipes: set[str]) -> ControllerWalkMemo:
    """A fresh memo each time it is asked for, so every walk derives everything again, and stops at every pipe it is inside of."""
    return memo.__class__(owner=pipe, library_state=memo.library_state, held_walks=memo.held_walks, stopping_keys=frozenset(visited_pipes))


def _answer(ask: Callable[[], Any]) -> Any:
    """What a walk answers, in the order it gives it, or how it refuses."""
    try:
        answered = ask()
    except Exception as exc:
        return (type(exc).__name__, str(exc))
    return list(cast("dict[str, Any]", answered).items()) if isinstance(answered, dict) else answered


def _answers_inside(*, pipe: PipeAbstract, visited_pipes: set[str]) -> dict[str, Any]:
    """Everything the walks derive for `pipe`, asked from inside a walk that visited `visited_pipes`."""
    return {
        "needed_inputs": _answer(lambda: list(pipe.needed_inputs(visited_pipes=set(visited_pipes)).root.items())),
        "memory_writes": _answer(lambda: pipe.memory_writes(visited_pipes=set(visited_pipes))),
        "single_output_absence": _answer(lambda: pipe.single_output_absence(absent_input_name=None, visited_pipes=set(visited_pipes))),
        "single_output_absence_of_beta": _answer(lambda: pipe.single_output_absence(absent_input_name="beta", visited_pipes=set(visited_pipes))),
    }


def _answers_from(*, pipe: PipeAbstract) -> dict[str, Any]:
    answers = _answers_inside(pipe=pipe, visited_pipes=set())
    answers["required_variables"] = _answer(pipe.required_variables)
    if isinstance(pipe, PipeSequence):
        answers["typed_flow"] = _answer(pipe.build_typed_flow)
        answers["taint"] = _answer(pipe.analyze_taint)
    return answers


def _draw_path(*, rng: random.Random, pipe: PipeAbstract) -> list[PipeAbstract]:
    """A path of calls from `pipe`, entering no pipe twice."""
    path = [pipe]
    for _ in range(rng.randint(1, 5)):
        caller = path[-1]
        called_pipes = [get_optional_pipe(pipe_code=ref) for ref in sorted(caller.pipe_dependencies())] if caller.is_controller else []
        callees = [called_pipe for called_pipe in called_pipes if called_pipe is not None and called_pipe not in path]
        if not callees:
            break
        path.append(rng.choice(callees))
    return path


def _ask_all(*, paths: list[list[PipeAbstract]]) -> list[dict[str, Any]]:
    """What the last pipe of each path answers inside the walk of the pipes before it, or from outside for a path of one pipe."""
    return [
        _answers_inside(pipe=path[-1], visited_pipes={pipe.visit_key for pipe in path[:-1]}) if len(path) > 1 else _answers_from(pipe=path[0])
        for path in paths
    ]


def _ask_all_keeping_nothing(*, mocker: MockerFixture, paths: list[list[PipeAbstract]]) -> list[dict[str, Any]]:
    patches = [
        mocker.patch(f"{module}.{controller_walk_memo.memo_for_walk.__name__}", side_effect=_memo_keeping_nothing) for module in _CONTROLLER_MODULES
    ]
    answers = _ask_all(paths=paths)
    for patch in patches:
        mocker.stop(patch)
    return answers


def _load_unvalidated(*, library_id: str, mthds_content: str) -> list[PipeAbstract]:
    """The pipes of a method loaded without its validation, which would refuse most drawn methods before their walks are compared."""
    blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=mthds_content, mthds_source="method.mthds")
    crate = LibraryCrateFactory.make_from_blueprints(blueprints=[blueprint])
    return get_library_manager().load_from_crate(library_id=library_id, crate=crate, is_crate_prevalidated=True)


class TestWalksMatchWalksWithoutMemo:
    @pytest.mark.parametrize("seed", range(5))
    def test_the_walks_of_drawn_methods_answer_as_walks_that_keep_nothing(
        self,
        load_empty_library: Callable[[], str],
        mocker: MockerFixture,
        seed: int,
    ) -> None:
        """Whatever the method, its loops and the order its pipes are asked in, a walk answers what one that keeps nothing answers."""
        rng = random.Random(seed)
        nb_refusals = 0
        nb_cut_answers = 0
        for _ in range(_NB_METHODS_PER_SEED):
            method = draw_method(rng=rng, nb_controllers=rng.randint(2, 6))
            pipes = _load_unvalidated(library_id=load_empty_library(), mthds_content=method.mthds_content)
            assert len(pipes) == len(method.pipe_codes)
            # The pipes are asked in a drawn order, from the outside and from inside drawn paths, so what a walk kept first
            # differs from one method to the next.
            paths = [[pipe] for pipe in pipes] + [_draw_path(rng=rng, pipe=rng.choice(pipes)) for _ in range(12)]
            rng.shuffle(paths)

            kept_answers = _ask_all(paths=paths)
            asked_again = _ask_all(paths=paths)
            walked_answers = _ask_all_keeping_nothing(mocker=mocker, paths=paths)

            assert kept_answers == walked_answers, method.mthds_content
            assert asked_again == walked_answers, method.mthds_content
            nb_refusals += sum(isinstance(answer, tuple) for answers in walked_answers for answer in answers.values())
            nb_cut_answers += sum(len(path) > 1 for path in paths)
        # The drawn methods reach refusals and walks inside other pipes too.
        assert nb_refusals > 0
        assert nb_cut_answers > 0

    @pytest.mark.parametrize(
        "make_outline", [sequence_outline, single_sequence_outline, parallel_outline, condition_outline, conditions_only_outline]
    )
    def test_the_walks_of_a_looping_outline_answer_as_walks_that_keep_nothing(
        self,
        load_empty_library: Callable[[], str],
        mocker: MockerFixture,
        make_outline: MakeOutline,
    ) -> None:
        """Walked from any of its pipes, those in the middle of the loop included, an outline that may start over answers the same."""
        pipes = _load_unvalidated(library_id=load_empty_library(), mthds_content=make_outline(depth=4, has_loop=True))
        for ordered_pipes in (pipes, pipes[::-1]):
            paths = [[pipe] for pipe in ordered_pipes]
            assert _ask_all(paths=paths) == _ask_all_keeping_nothing(mocker=mocker, paths=paths)
