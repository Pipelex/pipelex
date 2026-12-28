"""The result files of a run whose output the work policy refuses to write as indented text."""

import json
from collections.abc import Callable
from typing import Any

import pytest
from pytest_mock import MockerFixture

from pipelex.core.stuffs.stored_value_output import render_unloaded_output_html, render_unloaded_output_markdown
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.pipe_run.delivery_executor import DeliveryExecutor
from pipelex.system.work_policy import WorkPlace
from tests.helpers.recording_work_policy import REFUSAL, recording_work_policy


def _nested_lists(*, depth: int) -> Any:
    value: Any = [1] * 50
    for _ in range(depth):
        value = [value]
    return value


class _Report(StructuredContent):
    body: TextContent
    figures: list[int]


@pytest.mark.asyncio(loop_scope="class")
class TestDeliveryRefusedRendering:
    @pytest.mark.parametrize(
        ("concept_ref", "is_known_here", "refused_files"),
        [
            # The HTML of a known JSON value is tables, not the text that was refused.
            ("native.JSON", True, ["main_stuff.md"]),
            ("somewhere.Unknown", False, ["main_stuff.md", "main_stuff.html"]),
        ],
    )
    async def test_the_json_files_are_delivered_compact_and_the_others_say_why(
        self, mocker: MockerFixture, concept_ref: str, is_known_here: bool, refused_files: list[str]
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
        for file_name in refused_files:
            text = files[file_name].data.decode()
            assert REFUSAL.reason in text
            assert REFUSAL.advice in text
            assert "rows" not in text

    @pytest.mark.parametrize("render", [render_unloaded_output_markdown, render_unloaded_output_html])
    async def test_an_output_not_loaded_keeps_its_description_beside_the_reason(self, render: Callable[..., str]) -> None:
        body = TextContent(url="pipelex-storage://org_a/value.txt", size=5000, mime_type="text/plain", preview="The report")
        with recording_work_policy(limits={WorkPlace.STRUCTURED_TEXT: 100}):
            text = render(content=_Report(body=body, figures=[7] * 50))
        assert "main_stuff.body" in text
        assert REFUSAL.reason in text
        assert "figures" not in text
