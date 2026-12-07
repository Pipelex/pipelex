from collections.abc import Callable

import pytest
from pytest_mock import MockerFixture

from pipelex.interpreter_hub import get_library_manager
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.pipe_controllers import controller_walk_memo
from pipelex.pipe_controllers.condition.pipe_condition import PipeCondition
from pipelex.pipe_controllers.controller_walk_memo import ControllerWalkMemo, WalkQuantity
from pipelex.pipe_controllers.parallel.pipe_parallel import PipeParallel
from pipelex.pipe_controllers.sequence.pipe_sequence import PipeSequence
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
from pipelex.pipe_operators.compose.pipe_compose import PipeCompose

# Every level of the methods below reaches the level under it twice, so a pipe at the bottom is reached by 2^depth paths.
_DEPTH = 12
# Twice as deep: walks that derive each pipe once grow with the pipes they reach, not with the paths reaching them.
_DOUBLE_DEPTH = 2 * _DEPTH
# A walk keeping nothing visits every path, so the methods it is compared with stay shallow.
_SHALLOW_DEPTH = 4

_HEADER = 'domain = "invented_outline"\ndescription = "An invented outline whose every level reaches the level below twice"\n'

_LEAF = """
[pipe.level_{depth}]
type = "PipeCompose"
description = "Writes out the note"
inputs = {{ note = "Text" }}
output = "Text"
template = "$note"
"""


def _sequence_levels(*, depth: int, is_looping: bool = False) -> str:
    """A looping method's last level also runs the top level again."""
    levels: list[str] = []
    for index_level in range(depth):
        again = '  { pipe = "level_0", result = "again" },\n' if is_looping and index_level == depth - 1 else ""
        levels.append(
            f"""
[pipe.level_{index_level}]
type = "PipeSequence"
description = "Runs the level below twice"
inputs = {{ note = "Text" }}
output = "Text"
steps = [
  {{ pipe = "level_{index_level + 1}", result = "first" }},
  {{ pipe = "level_{index_level + 1}", result = "second" }},
{again}]
"""
        )
    return "".join(levels) + _LEAF.format(depth=depth)


def _parallel_levels(*, depth: int, is_looping: bool = False) -> str:
    """A looping method's last level also runs the top level again."""
    levels: list[str] = []
    for index_level in range(depth):
        again = '  { pipe = "level_0", result = "again" },\n' if is_looping and index_level == depth - 1 else ""
        levels.append(
            f"""
[pipe.level_{index_level}]
type = "PipeParallel"
description = "Runs the level below twice at once"
inputs = {{ note = "Text" }}
output = "Composite"
add_each_output = true
branches = [
  {{ pipe = "level_{index_level + 1}", result = "first" }},
  {{ pipe = "level_{index_level + 1}", result = "second" }},
{again}]
"""
        )
    return "".join(levels) + _LEAF.format(depth=depth)


def _condition_levels(*, depth: int, is_looping: bool = False) -> str:
    """Two conditions per level, each choosing between the two conditions of the level below.

    A looping method's last conditions may also start over, through a sequence running the top left condition again.
    """
    levels: list[str] = []
    if is_looping:
        levels.append(
            """
[pipe.start_over]
type = "PipeSequence"
description = "Starts the outline over"
inputs = { note = "Text" }
output = "Text"
steps = [{ pipe = "left_0", result = "again" }]
"""
        )
    for index_level in range(depth):
        again = ', again = "start_over"' if is_looping and index_level == depth - 1 else ""
        for side in ("left", "right"):
            levels.append(
                f"""
[pipe.{side}_{index_level}]
type = "PipeCondition"
description = "Chooses a side of the level below"
inputs = {{ note = "Text" }}
output = "Text"
expression = "note.text"
outcomes = {{ left = "left_{index_level + 1}", right = "right_{index_level + 1}"{again} }}
default_outcome = "fail"
"""
            )
    for side in ("left", "right"):
        levels.append(_LEAF.format(depth=depth).replace(f"level_{depth}", f"{side}_{depth}"))
    return "".join(levels)


_TWO_SEQUENCES_CALLING_EACH_OTHER = {
    "first": """
[pipe.first]
type = "PipeSequence"
description = "Runs the second sequence, then writes out its note"
inputs = {}
output = "Text"
steps = [{ pipe = "second", result = "summary" }, { pipe = "write_note", result = "outline" }]
""",
    "second": """
[pipe.second]
type = "PipeSequence"
description = "Runs the first sequence twice"
inputs = { note = "Text" }
output = "Text"
steps = [{ pipe = "first", result = "note" }, { pipe = "first", result = "note" }]
""",
}

_NOTE_WRITER = """
[pipe.write_note]
type = "PipeCompose"
description = "Writes out the note"
inputs = { note = "Text" }
output = "Text"
template = "$note"
"""


