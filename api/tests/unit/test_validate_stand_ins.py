"""`/validate` judges a step reading the text at an address the method names on a mock."""

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pipelex.tools.uri import uri_bytes
from pytest_mock import MockerFixture

from pipelex_api.exception_handlers import register_exception_handlers
from pipelex_api.routes import router as api_router


def _method(*, url: str) -> str:
    return f"""
domain = "reading_notes"
description = "Point at a note, then read it"
main_pipe = "point_and_read"

[pipe.point_and_read]
type = "PipeSequence"
description = "Point at a note, then read it"
output = "Text"
steps = [
  {{ pipe = "point_at_note", result = "note" }},
  {{ pipe = "read_note", result = "read" }},
]

[pipe.point_at_note]
type = "PipeCompose"
description = "Name where the note is"
output = "Text"

[pipe.point_at_note.construct]
url = "{url}"

[pipe.read_note]
type = "PipeCompose"
description = "Read the note"
inputs = {{ note = "Text" }}
output = "Text"
template = "Note: {{{{ note }}}}"
"""


class TestValidateStandIns:
    @pytest.mark.parametrize("read_scope", [None, "org_abc"])
    @pytest.mark.parametrize("url", ["", "pipelex-storage://org_abc/assets/note.txt", "https://example.com/note.txt"])
    def test_a_step_reading_a_named_note_is_judged_on_a_stand_in(
        self, url: str, read_scope: str | None, tmp_path: Path, mocker: MockerFixture
    ) -> None:
        note_path = tmp_path / "note.txt"
        note_path.write_text("Water the plants on Monday.")
        read_spy = mocker.spy(uri_bytes, "load_bytes_and_mime_type_from_any_uri")
        app = FastAPI()
        app.include_router(api_router, prefix="/v1")
        register_exception_handlers(app)

        response = TestClient(app).post("/v1/validate", json={"mthds_contents": [_method(url=url or str(note_path))], "read_scope": read_scope})

        assert response.status_code == 200, response.text
        assert response.json()["is_valid"] is True
        assert read_spy.await_count == 0
