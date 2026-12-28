from pathlib import Path

import pytest
from pytest_mock import MockerFixture
from rich.console import Console
from rich.text import Text

from pipelex.core.stuffs import stored_value_output
from pipelex.core.stuffs.json_content import JSONContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stored_value_output import load_stored_values_of_output, render_unloaded_output_markdown
from pipelex.core.stuffs.text_content import TextContent
from pipelex.system.work_policy import WorkMeasure, WorkPlace
from pipelex.tools.storage.in_memory_storage_provider import InMemoryStorageProvider
from tests.helpers.recording_work_policy import REFUSAL, recording_work_policy

STORED_KEY = "local/generated/0123456789abcdef/value.txt"
STORED_TEXT = "The whole report the run produced, longer than its preview.\n" * 8


def _stored_report(*, url: str = f"pipelex-storage://{STORED_KEY}") -> TextContent:
    return TextContent(
        url=url,
        size=len(STORED_TEXT.encode("utf-8")),
        mime_type="text/plain",
        preview=STORED_TEXT[:40],
    )


def _printed(renderable: object) -> str:
    console = Console(width=200, record=True)
    console.print(renderable)
    return console.export_text()


@pytest.mark.asyncio(loop_scope="class")
class TestRunCoreStoredOutput:
    async def test_a_stored_output_is_loaded_and_prints_whole(self):
        storage = InMemoryStorageProvider()
        storage.root[STORED_KEY] = STORED_TEXT.encode("utf-8")
        report = _stored_report()

        output_load = await load_stored_values_of_output(content=report, read_scope=None, storage_provider=storage)

        assert output_load.is_loaded
        assert report.is_loaded
        assert report.require_text() == STORED_TEXT
        assert "The whole report the run produced" in _printed(report.rendered_pretty())

    @pytest.mark.parametrize(
        ("topic", "url"),
        [
            ("the storage cannot serve it", f"pipelex-storage://{STORED_KEY}"),
            ("a local file that is gone", "/nonexistent/directory/report.txt"),
            ("a malformed data URL", "data:text/plain;base64,QQ"),
        ],
    )
    async def test_a_stored_output_that_cannot_be_loaded_prints_its_description(self, mocker: MockerFixture, topic: str, url: str):
        warning_spy = mocker.spy(stored_value_output.log, "warning")
        report = _stored_report(url=url)

        output_load = await load_stored_values_of_output(content=report, read_scope=None, storage_provider=InMemoryStorageProvider())

        assert not output_load.is_loaded, topic
        assert not report.is_loaded, topic
        warning_spy.assert_called_once()
        rendered = report.rendered_pretty()
        assert isinstance(rendered, Text)
        printed = _printed(rendered)
        assert "not loaded" in printed
        assert STORED_TEXT[:40] in printed
        assert "not loaded" in render_unloaded_output_markdown(content=report)
        assert not Path("/nonexistent/directory/report.txt").exists()

    async def test_an_output_the_work_policy_refuses_to_render_is_described_and_stays_readable(self):
        """What the reader opens states the reason and what to change, while the code holding the output still reads its value."""
        storage = InMemoryStorageProvider()
        storage.root[STORED_KEY] = STORED_TEXT.encode("utf-8")
        report = _stored_report()

        with recording_work_policy(limits={WorkPlace.STORED_OUTPUT_RENDERING: len(STORED_TEXT) - 1}) as policy:
            output_load = await load_stored_values_of_output(content=report, read_scope=None, storage_provider=storage)

        assert policy.amounts_at(place=WorkPlace.STORED_OUTPUT_RENDERING, measure=WorkMeasure.CHARACTERS) == [len(STORED_TEXT)]
        assert not output_load.is_loaded
        assert report.require_text() == STORED_TEXT
        rendered = render_unloaded_output_markdown(content=report, refusal=output_load.refusal)
        assert STORED_TEXT not in rendered
        assert "not loaded" not in rendered
        assert REFUSAL.reason in rendered
        assert REFUSAL.advice in rendered

    async def test_an_output_partly_loaded_is_asked_about_too(self):
        """The values a failed load did read may still be printed whole."""
        report = _stored_report()
        report.accept_loaded_text(text=STORED_TEXT)
        content = ListContent[TextContent](items=[report, _stored_report(url="/nonexistent/directory/report.txt")])

        with recording_work_policy(limits={WorkPlace.STORED_OUTPUT_RENDERING: len(STORED_TEXT) - 1}):
            output_load = await load_stored_values_of_output(content=content, read_scope=None, storage_provider=InMemoryStorageProvider())

        assert output_load.refusal == f"{REFUSAL.reason} {REFUSAL.advice}"
        rendered = render_unloaded_output_markdown(content=content, refusal=output_load.refusal)
        # Both are described, the one loaded and the one that could not be.
        assert rendered.count("- `main_stuff") == 2

    async def test_a_stored_value_of_numbers_counts_each_of_them(self):
        payload = JSONContent(url=f"pipelex-storage://{STORED_KEY}")
        payload.accept_loaded_text(text='{"scores": [1.5, 2.5, 3.5]}')

        with recording_work_policy() as policy:
            await load_stored_values_of_output(content=payload, read_scope=None, storage_provider=InMemoryStorageProvider())

        # The key, the numbers, and the object and the list holding them.
        assert policy.amounts_at(place=WorkPlace.STORED_OUTPUT_RENDERING, measure=WorkMeasure.CHARACTERS) == [len("scores") + 3 + 2]
