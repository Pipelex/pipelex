"""What a run states to the work policy of all it keeps in memory: what its steps give, and the stored texts it reads."""

import asyncio
from collections.abc import Callable
from contextvars import Context
from typing import Any

import pytest
from mthds.protocol.pipeline_inputs import PipelineInputs
from pytest_mock import MockerFixture

from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.config import get_config
from pipelex.core.stuffs.json_content import JSONContent
from pipelex.core.stuffs.run_memory import ask_to_hold_result
from pipelex.core.stuffs.stored_value_content import StoredValueContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.interpreter_hub import get_library_manager
from pipelex.kernel.stored_value_ops import load_stored_values_through_leaf
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.pipeline.execution_seams import prepare_pipe_job
from pipelex.pipeline.exceptions import PipelineExecutionError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.job_metadata import JobMetadata
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.work_policy import WorkMeasure, WorkPlace, scoped_run_work_policy
from pipelex.tools.storage.in_memory_storage_provider import InMemoryStorageProvider
from pipelex.tools.uri.uri_read_scope import UriReference
from pipelex.tools.uri.uri_text import load_texts_from_any_uris
from pipelex.tools.uri.url_text_budget import scoped_run_url_text_budget
from tests.helpers.recording_work_policy import REFUSAL, RecordingWorkPolicy, recording_work_policy

_PLACE = WorkPlace.RUN_MEMORY
_NOTE = "A note of the kitchen. "

_LETTER = """
domain = "run_memory_letter"
description = "Writes a letter in three steps"
main_pipe = "write_letter"

[pipe.write_letter]
type = "PipeSequence"
description = "Writes the letter"
inputs = { note = "Text" }
output = "Text"
steps = [
  { pipe = "write_opening", result = "opening" },
  { pipe = "write_body", result = "body" },
  { pipe = "write_closing", result = "closing" },
]

[pipe.write_opening]
type = "PipeCompose"
description = "Writes the opening"
inputs = { note = "Text" }
output = "Text"
template = "$note"

[pipe.write_body]
type = "PipeCompose"
description = "Writes the body"
inputs = { note = "Text" }
output = "Text"
template = "$note"

[pipe.write_closing]
type = "PipeCompose"
description = "Writes the closing"
inputs = { note = "Text" }
output = "Text"
template = "$note"
"""

_STORED_JSON = '{"scores": [1, 2, 3]}'
# The object, its key, the list and the three numbers.
_JSON_TREE_PARTS = 6


async def _run(*, run_mode: PipeRunMode = PipeRunMode.LIVE) -> str:
    execution_config = get_config().interpreter.pipeline_execution.with_execution_overrides(generate_graph=False)
    runner = PipelexMTHDSProtocol(execution_config=execution_config, pipe_run_mode=run_mode)
    response = await runner.execute(mthds_contents=[_LETTER], inputs={"note": _NOTE})
    return response.pipe_output.main_stuff_as_str


class _LeafElsewhere:
    """Reads stored texts as a distributed leaf does: outside the run's context, whose tally it never sees."""

    def __init__(self, *, texts: dict[str, str]) -> None:
        self._storage = InMemoryStorageProvider()
        self._storage.root.update({key: text.encode("utf-8") for key, text in texts.items()})

    async def load_stored_texts(self, *, uri_references: list[UriReference], **_kwargs: Any) -> list[str]:
        reading = load_texts_from_any_uris(uri_references=uri_references, read_scope=None, storage_provider=self._storage)
        return await asyncio.get_running_loop().create_task(reading, context=Context())


