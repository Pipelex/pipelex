"""The result files of a run whose output the work policy refuses to write as indented text."""

import json
from typing import Any

import pytest
from pytest_mock import MockerFixture

from pipelex.pipe_run.delivery_executor import DeliveryExecutor
from pipelex.system.work_policy import WorkPlace
from tests.helpers.recording_work_policy import REFUSAL, recording_work_policy


def _nested_lists(*, depth: int) -> Any:
    value: Any = [1] * 50
    for _ in range(depth):
        value = [value]
    return value


@pytest.mark.asyncio(loop_scope="class")
class TestDeliveryRefusedRendering:
    @pytest.mark.parametrize(
        ("concept_ref", "is_known_here"),
        [("native.JSON", True), ("somewhere.Unknown", False)],
    )
    async def test_the_json_files_are_delivered_compact_and_the_others_say_why(
        self, mocker: MockerFixture, concept_ref: str, is_known_here: bool
    ) -> None:
        """The run succeeded: a program still loads its output, and a person reads the policy's reason and advice."""
        content = {"json_obj": {"rows": _nested_lists(depth=40)}}
        main_stuff = {"stuff_code": "abc", "stuff_name": "main_stuff", "concept": concept_ref, "content": content}
        raw_output = mocker.MagicMock()
        raw_output.tokens_usages = None
        raw_output.usage_assembly_error = None
        raw_output.pipe_io_artifacts = None
        raw_output.graph_spec = None
        raw_output.working_memory_raw = {"root": {"main_stuff": main_stuff}, "aliases": {}}

        with recording_work_policy(limits={WorkPlace.STRUCTURED_TEXT: 1000}):
            files = await DeliveryExecutor().generate_result_files(raw_output, read_scope=None)

        assert json.loads(files["working_memory.json"].data)["root"]["main_stuff"]["content"] == content
        main_stuff_json = json.loads(files["main_stuff.json"].data)
        assert main_stuff_json == (content["json_obj"] if is_known_here else content)
        assert b"\n" not in files["main_stuff.json"].data
        if is_known_here:
            markdown_text = files["main_stuff.md"].data.decode()
            assert REFUSAL.reason in markdown_text
            assert REFUSAL.advice in markdown_text
