from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pytest
from mthds.protocol.problem.registry import CoreCode

from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.pipes.inputs.exceptions import PipeRunInputsError
from pipelex.core.stuffs.text_content import TextContent
from pipelex.interpreter_hub import (
    clear_current_library,
    get_concept_library,
    get_current_library_id_or_none,
    get_library_manager,
    set_current_library,
)
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
from pipelex.pipe_run.pipe_job_factory import PipeJobFactory
from pipelex.pipe_run.pipe_run_params import PipeRunParams
from pipelex.pipe_run.pipe_run_params_factory import PipeRunParamsFactory
from pipelex.pipeline.validate_bundle import validate_bundle
from pipelex.runtime_hub import scoped_content_generator
from pipelex.system.pipe_run_mode import PipeRunMode

if TYPE_CHECKING:
    from collections.abc import Callable

    from mthds.protocol.pipeline_inputs import PipelineInputs
    from pytest_mock import MockerFixture

    from pipelex.pipe_run.pipe_job import PipeJob
    from pipelex.system.job_metadata import JobMetadata

_CONSTRAINED_MTHDS = """
domain = "entry_inputs_ahead_test"
description = "A pipe whose input slots declare contract facts and options"

[pipe.greet]
type = "PipeCompose"
description = "Greet a customer"
output = "Text"
template = "$code $tone"

[pipe.greet.inputs]
code = { concept = "Text", min_length = 3 }
tone = { concept = "Text", choices = ["warm", "formal"] }
"""


def _teardown_validation_library(outer_library_id: str) -> None:
    validation_library_id = get_current_library_id_or_none()
    if validation_library_id is not None and validation_library_id != outer_library_id:
        set_current_library(library_id=outer_library_id)
        get_library_manager().teardown(library_id=validation_library_id)
    clear_current_library()


async def _make_job(*, inputs: dict[str, Any], job_metadata: JobMetadata, pipe_run_mode: PipeRunMode = PipeRunMode.LIVE) -> PipeJob:
    result = await validate_bundle(mthds_contents=[_CONSTRAINED_MTHDS])
    pipe = next(pipe for pipe in result.pipes if pipe.code == "greet")
    working_memory = WorkingMemoryFactory.make_from_pipeline_inputs(
        cast("PipelineInputs", inputs), concept_provider=get_concept_library(), input_specs=pipe.inputs, read_scope=None
    )
    return PipeJobFactory.make_pipe_job(
        pipe=pipe,
        job_metadata=job_metadata,
        working_memory=working_memory,
        pipe_run_params=PipeRunParamsFactory.make_run_params(pipe_run_mode=pipe_run_mode),
    )


async def _validate_entry_pipe(*, pipe_job: PipeJob) -> None:
    """Validate the job's pipe as its run does at the entry, its own code being the only one on the pipe stack."""
    pipe_run_params = pipe_job.pipe_run_params.make_deep_copy()
    pipe_run_params.push_pipe_to_stack(pipe_code=pipe_job.pipe.code)
    await pipe_job.pipe.validate_before_run(
        job_metadata=pipe_job.job_metadata, working_memory=pipe_job.get_working_memory(), pipe_run_params=pipe_run_params
    )


