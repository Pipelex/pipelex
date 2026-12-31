"""Tests for PrettyPrintMode.POOR -- plain text on stderr, whatever the title and the terminal width."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest
from pytest import CaptureFixture
from rich.table import Table

from pipelex.core.stuffs.composite_content import CompositeContent
from pipelex.core.stuffs.json_content import JSONContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.number_content import NumberContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.system.work_policy import WorkPlace
from pipelex.tools.misc.pretty import PrettyPrinter, PrettyPrintMode, pretty_print
from tests.helpers.recording_work_policy import REFUSAL, recording_work_policy

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

    from pipelex.core.stuffs.stuff_content import StuffContent

# The title an operator pipe prints its output under (`pipe_operator.py`): its markup alone is wider than
# an 80-column terminal, which is the width a headless host reports.
OPERATOR_TITLE = "Output of pipe [red]summarize_the_text[/red] [yellow]→[/yellow] [bold green]Text[/bold green] [3 items]"
HEADLESS_TERMINAL_WIDTH = 80


def remove_ansi_escape_codes(text: str) -> str:
    ansi_escape = re.compile(r"\x1B\[[0-?]*[ -/]*[@-~]")
    return ansi_escape.sub("", text)


class TestPrettyPoor:
    @pytest.fixture(autouse=True)
    def _poor_mode(self):
        """Activate POOR mode for every test and restore afterwards."""
        original_mode = PrettyPrinter.mode
        PrettyPrinter.mode = PrettyPrintMode.POOR
        yield
        PrettyPrinter.mode = original_mode

    # The regression this guards used to be an unbounded loop, so without a timeout a reintroduction hangs
    # the run instead of failing it — and `make agent-test` passes no timeout of its own.
    @pytest.mark.timeout(10)
    def test_a_title_wider_than_the_terminal_does_not_hang(self, capsys: CaptureFixture[str]) -> None:
        """The content width used to be the terminal width minus the title's length: a long title drove it
        to zero or below, and the wrapping loop never shortened a line again. The content must come out whole.
        """
        pretty_print("x" * 300, title="T" * 120, console_width=HEADLESS_TERMINAL_WIDTH)

        output = remove_ansi_escape_codes(capsys.readouterr().err)
        content_rows = [row.strip("│ ") for row in output.splitlines() if "x" in row]
        assert "".join(content_rows) == "x" * 300
        # Every row but the last fills the frame: the title's length takes nothing from the content's width.
        assert {len(row) for row in content_rows[:-1]} == {HEADLESS_TERMINAL_WIDTH - 8}

    @pytest.mark.timeout(10)
    def test_a_title_wider_than_the_terminal_keeps_the_frame_inside_it(self, capsys: CaptureFixture[str]) -> None:
        """Not hanging is half the fix: an over-wide title used to widen the frame past the terminal instead,
        so every row wrapped and the box rendered as a mangled double-height one. No row may exceed the width.
        """
        pretty_print("short", title="T" * 120, console_width=HEADLESS_TERMINAL_WIDTH)

        rows = remove_ansi_escape_codes(capsys.readouterr().err).splitlines()
        assert rows
        assert max(len(row) for row in rows) <= HEADLESS_TERMINAL_WIDTH
        # The title is cut rather than dropped, so the reader still sees which panel this is.
        assert "TTT" in "\n".join(rows)

    def test_a_url_prints_under_a_rendered_title_inside_the_terminal(self, capsys: CaptureFixture[str]) -> None:
        """Content that is a bare url takes its own branch, which every image output of every operator pipe
        reaches in this mode. It owes the same two things as the framed branch: a title rendered from its
        markup rather than printed as tags, and nothing drawn wider than the terminal.
        """
        pretty_print("https://example.com/a.png", title=OPERATOR_TITLE, console_width=HEADLESS_TERMINAL_WIDTH)

        output = remove_ansi_escape_codes(capsys.readouterr().err)
        assert "[red]" not in output
        assert "Output of pipe summarize_the_text" in output
        assert "https://example.com/a.png" in output
        assert max(len(row) for row in output.splitlines()) <= HEADLESS_TERMINAL_WIDTH

    def test_a_title_rich_reads_as_an_unmatched_tag_still_prints(self, capsys: CaptureFixture[str]) -> None:
        """A path in square brackets parses as an unmatched closing tag. The poor mode is the one that prints
        whatever happens, so such a title is printed as it stands rather than raising on the execution path.
        """
        pretty_print("value", title="Directory Diff: [/one/left] ↔ [/one/right]", console_width=HEADLESS_TERMINAL_WIDTH)

        output = remove_ansi_escape_codes(capsys.readouterr().err)
        assert "/one/left" in output

    def test_an_operator_title_prints_as_the_text_it_renders_to(self, capsys: CaptureFixture[str]) -> None:
        pretty_print("Hello", title=OPERATOR_TITLE, console_width=HEADLESS_TERMINAL_WIDTH)

        output = remove_ansi_escape_codes(capsys.readouterr().err)
        assert "Output of pipe summarize_the_text → Text [3 items]:" in output
        assert "[red]" not in output

    def test_stuff_content_prints_its_plain_rendering_without_building_a_renderable(self, mocker: MockerFixture, capsys: CaptureFixture[str]) -> None:
        rendered_pretty_mock = mocker.patch.object(TextContent, "rendered_pretty")

        TextContent(text="Hello **world**").pretty_print_content(title="Text")

        rendered_pretty_mock.assert_not_called()
        output = remove_ansi_escape_codes(capsys.readouterr().err)
        assert "Hello **world**" in output
        assert "object at 0x" not in output

    def test_structured_stuff_content_prints_text_not_a_repr(self, capsys: CaptureFixture[str]) -> None:
        NumberContent(number=3).pretty_print_content(title="Number")

        output = remove_ansi_escape_codes(capsys.readouterr().err)
        assert "│ 3 " in output
        assert "object at 0x" not in output

    @pytest.mark.parametrize("held_in", ["itself", "list", "composite", "beside_a_decimal_and_a_set"])
    def test_a_stored_text_not_loaded_prints_as_its_reference(self, capsys: CaptureFixture[str], held_in: str) -> None:
        """A step's output prints before its stored values are loaded, and the print never fails the step."""
        stored_text = TextContent(url="reports/q3.txt", size=18, mime_type="text/plain", preview="The whole")
        content: StuffContent
        match held_in:
            case "list":
                content = ListContent[TextContent](items=[stored_text])
            case "composite":
                content = CompositeContent.model_validate({"report": stored_text})
            case "beside_a_decimal_and_a_set":
                content = CompositeContent.model_validate({"report": stored_text, "total": Decimal("12.50"), "tags": {"q3"}})
            case _:
                content = stored_text
        content.pretty_print_content(title="Output")
        output = remove_ansi_escape_codes(capsys.readouterr().err)
        assert "The whole" in output
        assert "reports/q3.txt" in output
        assert "18" in output

    def test_a_rich_renderable_prints_as_its_text(self, capsys: CaptureFixture[str]) -> None:
        table = Table("Pipe")
        table.add_row("summarize_the_text")

        pretty_print(table, title="Pipes", console_width=HEADLESS_TERMINAL_WIDTH)

        output = remove_ansi_escape_codes(capsys.readouterr().err)
        assert "summarize_the_text" in output
        assert "object at 0x" not in output

    def test_a_text_the_work_policy_refuses_prints_its_reason(self, capsys: CaptureFixture[str]) -> None:
        """A step that succeeded never fails on the print of its output."""
        with recording_work_policy(limits={WorkPlace.STRUCTURED_TEXT: 10}):
            JSONContent(json_obj={"rows": [1, 2, 3]}).pretty_print_content(title="Output")

        output = remove_ansi_escape_codes(capsys.readouterr().err)
        assert REFUSAL.reason in output
        assert "rows" not in output