@pytest.mark.asyncio(loop_scope="class")
class TestRunMemoryWorkPolicy:
    @pytest.mark.parametrize("run_mode", [PipeRunMode.LIVE, PipeRunMode.DRY])
    async def test_each_step_adds_what_it_gives_to_what_the_run_holds(self, run_mode: PipeRunMode) -> None:
        with recording_work_policy() as policy:
            await _run(run_mode=run_mode)

        first, second, third = policy.amounts_at(place=_PLACE, measure=WorkMeasure.CHARACTERS)
        assert 0 < first < second < third
        values = policy.amounts_at(place=_PLACE, measure=WorkMeasure.VALUES)
        assert values == [values[0], 2 * values[0], 3 * values[0]]

    async def test_the_steps_add_up_when_a_host_runs_the_outermost_pipe_itself(self, load_empty_library: Callable[[], str]) -> None:
        """A distributed worker calls the pipe with no router around it, so the pipe opens the run's tally."""
        library_id = load_empty_library()
        blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=_LETTER)
        pipes = get_library_manager().load_from_blueprints(library_id=library_id, blueprints=[blueprint])
        pipe = next(pipe for pipe in pipes if pipe.code == "write_letter")
        pipe_job = await prepare_pipe_job(
            storage_scope="test/scope",
            read_scope=None,
            pipe=pipe,
            library_id=library_id,
            execution_config=get_config().interpreter.pipeline_execution.with_execution_overrides(generate_graph=False),
            pipe_run_mode=PipeRunMode.LIVE,
            pipeline_run_id="test-run-memory",
            user_id="pytest",
            inputs=PipelineInputs({"note": _NOTE}),
        )
        assert pipe_job.working_memory is not None

        with recording_work_policy() as policy:
            await pipe.run_pipe(
                job_metadata=pipe_job.job_metadata, working_memory=pipe_job.working_memory, pipe_run_params=pipe_job.pipe_run_params
            )

        first, second, third = policy.amounts_at(place=_PLACE, measure=WorkMeasure.VALUES)
        assert (second, third) == (2 * first, 3 * first)

    async def test_a_run_whose_steps_give_too_much_together_is_refused(self) -> None:
        """Each step alone stays under the limit, which the three pass together."""
        limits = {_PLACE: 2 * len(_NOTE)}
        with recording_work_policy(limits=limits, limited_measure=WorkMeasure.CHARACTERS), pytest.raises(PipelineExecutionError) as exc_info:
            await _run()

        assert REFUSAL.reason in str(exc_info.value)

    async def test_with_no_policy_nothing_is_measured(self, mocker: MockerFixture) -> None:
        measure = mocker.patch("pipelex.core.stuffs.run_memory.measure_held_amounts")

        assert await _run() == _NOTE
        measure.assert_not_called()

    async def test_workflow_code_asks_the_policy_of_the_run_what_a_process_would_ask_its_own(self, mocker: MockerFixture) -> None:
        with recording_work_policy() as process_policy:
            await _run()
        expected = [dict(request.amounts) for request in process_policy.requests if request.place == _PLACE]

        mocker.patch("pipelex.system.work_policy.get_workflow_execution", return_value=mocker.MagicMock())
        for _execution in range(2):
            run_policy = RecordingWorkPolicy(limits={})
            with scoped_run_work_policy(policy=run_policy):
                await _run()
            assert [dict(request.amounts) for request in run_policy.requests if request.place == _PLACE] == expected

    @pytest.mark.parametrize(
        ("content_class", "stored_text", "values", "characters"),
        [
            pytest.param(TextContent, _NOTE, 1, len(_NOTE), id="text"),
            pytest.param(JSONContent, _STORED_JSON, _JSON_TREE_PARTS, len(_STORED_JSON), id="json"),
        ],
    )
    async def test_the_stored_values_that_separate_steps_read_add_up_in_workflow_code(
        self,
        mocker: MockerFixture,
        job_metadata: JobMetadata,
        content_class: type[StoredValueContent],
        stored_text: str,
        values: int,
        characters: int,
    ) -> None:
        """Each leaf counts its own call, in another process: the run's total is the workflow's to keep."""
        nb_steps = 3
        leaf = _LeafElsewhere(texts={f"value_{index}": stored_text for index in range(nb_steps)})
        mocker.patch("pipelex.kernel.stored_value_ops.get_content_generator", return_value=leaf)
        for module in ("pipelex.system.work_policy", "pipelex.kernel.stored_value_ops", "pipelex.tools.uri.uri_text"):
            mocker.patch(f"{module}.get_workflow_execution", return_value=mocker.MagicMock())
        limits = {_PLACE: (nb_steps - 1) * characters}
        run_policy = RecordingWorkPolicy(limits=limits, limited_measure=WorkMeasure.CHARACTERS)

        async def read(*, index: int) -> None:
            await load_stored_values_through_leaf(
                roots={"value": content_class.model_validate({"url": f"pipelex-storage://value_{index}"})},
                read_paths=None,
                job_metadata=job_metadata,
                cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE),
            )

        with scoped_run_url_text_budget(), scoped_run_work_policy(policy=run_policy):
            for index in range(nb_steps - 1):
                await read(index=index)
            with pytest.raises(WorkRefusedError):
                await read(index=nb_steps - 1)

        assert run_policy.amounts_at(place=_PLACE, measure=WorkMeasure.VALUES) == [values * count for count in range(1, nb_steps + 1)]
        assert run_policy.amounts_at(place=_PLACE, measure=WorkMeasure.CHARACTERS) == [characters * count for count in range(1, nb_steps + 1)]

    async def test_a_text_read_in_the_process_of_the_run_is_counted_once(self) -> None:
        """Values naming one URL share its text."""
        storage = InMemoryStorageProvider()
        storage.root["value"] = _STORED_JSON.encode("utf-8")
        references = [UriReference(uri="pipelex-storage://value", position="the value")] * 2

        with recording_work_policy() as policy, scoped_run_url_text_budget():
            await load_texts_from_any_uris(uri_references=references, read_scope=None, storage_provider=storage)

        assert policy.amounts_at(place=_PLACE, measure=WorkMeasure.CHARACTERS) == [len(_STORED_JSON)]

    async def test_a_result_received_from_elsewhere_adds_to_what_the_run_holds(self) -> None:
        with recording_work_policy() as policy:
            with scoped_run_url_text_budget():
                ask_to_hold_result(result=["abc"])
                ask_to_hold_result(result=["def"])
            # Outside any run, a result is judged alone.
            ask_to_hold_result(result=["ghi"])

        assert policy.amounts_at(place=_PLACE, measure=WorkMeasure.VALUES) == [2, 4, 2]
        assert policy.amounts_at(place=_PLACE, measure=WorkMeasure.CHARACTERS) == [3, 6, 3]