@pytest.mark.asyncio(loop_scope="class")
class TestEntryInputsCheckedAhead:
    async def test_the_run_params_start_unchecked(self) -> None:
        """No factory call marks a run's entry inputs as checked."""
        assert not PipeRunParamsFactory.make_run_params().are_entry_inputs_checked

    async def test_the_mark_survives_the_params_serialized_and_read_back(self) -> None:
        """The mark is part of the params' payload, so a process reading them back skips the gate as the dispatcher meant."""
        pipe_run_params = PipeRunParamsFactory.make_run_params().model_copy(update={"are_entry_inputs_checked": True})
        read_back = PipeRunParams.model_validate_json(pipe_run_params.model_dump_json())
        assert read_back.are_entry_inputs_checked

    async def test_inputs_that_honour_their_contracts_mark_the_job_and_its_run_skips_the_gate(
        self, mocker: MockerFixture, load_empty_library: Callable[[], str], job_metadata: JobMetadata
    ) -> None:
        """A job checked ahead is marked, and its entry pipe then validates without checking the contracts again."""
        outer_library_id = load_empty_library()
        try:
            pipe_job = await _make_job(inputs={"code": "ABC", "tone": "warm"}, job_metadata=job_metadata)
            await pipe_job.check_entry_inputs_ahead()
            assert pipe_job.pipe_run_params.are_entry_inputs_checked

            gate_spy = mocker.spy(PipeAbstract, "ensure_inputs_honour_their_contracts")
            await _validate_entry_pipe(pipe_job=pipe_job)
            gate_spy.assert_not_called()
        finally:
            _teardown_validation_library(outer_library_id)

    async def test_an_unmarked_job_still_checks_its_inputs_at_the_entry_pipe(
        self, mocker: MockerFixture, load_empty_library: Callable[[], str], job_metadata: JobMetadata
    ) -> None:
        """Without the mark, the entry pipe's gate checks the contracts, as a run in the dispatching process does."""
        outer_library_id = load_empty_library()
        try:
            pipe_job = await _make_job(inputs={"code": "ABC", "tone": "warm"}, job_metadata=job_metadata)
            gate_spy = mocker.spy(PipeAbstract, "ensure_inputs_honour_their_contracts")
            await _validate_entry_pipe(pipe_job=pipe_job)
            gate_spy.assert_called_once()
        finally:
            _teardown_validation_library(outer_library_id)

    @pytest.mark.parametrize(
        ("inputs", "refusal"),
        [
            pytest.param({"code": "AB", "tone": "warm"}, "fewer than 3 characters", id="length"),
            pytest.param({"code": "ABC", "tone": "shouty"}, "not one of the options", id="choices"),
        ],
    )
    async def test_an_input_breaking_its_contract_is_refused_ahead_as_the_gate_refuses_it(
        self, load_empty_library: Callable[[], str], job_metadata: JobMetadata, inputs: dict[str, Any], refusal: str
    ) -> None:
        """The check ahead refuses with the gate's own `input.invalid`, and leaves the job unmarked."""
        outer_library_id = load_empty_library()
        try:
            pipe_job = await _make_job(inputs=inputs, job_metadata=job_metadata)
            with pytest.raises(PipeRunInputsError, match=refusal) as exc_info:
                await pipe_job.check_entry_inputs_ahead()
            assert exc_info.value.resolve_error_code() == CoreCode.INPUT_INVALID
            assert not pipe_job.pipe_run_params.are_entry_inputs_checked
        finally:
            _teardown_validation_library(outer_library_id)

    async def test_a_missing_input_is_left_to_the_run_which_refuses_it_as_missing(
        self, load_empty_library: Callable[[], str], job_metadata: JobMetadata
    ) -> None:
        """A run that would refuse a missing input before its gate is neither checked nor marked ahead."""
        outer_library_id = load_empty_library()
        try:
            pipe_job = await _make_job(inputs={"tone": "shouty"}, job_metadata=job_metadata)
            await pipe_job.check_entry_inputs_ahead()
            assert not pipe_job.pipe_run_params.are_entry_inputs_checked
            with pytest.raises(PipeRunInputsError) as exc_info:
                await _validate_entry_pipe(pipe_job=pipe_job)
            assert exc_info.value.resolve_error_code() == CoreCode.INPUT_MISSING
        finally:
            _teardown_validation_library(outer_library_id)

    async def test_a_dry_run_is_neither_checked_nor_marked_ahead(
        self, mocker: MockerFixture, load_empty_library: Callable[[], str], job_metadata: JobMetadata
    ) -> None:
        """A dry run's values are never checked against their contracts, ahead or at the entry pipe."""
        outer_library_id = load_empty_library()
        try:
            pipe_job = await _make_job(inputs={"code": "AB", "tone": "shouty"}, job_metadata=job_metadata, pipe_run_mode=PipeRunMode.DRY)
            gate_spy = mocker.spy(PipeAbstract, "ensure_inputs_honour_their_contracts")
            await pipe_job.check_entry_inputs_ahead()
            gate_spy.assert_not_called()
            assert not pipe_job.pipe_run_params.are_entry_inputs_checked
        finally:
            _teardown_validation_library(outer_library_id)

    async def test_an_input_given_by_url_is_loaded_in_process_and_its_checked_value_held_inline(
        self, mocker: MockerFixture, load_empty_library: Callable[[], str], job_metadata: JobMetadata
    ) -> None:
        """A dispatcher whose generator loads only inside a workflow still checks a value given by URL, and the run reads that value."""
        outer_library_id = load_empty_library()
        try:
            pipe_job = await _make_job(
                inputs={"code": TextContent(url="data:text/plain;base64,QUJD"), "tone": "warm"},
                job_metadata=job_metadata,
            )
            workflow_generator = mocker.MagicMock()
            workflow_generator.load_stored_texts = mocker.AsyncMock(side_effect=RuntimeError("Not in workflow event loop"))
            with scoped_content_generator(workflow_generator):
                await pipe_job.check_entry_inputs_ahead()

            workflow_generator.load_stored_texts.assert_not_called()
            assert pipe_job.pipe_run_params.are_entry_inputs_checked
            code_content = pipe_job.get_working_memory().get_stuff("code").content
            assert isinstance(code_content, TextContent)
            assert code_content.url is None
            assert code_content.text == "ABC"
        finally:
            _teardown_validation_library(outer_library_id)

    async def test_an_input_given_by_url_breaking_its_contract_is_refused_ahead(
        self, load_empty_library: Callable[[], str], job_metadata: JobMetadata
    ) -> None:
        """The value a URL holds is checked as an inline value is, and the job is left unmarked."""
        outer_library_id = load_empty_library()
        try:
            pipe_job = await _make_job(
                inputs={"code": TextContent(url="data:text/plain;base64,QUI="), "tone": "warm"},
                job_metadata=job_metadata,
            )
            with pytest.raises(PipeRunInputsError, match="fewer than 3 characters") as exc_info:
                await pipe_job.check_entry_inputs_ahead()
            assert exc_info.value.resolve_error_code() == CoreCode.INPUT_INVALID
            assert not pipe_job.pipe_run_params.are_entry_inputs_checked
        finally:
            _teardown_validation_library(outer_library_id)