class TestSharedSubPipeWalks:
    @pytest.mark.parametrize(
        "make_levels",
        [
            pytest.param(_sequence_levels, id="sequences"),
            pytest.param(_parallel_levels, id="parallels"),
            pytest.param(_condition_levels, id="conditions"),
        ],
    )
    def test_a_pipe_reached_by_many_paths_is_walked_once_per_load(
        self,
        load_empty_library: Callable[[], str],
        mocker: MockerFixture,
        make_levels: Callable[..., str],
    ) -> None:
        """Validating a method whose levels each reach the level below twice asks each pipe for its inputs a few times, not once per path."""
        leaf_needs_spy = mocker.spy(PipeCompose, "needed_inputs")
        blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=_HEADER + make_levels(depth=_DEPTH), mthds_source="outline.mthds")

        pipes = get_library_manager().load_from_blueprints(library_id=load_empty_library(), blueprints=[blueprint])

        assert len(pipes) > _DEPTH
        assert leaf_needs_spy.call_count < 10 * _DEPTH

    @pytest.mark.parametrize(
        "make_levels",
        [
            pytest.param(_sequence_levels, id="sequences"),
            pytest.param(_parallel_levels, id="parallels"),
            pytest.param(_condition_levels, id="conditions"),
        ],
    )
    @pytest.mark.parametrize("depth", [_DEPTH, _DOUBLE_DEPTH])
    def test_a_method_whose_bottom_runs_its_top_again_derives_each_pipe_once_per_walk(
        self,
        load_empty_library: Callable[[], str],
        mocker: MockerFixture,
        make_levels: Callable[..., str],
        depth: int,
    ) -> None:
        """When the bottom level also runs the top one, each pipe's own walk derives every pipe it reaches once, not once per path."""
        derivation_spies = [
            mocker.spy(controller_class, derivation_name)
            for controller_class in (PipeSequence, PipeCondition, PipeParallel)
            for derivation_name in ("_derive_needed_inputs", "_derive_memory_writes")
        ]
        blueprint = MthdsParser.make_pipelex_bundle_blueprint(
            mthds_content=_HEADER + make_levels(depth=depth, is_looping=True), mthds_source="outline.mthds"
        )

        pipes = get_library_manager().load_from_blueprints(library_id=load_empty_library(), blueprints=[blueprint])

        assert len(pipes) > depth
        assert sum(spy.call_count for spy in derivation_spies) < 6 * len(pipes) ** 2

    @pytest.mark.parametrize(
        "make_levels",
        [
            pytest.param(_sequence_levels, id="sequences"),
            pytest.param(_parallel_levels, id="parallels"),
            pytest.param(_condition_levels, id="conditions"),
        ],
    )
    @pytest.mark.parametrize("is_looping", [pytest.param(False, id="in-order"), pytest.param(True, id="looping")])
    def test_every_pipe_needs_what_a_walk_keeping_nothing_finds(
        self,
        load_empty_library: Callable[[], str],
        mocker: MockerFixture,
        make_levels: Callable[..., str],
        is_looping: bool,
    ) -> None:
        """Every pipe needs and stores what a walk deriving everything again, and stopping at a pipe it is inside of, finds."""
        blueprint = MthdsParser.make_pipelex_bundle_blueprint(
            mthds_content=_HEADER + make_levels(depth=_SHALLOW_DEPTH, is_looping=is_looping), mthds_source="outline.mthds"
        )
        pipes = get_library_manager().load_from_blueprints(library_id=load_empty_library(), blueprints=[blueprint])
        kept = {pipe.code: (pipe.needed_inputs(), pipe.memory_writes()) for pipe in pipes}

        def _walk_keeping_nothing(
            *,
            pipe: PipeAbstract,
            memo: ControllerWalkMemo,
            quantity: WalkQuantity,
            visited_pipes: set[str],
            derive: Callable[[], object],
            cut_value: Callable[[], object] | None,
            copy: Callable[[object], object] | None = None,
        ) -> object:
            del memo, quantity, copy
            if cut_value is not None and pipe.visit_key in visited_pipes:
                return cut_value()
            return derive()

        for module_path in (
            "pipelex.pipe_controllers.sequence.pipe_sequence",
            "pipelex.pipe_controllers.condition.pipe_condition",
            "pipelex.pipe_controllers.parallel.pipe_parallel",
        ):
            mocker.patch(f"{module_path}.{controller_walk_memo.derive_in_walk.__name__}", side_effect=_walk_keeping_nothing)
        walked = {pipe.code: (pipe.needed_inputs(), pipe.memory_writes()) for pipe in pipes}

        assert kept == walked

    @pytest.mark.parametrize("first_declared", ["first", "second"])
    def test_a_cycle_needs_the_same_whichever_of_its_pipes_is_declared_first(
        self,
        load_empty_library: Callable[[], str],
        first_declared: str,
    ) -> None:
        """Two sequences running each other load with the same needs in either order: the first stores the note, the second does not."""
        declarations = [_TWO_SEQUENCES_CALLING_EACH_OTHER[first_declared]] + [
            declaration for code, declaration in _TWO_SEQUENCES_CALLING_EACH_OTHER.items() if code != first_declared
        ]
        blueprint = MthdsParser.make_pipelex_bundle_blueprint(
            mthds_content=_HEADER + "".join(declarations) + _NOTE_WRITER, mthds_source="outline.mthds"
        )

        pipes = get_library_manager().load_from_blueprints(library_id=load_empty_library(), blueprints=[blueprint])

        needs = {pipe.code: sorted(pipe.needed_inputs().root) for pipe in pipes}
        assert needs == {"first": [], "second": ["note"], "write_note": ["note"]}
