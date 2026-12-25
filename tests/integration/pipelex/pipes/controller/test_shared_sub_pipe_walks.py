from collections.abc import Callable

import pytest
from pytest_mock import MockerFixture

from pipelex.interpreter_hub import get_library_manager
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.pipe_operators.compose.pipe_compose import PipeCompose
from tests.integration.pipelex.pipes.controller.outline_methods import (
    MakeOutline,
    condition_outline,
    parallel_outline,
    sequence_outline,
    single_sequence_outline,
)

# Every level of the outlines reaches the level under it twice, so a pipe at the bottom is reached by 2^depth paths.
_DEPTH = 12


class TestSharedSubPipeWalks:
    @pytest.mark.parametrize(
        ("make_outline", "has_loop"),
        [
            pytest.param(sequence_outline, False, id="sequences"),
            pytest.param(sequence_outline, True, id="sequences_in_a_loop"),
            pytest.param(single_sequence_outline, True, id="single_sequences_in_a_loop"),
            pytest.param(parallel_outline, False, id="parallels"),
            pytest.param(parallel_outline, True, id="parallels_in_a_loop"),
            pytest.param(condition_outline, False, id="conditions"),
        ],
    )
    def test_a_pipe_reached_by_many_paths_is_walked_a_few_times_per_load(
        self,
        load_empty_library: Callable[[], str],
        mocker: MockerFixture,
        make_outline: MakeOutline,
        has_loop: bool,
    ) -> None:
        """Validating a method whose levels each reach the level below twice asks each pipe for its inputs a few times, not once per path."""
        leaf_needs_spy = mocker.spy(PipeCompose, "needed_inputs")
        blueprint = MthdsParser.make_pipelex_bundle_blueprint(
            mthds_content=make_outline(depth=_DEPTH, has_loop=has_loop), mthds_source="outline.mthds"
        )

        pipes = get_library_manager().load_from_blueprints(library_id=load_empty_library(), blueprints=[blueprint])

        assert len(pipes) > _DEPTH
        assert leaf_needs_spy.call_count < 3 * _DEPTH
