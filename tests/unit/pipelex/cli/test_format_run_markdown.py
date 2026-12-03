"""Unit tests for _output_helpers: format_run_markdown()."""

from __future__ import annotations

import json
import subprocess  # ruff: ignore[suspicious-subprocess-import]
from typing import TYPE_CHECKING, Any

import pytest

from pipelex.cli.agent_cli.commands.run._output_helpers import format_run_markdown
from tests.unit.pipelex.cli.format_run_markdown_cases import FormatRunMarkdownCases

if TYPE_CHECKING:
    from pathlib import Path

    from pytest_mock import MockerFixture


class TestFormatRunMarkdown:
    """Tests for format_run_markdown()."""

    def test_rendered_markdown_is_used(self) -> None:
        """A non-empty main_stuff markdown is rendered verbatim under '## Result'."""
        result: dict[str, Any] = {
            "main_stuff": {"json": {"a": 1}, "markdown": "# Hello\n\nWorld", "html": ""},
            "working_memory": {"root": {}},
        }
        markdown = format_run_markdown(result, with_memory=True)
        assert "## Result" in markdown
        assert "# Hello" in markdown
        assert "World" in markdown

    def test_empty_markdown_falls_back_to_json_payload(self) -> None:
        """When main_stuff carries an empty markdown (API runner), the structured json payload is surfaced, not metadata."""
        result: dict[str, Any] = {
            "main_stuff": {"json": {"answer": 42}, "markdown": "", "html": ""},
            "working_memory": {"root": {}},
            "pipeline_run_id": "run-123",
        }
        markdown = format_run_markdown(result, with_memory=True)
        assert "## Result" in markdown
        assert "answer" in markdown, "the pipeline result must appear in the Result section"
        assert "42" in markdown
        assert "run-123" not in markdown, "envelope metadata must not stand in for the result"

    def test_no_main_stuff_falls_back_to_body(self) -> None:
        """A compact-shape result renders its concept JSON as the body."""
        result: dict[str, Any] = {"clauses": [{"id": 1, "text": "clause one"}]}
        markdown = format_run_markdown(result, with_memory=False)
        assert "## Result" in markdown
        assert "clauses" in markdown
        assert "clause one" in markdown

    def test_no_main_output_message(self) -> None:
        """An empty main_stuff with no other payload yields the explicit no-output message."""
        result: dict[str, Any] = {"main_stuff": {}, "working_memory": {"root": {}}}
        markdown = format_run_markdown(result, with_memory=True)
        assert "_The pipeline produced no main output._" in markdown

    def test_main_stuff_dict_without_json_does_not_leak_metadata(self) -> None:
        """A dict main_stuff lacking a json payload must not surface envelope metadata as the Result."""
        result: dict[str, Any] = {
            "main_stuff": {"markdown": "", "html": ""},
            "working_memory": {"root": {}},
            "pipeline_run_id": "run-456",
        }
        markdown = format_run_markdown(result, with_memory=True)
        assert "_The pipeline produced no main output._" in markdown
        assert "run-456" not in markdown, "envelope metadata must not stand in for a missing result"

    def test_empty_markdown_with_json_string_payload_is_decoded(self) -> None:
        """When main_stuff['json'] is a JSON string (a local run's shape), it is decoded so the Result block shows
        structured JSON, not an escaped quoted string.
        """
        payload = json.dumps({"answer": 42, "when": "2024-01-02T03:04:05"}, indent=4)
        result: dict[str, Any] = {
            "main_stuff": {"json": payload, "markdown": "", "html": ""},
            "working_memory": {"root": {}},
        }
        markdown = format_run_markdown(result, with_memory=True)
        assert "## Result" in markdown
        assert '"answer": 42' in markdown, "the string payload must be rendered as structured JSON"
        assert '\\"answer\\"' not in markdown, "the payload must be decoded, not escaped"
        assert '"when": "2024-01-02T03:04:05"' in markdown

    def test_class_marker_payload_starts_no_process(self, mocker: MockerFixture, tmp_path: Path) -> None:
        """A `json` string naming `subprocess.Popen` through kajson class markers is rendered as plain data: the decoder
        never imports the module or calls the class, so no process starts and the marker file is never created.
        """
        marker_file = tmp_path / "MARK"
        popen_spy = mocker.spy(subprocess, "Popen")
        payload = json.dumps({"__class__": "Popen", "__module__": "subprocess", "args": ["touch", str(marker_file)]})
        result: dict[str, Any] = {
            "main_stuff": {"json": payload, "markdown": "", "html": ""},
            "working_memory": {},
        }
        markdown = format_run_markdown(result, with_memory=True)
        assert popen_spy.call_count == 0, "a class marker in the payload must never reach a constructor"
        assert not marker_file.exists(), "the payload must not start a process"
        assert "## Result" in markdown
        assert '"touch"' in markdown, "the payload's data must still be rendered"
        assert '"__class__": "Popen"' in markdown, "the payload is plain data, rendered as it stands"

    def test_nested_class_marker_payload_starts_no_process(self, mocker: MockerFixture, tmp_path: Path) -> None:
        """The same gadget nested inside a list in an otherwise ordinary result starts no process either."""
        marker_file = tmp_path / "MARK"
        popen_spy = mocker.spy(subprocess, "Popen")
        gadget = {"__class__": "Popen", "__module__": "subprocess", "args": ["touch", str(marker_file)]}
        payload = json.dumps({"answer": 42, "items": [gadget]})
        result: dict[str, Any] = {
            "main_stuff": {"json": payload, "markdown": "", "html": ""},
            "working_memory": {},
        }
        markdown = format_run_markdown(result, with_memory=True)
        assert popen_spy.call_count == 0
        assert not marker_file.exists()
        assert '"answer": 42' in markdown

    @pytest.mark.parametrize("with_memory", [True, False], ids=["json_string", "compact_dict"])
    def test_payload_keys_named_like_kajson_keys_are_rendered_as_they_stand(self, with_memory: bool) -> None:
        """The payload is plain data at its source, so keys named `__class__`, `__module__` or `__kajson_escaped__` are the
        content's own: each is rendered under its own name, nothing dropped and nothing read as an escape entry.
        """
        payload = FormatRunMarkdownCases.PAYLOAD_WITH_KAJSON_KEY_NAMES
        result: dict[str, Any]
        if with_memory:
            result = {"main_stuff": {"json": json.dumps(payload, indent=4), "markdown": "", "html": ""}, "working_memory": {}}
        else:
            result = payload
        markdown = format_run_markdown(result, with_memory=with_memory)
        json_block = markdown.split("```json\n", 1)[1].split("\n```", 1)[0]
        assert json.loads(json_block) == payload

    def test_compact_result_keeps_fields_colliding_with_envelope_keys(self) -> None:
        """In compact mode the result IS the concept JSON; a concept field whose name collides with
        an envelope key (e.g. 'main_stuff') must survive into the rendered Result block.
        """
        result: dict[str, Any] = {"summary": "done", "main_stuff": "important value"}
        markdown = format_run_markdown(result, with_memory=False)
        assert "## Result" in markdown
        assert "important value" in markdown, "a concept field colliding with an envelope key must not be dropped"
        assert "summary" in markdown

    def test_compact_result_with_dict_valued_main_stuff_is_not_dropped(self) -> None:
        """A compact concept JSON carrying a dict-valued 'main_stuff' field must not be misread as
        the run envelope: with with_memory=False the result is rendered whole, not dropped as
        'no main output' just because a field happens to be named like an envelope key.
        """
        result: dict[str, Any] = {"summary": "done", "main_stuff": {"foo": "bar"}}
        markdown = format_run_markdown(result, with_memory=False)
        assert "## Result" in markdown
        assert "_The pipeline produced no main output._" not in markdown, "the real result must not be dropped"
        assert "foo" in markdown, "a dict-valued concept field must survive into the Result block"
        assert "bar" in markdown
        assert "summary" in markdown
