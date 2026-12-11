from pathlib import Path
from typing import Callable

import pytest

from pipelex import pretty_print
from pipelex.core.concepts.concept_blueprint import ConceptBlueprint
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.core.stuffs.text_content import TextContent
from pipelex.interpreter_hub import get_concept_library, get_native_concept
from pipelex.pipe_controllers.sequence.pipe_sequence import PipeSequence
from pipelex.pipe_controllers.sequence.pipe_sequence_blueprint import PipeSequenceBlueprint
from pipelex.pipe_controllers.sub_pipe_blueprint import SubPipeBlueprint
from pipelex.pipe_machinery.pipe_factory import PipeFactory
from pipelex.pipe_run.pipe_run_params_factory import PipeRunParamsFactory
from pipelex.system.job_metadata import JobMetadata
from pipelex.system.pipe_run_mode import PipeRunMode


@pytest.mark.dry_runnable
@pytest.mark.inference
@pytest.mark.asyncio(loop_scope="class")
class TestPipeSequenceSimple:
    """Simple integration test for PipeSequence controller."""

    async def test_simple_sequence_processing(
        self, job_metadata: JobMetadata, pipe_run_mode: PipeRunMode, load_test_library: Callable[[list[Path]], None]
    ):
        """Test PipeSequence with a simple 2-step text transformation scenario."""
        load_test_library([Path("tests/integration/pipelex/pipes/controller/pipe_sequence")])
        domain_code = "test_integration"
        concept_1 = ConceptFactory.make_from_blueprint(
            concept_code="TestConcept1",
            domain_code=domain_code,
            blueprint_or_string_description=ConceptBlueprint(description="Lorem Ipsum"),
        )
        concept_library = get_concept_library()
        concept_library.add_concepts([concept_1])
        concept_2 = get_native_concept(native_concept=NativeConceptCode.TEXT)

        # Create PipeSequence instance - pipes are loaded from MTHDS files
        pipe_sequence_blueprint = PipeSequenceBlueprint(
            description="Simple sequence for text processing",
            inputs={"input_text": concept_1.concept_ref},
            output=concept_2.concept_ref,
            steps=[
                SubPipeBlueprint(pipe="test_integration4.capitalize_text", result="capitalized_text"),
                SubPipeBlueprint(pipe="test_integration4.add_prefix", result="final_text"),
            ],
        )

        pipe_sequence = PipeFactory[PipeSequence].make_from_blueprint(
            domain_code=domain_code,
            pipe_code="simple_sequence",
            blueprint=pipe_sequence_blueprint,
        )

        # Create test data - single text input
        input_text_stuff = StuffFactory.make_stuff(
            concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.TEXT),
            content=TextContent(text="hello world"),
            name="input_text",
        )

        working_memory = WorkingMemoryFactory.make_from_single_stuff(input_text_stuff)

        # Verify the PipeSequence instance was created correctly
        assert pipe_sequence is not None
        assert pipe_sequence.domain_code == "test_integration"
        assert pipe_sequence.code == "simple_sequence"
        assert len(pipe_sequence.sequential_sub_pipes) == 2
        assert pipe_sequence.pipe_steps[0].pipe_code == "test_integration4.capitalize_text"
        assert pipe_sequence.sequential_sub_pipes[0].output_name == "capitalized_text"
        assert pipe_sequence.pipe_steps[1].pipe_code == "test_integration4.add_prefix"
        assert pipe_sequence.sequential_sub_pipes[1].output_name == "final_text"

        # Verify the working memory has the correct structure
        assert working_memory is not None
        input_text = working_memory.get_stuff("input_text")
        assert input_text is not None
        assert isinstance(input_text.content, TextContent)
        assert input_text.content.require_text() == "hello world"

        # Log the initial setup for debugging
        pretty_print(pipe_sequence, title="PipeSequence instance")
        pretty_print(working_memory, title="Initial working memory with input text")

        # Actually run the PipeSequence pipe
        pipe_output = await pipe_sequence.run_pipe(
            job_metadata=job_metadata,
            working_memory=working_memory,
            output_name="sequence_result",
            pipe_run_params=PipeRunParamsFactory.make_run_params(pipe_run_mode=pipe_run_mode),
        )

        # Log the output for debugging
        pretty_print(pipe_output, title="PipeSequence output")

        # Verify the pipe executed successfully
        assert pipe_output is not None
        assert pipe_output.working_memory is not None
        assert pipe_output.main_stuff is not None

        # Verify the final output
        final_result = pipe_output.main_stuff
        assert isinstance(final_result.content, TextContent)
        # Should be: "hello world" -> "HELLO WORLD" -> "PROCESSED: HELLO WORLD"
        if pipe_run_mode.is_live:
            assert final_result.content.require_text() in {"PROCESSED: HELLO WORLD", "PROCESSED: hello world"}

        # Verify working memory contains all intermediate results
        final_working_memory = pipe_output.working_memory

        # Original input should still be there
        original_input = final_working_memory.get_stuff("input_text")
        assert original_input is not None
        assert isinstance(original_input.content, TextContent)
        assert original_input.content.require_text() == "hello world"

        # Intermediate result (capitalized_text) should be there
        capitalized_result = final_working_memory.get_stuff("capitalized_text")
        assert capitalized_result is not None
        assert isinstance(capitalized_result.content, TextContent)
        if pipe_run_mode.is_live:
            assert capitalized_result.content.require_text() == "HELLO WORLD"

        # Final result should be there (stored as final_text, which is the last SubPipe's output_name)
        final_result_in_memory = final_working_memory.get_stuff("final_text")
        assert final_result_in_memory is not None
        assert isinstance(final_result_in_memory.content, TextContent)
        if pipe_run_mode.is_live:
            assert final_result_in_memory.content.require_text() == "PROCESSED: HELLO WORLD"

        # The sequence's output is also stored under the result its caller asked for, the same stuff as the last step's
        sequence_result = final_working_memory.get_stuff("sequence_result")
        assert sequence_result.stuff_code == final_result_in_memory.stuff_code
        assert sequence_result.content == final_result_in_memory.content

        # Verify working memory structure
        assert set(final_working_memory.root) == {"input_text", "capitalized_text", "final_text", "sequence_result"}
        assert final_working_memory.aliases["main_stuff"] == "sequence_result"
