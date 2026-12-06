import threading
from collections.abc import Callable, Generator
from typing import Any

import pytest
from mthds.protocol.pipeline_inputs import PipelineInputs
from pytest_mock import MockerFixture

from pipelex.config import get_config
from pipelex.errors.problem import ProblemView
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.interpreter_hub import clear_current_library, get_library_manager, get_required_entry_pipe
from pipelex.libraries.method_derivation_threads import METHOD_DERIVATION_THREADS, run_method_derivation
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
from pipelex.pipeline import execution_seams as execution_seams_module
from pipelex.pipeline import validate_in_process as validate_in_process_module
from pipelex.pipeline.exceptions import FileInputWalkBudgetError, ValidateBundleError
from pipelex.pipeline.execution_seams import acquire_library, prepare_pipe_job
from pipelex.pipeline.file_input_consumers import FileInputConsumer, collect_file_input_consumers
from pipelex.pipeline.validate_in_process import validate_bundles_in_process
from pipelex.system.configuration.configs import PipelineExecutionConfig
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.storage_scope import DRY_RUN_USER_ID

_DOMAIN = "walk_at_setup"
_TRANSCRIPT_URL = "https://example.com/transcript.pdf"


def _shared_levels_bundle(*, depth: int) -> str:
    """A chain of sequences in which each level calls the next level twice, the last level extracting the transcript."""
    level_pipes: list[str] = []
    for level_index in range(depth):
        next_pipe = "extract_pages" if level_index == depth - 1 else f"level_{level_index + 1}"
        pipe_code = "main" if level_index == 0 else f"level_{level_index}"
        level_pipes.append(f"""
[pipe.{pipe_code}]
type = "PipeSequence"
description = "Call the next level twice"
inputs = {{ transcript = "Document" }}
output = "Page[]"
steps = [{{ pipe = "{next_pipe}", result = "first_pages" }}, {{ pipe = "{next_pipe}", result = "pages" }}]
""")
    return f"""domain = "{_DOMAIN}"
description = "Shared levels reading a transcript"
main_pipe = "main"
{"".join(level_pipes)}
[pipe.extract_pages]
type = "PipeExtract"
description = "Extract the transcript's pages"
inputs = {{ transcript = "Document" }}
output = "Page[]"
"""


def _shared_levels_reading_any_value_bundle(*, depth: int, concept: str) -> str:
    """The shared levels with every slot typed `concept`, whose mock holds no file, the last level reading it in a prompt."""
    level_pipes: list[str] = []
    for level_index in range(depth):
        next_pipe = "summarize" if level_index == depth - 1 else f"level_{level_index + 1}"
        pipe_code = "main" if level_index == 0 else f"level_{level_index}"
        level_pipes.append(f"""
[pipe.{pipe_code}]
type = "PipeSequence"
description = "Call the next level twice"
inputs = {{ transcript = "{concept}" }}
output = "Text"
steps = [{{ pipe = "{next_pipe}", result = "first_summary" }}, {{ pipe = "{next_pipe}", result = "summary" }}]
""")
    return f"""domain = "{_DOMAIN}_any"
description = "Shared levels reading a value of any kind"
main_pipe = "main"
{"".join(level_pipes)}
[pipe.summarize]
type = "PipeLLM"
description = "Summarize the transcript"
inputs = {{ transcript = "{concept}" }}
output = "Text"
prompt = '''Summarize:
@transcript
'''
"""


def _run_config(*, mock_inputs: bool) -> PipelineExecutionConfig:
    return (
        get_config()
        .interpreter.pipeline_execution.with_execution_overrides(generate_graph=False, mock_inputs=mock_inputs)
        .model_copy(update={"is_normalize_data_urls_to_storage": True})
    )


@pytest.fixture(name="shared_levels_pipe")
def shared_levels_pipe_fixture() -> Generator[PipeAbstract, None, None]:
    library_id = "walk_at_setup_lib"
    _, qualified_main_pipe = acquire_library(library_id=library_id, mthds_contents=[_shared_levels_bundle(depth=4)])
    try:
        assert qualified_main_pipe is not None
        yield get_required_entry_pipe(pipe_code=qualified_main_pipe)
    finally:
        get_library_manager().teardown(library_id=library_id)
        clear_current_library()


async def _prepare(*, pipe: PipeAbstract, mock_inputs: bool, inputs: PipelineInputs | None) -> None:
    await prepare_pipe_job(
        pipe=pipe,
        library_id="walk_at_setup_lib",
        execution_config=_run_config(mock_inputs=mock_inputs),
        pipe_run_mode=PipeRunMode.DRY,
        pipeline_run_id="walk-at-setup-run-id",
        user_id=DRY_RUN_USER_ID,
        storage_scope="test/scope",
        read_scope=None,
        inputs=inputs,
    )


