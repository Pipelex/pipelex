from collections.abc import Callable

import pytest
from pytest_mock import MockerFixture

from pipelex.interpreter_hub import get_library_manager
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.pipe_operators.compose.pipe_compose import PipeCompose

# Every level of the methods below reaches the level under it twice, so a pipe at the bottom is reached by 2^depth paths.
_DEPTH = 12

_HEADER = 'domain = "invented_outline"\ndescription = "An invented outline whose every level reaches the level below twice"\n'

_LEAF = """
[pipe.level_{depth}]
type = "PipeCompose"
description = "Writes out the note"
inputs = {{ note = "Text" }}
output = "Text"
template = "$note"
"""


def _sequence_levels(*, depth: int) -> str:
    levels: list[str] = []
    for index_level in range(depth):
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
]
"""
        )
    return "".join(levels) + _LEAF.format(depth=depth)


def _parallel_levels(*, depth: int) -> str:
    levels: list[str] = []
    for index_level in range(depth):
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
]
"""
        )
    return "".join(levels) + _LEAF.format(depth=depth)


def _condition_levels(*, depth: int) -> str:
    """Two conditions per level, each choosing between the two conditions of the level below."""
    levels: list[str] = []
    for index_level in range(depth):
        for side in ("left", "right"):
            levels.append(
                f"""
[pipe.{side}_{index_level}]
type = "PipeCondition"
description = "Chooses a side of the level below"
inputs = {{ note = "Text" }}
output = "Text"
expression = "note.text"
outcomes = {{ left = "left_{index_level + 1}", right = "right_{index_level + 1}" }}
default_outcome = "fail"
"""
            )
    for side in ("left", "right"):
        levels.append(_LEAF.format(depth=depth).replace(f"level_{depth}", f"{side}_{depth}"))
    return "".join(levels)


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
