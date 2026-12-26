from typing import Callable

import pytest

from pipelex.pipe_controllers.sequence.pipe_sequence import PipeSequence
from pipelex.pipe_controllers.sequence.pipe_sequence_blueprint import PipeSequenceBlueprint
from pipelex.pipe_controllers.sub_pipe import SubPipe
from pipelex.pipe_controllers.sub_pipe_blueprint import SubPipeBlueprint
from pipelex.pipe_machinery.pipe_factory import PipeFactory
from pipelex.pipe_run.pipe_run_params import BatchParams


class TestPipeSequenceFactory:
    @pytest.mark.parametrize(
        ("inputs", "steps"),
        [
            pytest.param({"text": "Text"}, [SubPipeBlueprint(pipe="only_step", result="only_result")], id="a_lone_step"),
            pytest.param(
                {"text_input": "native.Text", "image_input": "native.Image"},
                [SubPipeBlueprint(pipe="analyze_text", result="text_analysis"), SubPipeBlueprint(pipe="analyze_image", result="image_analysis")],
                id="a_text_beside_an_image",
            ),
            pytest.param(
                {"items": "native.Text"},
                [
                    SubPipeBlueprint(pipe="process_item", batch_over="items", batch_as="item", result="processed_items"),
                    SubPipeBlueprint(pipe="summarize_results", result="summary"),
                ],
                id="a_batch_over_an_input_declared_single",
            ),
        ],
    )
    def test_a_sequence_keeps_its_steps_as_written(
        self, inputs: dict[str, str], steps: list[SubPipeBlueprint], load_empty_library: Callable[[], None]
    ):
        """A sequence builds before the pipes of its steps are in the library, each step once and under the code it was written with."""
        load_empty_library()
        pipe_sequence = PipeFactory[PipeSequence].make_from_blueprint(
            domain_code="test_domain",
            pipe_code="test_sequence",
            blueprint=PipeSequenceBlueprint(description="Test sequence", inputs=inputs, output="native.Text", steps=list(steps)),
        )

        assert pipe_sequence.pipe_ref == "test_domain.test_sequence"
        assert pipe_sequence.pipe_steps == [
            SubPipe(
                pipe_code=step.pipe,
                output_name=step.result,
                batch_params=BatchParams.make_batch_params(input_list_name=step.batch_over, input_item_name=step.batch_as)
                if step.batch_over and step.batch_as
                else None,
            )
            for step in steps
        ]
