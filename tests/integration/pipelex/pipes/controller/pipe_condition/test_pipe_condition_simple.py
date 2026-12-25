from pathlib import Path
from typing import Callable, Literal

import pytest

from pipelex import pretty_print
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.domains.domain import SpecialDomain
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.pipes.inputs.exceptions import PipeRunInputsError
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.core.stuffs.text_content import TextContent
from pipelex.interpreter_hub import get_pipe_router, get_required_entry_pipe
from pipelex.pipe_controllers.condition.pipe_condition import PipeCondition
from pipelex.pipe_controllers.condition.pipe_condition_blueprint import PipeConditionBlueprint
from pipelex.pipe_controllers.condition.special_outcome import SpecialOutcome
from pipelex.pipe_machinery.pipe_factory import PipeFactory
from pipelex.pipe_run.exceptions import PipeRouterError
from pipelex.pipe_run.pipe_job_factory import PipeJobFactory
from pipelex.pipe_run.pipe_run_params_factory import PipeRunParamsFactory
from pipelex.system.job_metadata import JobMetadata
from pipelex.system.pipe_run_mode import PipeRunMode
from tests.integration.pipelex.pipes.controller.pipe_condition.pipe_condition import CategoryInput


@pytest.mark.dry_runnable
@pytest.mark.inference
@pytest.mark.asyncio(loop_scope="class")
class TestPipeConditionSimple:
    @pytest.mark.parametrize(
        ("text", "expected_live_text"),
        [
            pytest.param("hello world", "LONG: HELLO WORLD", id="long_text_capitalized"),
            pytest.param("hi", "SHORT: hi", id="short_text_prefixed"),
        ],
    )
    async def test_condition_routes_on_text_length(
        self,
        job_metadata: JobMetadata,
        pipe_run_mode: PipeRunMode,
        load_test_library: Callable[[list[Path]], None],
        text: str,
        expected_live_text: str,
    ):
        """A text longer than 5 characters goes to capitalize_long_text, a shorter one to add_prefix_short_text."""
        load_test_library([Path("tests/integration/pipelex/pipes/controller/pipe_condition")])
        pipe_condition_blueprint = PipeConditionBlueprint(
            description="Text length condition for testing",
            inputs={"input_text": f"{SpecialDomain.NATIVE}.{NativeConceptCode.TEXT}"},
            output=f"{SpecialDomain.NATIVE}.{NativeConceptCode.TEXT}?",
            expression_template="{% if input_text.text|length > 5 %}long{% else %}short{% endif %}",
            outcomes={"long": "test_integration2.capitalize_long_text", "short": "test_integration2.add_prefix_short_text"},
            default_outcome=SpecialOutcome.CONTINUE,
        )

        pipe_condition = PipeFactory[PipeCondition].make_from_blueprint(
            domain_code="test_integration",
            pipe_code="text_length_condition",
            blueprint=pipe_condition_blueprint,
        )
        input_text_stuff = StuffFactory.make_stuff(
            concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.TEXT),
            content=TextContent(text=text),
            name="input_text",
        )

        working_memory = WorkingMemoryFactory.make_from_single_stuff(input_text_stuff)

        assert pipe_condition.domain_code == "test_integration"
        assert pipe_condition.code == "text_length_condition"
        assert pipe_condition.outcome_map == {
            "long": "test_integration2.capitalize_long_text",
            "short": "test_integration2.add_prefix_short_text",
        }

        input_text = working_memory.get_stuff("input_text")
        assert input_text is not None
        assert isinstance(input_text.content, TextContent)
        assert input_text.content.require_text() == text

        pipe_output = await pipe_condition.run_pipe(
            job_metadata=job_metadata,
            working_memory=working_memory,
            pipe_run_params=PipeRunParamsFactory.make_run_params(pipe_run_mode=pipe_run_mode),
        )

        # Verify the pipe executed successfully
        assert pipe_output is not None
        assert pipe_output.working_memory is not None
        assert pipe_output.main_stuff is not None

        # Verify the final output, from the pipe the length chose
        final_result = pipe_output.main_stuff
        assert isinstance(final_result.content, TextContent)
        if pipe_run_mode.is_live:
            assert final_result.content.require_text() == expected_live_text

        # Verify working memory structure
        final_working_memory = pipe_output.working_memory
        assert len(final_working_memory.root) == 2  # original input + condition result

        # Original input should still be there
        original_input = final_working_memory.get_stuff("input_text")
        assert original_input is not None
        assert isinstance(original_input.content, TextContent)
        assert original_input.content.require_text() == text

        # Final result should be there with correct name and content
        final_result_in_memory = final_working_memory.get_main_stuff()
        assert final_result_in_memory is not None
        assert isinstance(final_result_in_memory.content, TextContent)
        if pipe_run_mode.is_live:
            assert final_result_in_memory.content.require_text() == expected_live_text
        assert (
            f"{final_result_in_memory.concept.domain_code}.{final_result_in_memory.concept.code}"
            == f"{SpecialDomain.NATIVE}.{NativeConceptCode.TEXT}"
        )

    @pytest.mark.parametrize("category", ["small", "medium"])
    async def test_condition_dry_run_success(
        self,
        pipe_run_mode: PipeRunMode,
        job_metadata: JobMetadata,
        load_test_library: Callable[[list[Path]], None],
        category: Literal["small", "medium"],
    ):
        """A dry run with valid inputs succeeds on the real pipe, whichever outcome the category chooses."""
        load_test_library([Path("tests/integration/pipelex/pipes/controller/pipe_condition")])
        # Create test data using CategoryInput for the real pipe basic_condition_by_category_2
        category_input = CategoryInput(category=category)
        input_data_stuff = StuffFactory.make_stuff(
            concept=ConceptFactory.make(
                concept_code="CategoryInput",
                domain_code="test_pipe_condition_2",
                description="test_pipe_condition_2.CategoryInput",
                structure_class_name="CategoryInput",
            ),
            content=category_input,
            name="input_data",
        )

        working_memory = WorkingMemoryFactory.make_from_single_stuff(input_data_stuff)

        # Run dry run using the real pipe - this should succeed
        pipe_output = await get_pipe_router().run(
            pipe_job=PipeJobFactory.make_pipe_job(
                pipe=get_required_entry_pipe(pipe_code="basic_condition_by_category_2"),
                pipe_run_params=PipeRunParamsFactory.make_run_params(pipe_run_mode=pipe_run_mode),
                working_memory=working_memory,
                job_metadata=job_metadata,
            ),
        )
        pretty_print(pipe_output)
        # Verify the dry run succeeded
        assert pipe_output is not None
        assert pipe_output.working_memory is not None
        assert pipe_output.main_stuff is not None

        # For dry run, the output should be a synthetic result from the chosen pipe
        final_result = pipe_output.main_stuff
        assert isinstance(final_result.content, TextContent)

        # Verify working memory structure is preserved
        final_working_memory = pipe_output.working_memory
        assert len(final_working_memory.root) >= 1  # At least the result should be there

        # Original input should still be there
        original_input = final_working_memory.get_optional_stuff("input_data")
        if original_input:
            assert isinstance(original_input.content, CategoryInput)
            assert original_input.content.category == category

    async def test_condition_dry_run_missing_inputs_failure(
        self, pipe_run_mode: PipeRunMode, job_metadata: JobMetadata, load_test_library: Callable[[list[Path]], None]
    ):
        """Test PipeCondition dry run with missing inputs using real pipe - should fail with PipeRouterError."""
        load_test_library([Path("tests/integration/pipelex/pipes/controller/pipe_condition")])
        # Create empty working memory - missing required input
        empty_working_memory = WorkingMemoryFactory.make_empty()

        # Run dry run using the real pipe - this should fail with PipeRouterError
        with pytest.raises(PipeRouterError) as exc_info:
            await get_pipe_router().run(
                pipe_job=PipeJobFactory.make_pipe_job(
                    pipe=get_required_entry_pipe(pipe_code="basic_condition_by_category_2"),
                    pipe_run_params=PipeRunParamsFactory.make_run_params(pipe_run_mode=pipe_run_mode),
                    working_memory=empty_working_memory,
                    job_metadata=job_metadata,
                ),
            )

        # Verify the error details
        error = exc_info.value
        assert error.pipe_code == "basic_condition_by_category_2"
        assert "missing required inputs" in str(error)

        # Check the underlying cause is PipeRunInputsError with missing_inputs details
        cause = error.__cause__
        assert isinstance(cause, PipeRunInputsError)
        assert cause.missing_inputs is not None
        assert "input_data" in cause.missing_inputs