@pytest.mark.asyncio(loop_scope="class")
class TestFileInputWalkAtSetup:
    async def test_a_method_past_the_walk_budget_is_refused_before_its_inputs_are_prepared(
        self, mocker: MockerFixture, shared_levels_pipe: PipeAbstract
    ) -> None:
        mocker.patch.object(get_config().interpreter.method_limits, "max_file_input_walk_visits", 3)
        prepare_spy = mocker.spy(execution_seams_module, "prepare_file_inputs")

        with pytest.raises(FileInputWalkBudgetError):
            await _prepare(pipe=shared_levels_pipe, mock_inputs=False, inputs=PipelineInputs({"transcript": _TRANSCRIPT_URL}))

        assert prepare_spy.call_count == 0

    async def test_the_walk_runs_in_the_method_derivation_pool(self, mocker: MockerFixture, shared_levels_pipe: PipeAbstract) -> None:
        walk_threads: list[str] = []

        def _recording_walk(entry_pipe: PipeAbstract) -> dict[str, list[FileInputConsumer]]:
            walk_threads.append(threading.current_thread().name)
            return collect_file_input_consumers(entry_pipe)

        mocker.patch.object(execution_seams_module, "collect_file_input_consumers", side_effect=_recording_walk)

        await _prepare(pipe=shared_levels_pipe, mock_inputs=False, inputs=PipelineInputs({"transcript": _TRANSCRIPT_URL}))

        assert len(walk_threads) == 1
        assert walk_threads[0].startswith(METHOD_DERIVATION_THREADS.name)

    async def test_a_dry_run_on_mock_inputs_walks_as_a_run_with_files_would(self, mocker: MockerFixture, shared_levels_pipe: PipeAbstract) -> None:
        mocker.patch.object(get_config().interpreter.method_limits, "max_file_input_walk_visits", 3)

        with pytest.raises(FileInputWalkBudgetError):
            await _prepare(pipe=shared_levels_pipe, mock_inputs=True, inputs=None)

    async def test_a_validation_reports_a_method_past_the_walk_budget(self, mocker: MockerFixture) -> None:
        mocker.patch.object(get_config().interpreter.method_limits, "max_file_input_walk_visits", 3)

        with pytest.raises(ValidateBundleError) as exc_info:
            await validate_bundles_in_process(mthds_contents=[_shared_levels_bundle(depth=4)])

        problem = exc_info.value.to_problem(view=ProblemView.OPERATOR)
        assert any(item.code == PipelexErrorCode.DEPLOYMENT_FILE_INPUT_WALK_BUDGET_EXCEEDED for item in problem.errors or [])

    async def test_a_method_within_the_walk_budget_validates(self) -> None:
        await validate_bundles_in_process(mthds_contents=[_shared_levels_bundle(depth=4)])

    async def test_a_validations_artifacts_are_derived_in_the_method_derivation_pool(self, mocker: MockerFixture) -> None:
        derivation_threads: list[str] = []

        async def _recording_run(func: Callable[..., Any], /, **kwargs: Any) -> Any:
            def _recorded(**inner_kwargs: Any) -> Any:
                derivation_threads.append(threading.current_thread().name)
                return func(**inner_kwargs)

            return await run_method_derivation(_recorded, **kwargs)

        mocker.patch.object(validate_in_process_module, "run_method_derivation", side_effect=_recording_run)

        await validate_bundles_in_process(mthds_contents=[_shared_levels_bundle(depth=2)])

        assert len(derivation_threads) == 1
        assert derivation_threads[0].startswith(METHOD_DERIVATION_THREADS.name)

    @pytest.mark.parametrize("concept", ["Anything", "Dynamic"])
    async def test_a_validation_reports_the_budget_for_an_input_taking_any_file(self, mocker: MockerFixture, concept: str) -> None:
        """A run may send a document to an `Anything` or `Dynamic` input, whose mock is no file, so the validation walks too."""
        mocker.patch.object(get_config().interpreter.method_limits, "max_file_input_walk_visits", 3)

        with pytest.raises(ValidateBundleError) as exc_info:
            await validate_bundles_in_process(mthds_contents=[_shared_levels_reading_any_value_bundle(depth=4, concept=concept)])

        problem = exc_info.value.to_problem(view=ProblemView.OPERATOR)
        assert any(item.code == PipelexErrorCode.DEPLOYMENT_FILE_INPUT_WALK_BUDGET_EXCEEDED for item in problem.errors or [])
