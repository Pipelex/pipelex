"""What a refused validation or run reads to word its answer is read in a worker thread, so other requests are served meanwhile."""

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pytest_mock import MockerFixture

from pipelex.base_exceptions import PipelexError
from pipelex.config import get_config
from pipelex.interpreter_hub import get_library_manager
from pipelex.libraries.pipe import pipe_library as pipe_library_module
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.pipe_run import dry_run_in_process
from pipelex.pipe_run.dry_run_in_process import best_effort_graph_spec
from pipelex.pipeline import validate_bundle as validate_bundle_module
from pipelex.pipeline import validate_bundle_translation
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.pipeline_run_setup import pipeline_run_setup
from pipelex.pipeline.validate_bundle import validate_bundle
from pipelex.pipeline.validate_bundle_translation import HOST_LIBRARY_FILE_PLACEHOLDER
from pipelex.system.pipe_run_mode import PipeRunMode

_NOTES_BUNDLE = """
domain      = "notes"
description = "Short notes"
main_pipe   = "write_note"

[pipe.write_note]
type        = "PipeCompose"
description = "Write a note"
inputs      = { subject = "Text" }
output      = "Text"
template    = "Note on $subject"
"""


def _recording_threads(*, mocker: MockerFixture, target: Any, attribute: str) -> list[threading.Thread]:
    """The thread of each call made to a function from now on."""
    original: Callable[..., Any] = getattr(target, attribute)
    threads: list[threading.Thread] = []

    def recorded(*args: Any, **kwargs: Any) -> Any:
        threads.append(threading.current_thread())
        return original(*args, **kwargs)

    mocker.patch.object(target, attribute, recorded)
    return threads


@pytest.mark.asyncio(loop_scope="class")
class TestVerdictWorkOffTheEventLoop:
    async def test_the_host_s_library_files_are_withheld_off_the_loop(self, tmp_path: Path, mocker: MockerFixture) -> None:
        host_library_file = tmp_path / "notes.mthds"
        host_library_file.write_text(_NOTES_BUNDLE, encoding="utf-8")
        threads = _recording_threads(mocker=mocker, target=validate_bundle_translation, attribute="_host_library_files")

        with pytest.raises(ValidateBundleError) as raised:
            await validate_bundle(mthds_contents=[_NOTES_BUNDLE], library_dirs=[tmp_path])

        assert HOST_LIBRARY_FILE_PLACEHOLDER in str(raised.value)
        assert str(tmp_path) not in str(raised.value)
        assert len(threads) == 1
        assert threading.current_thread() not in threads

    async def test_the_pipes_nearest_a_mistyped_run_target_are_looked_for_off_the_loop(self, mocker: MockerFixture) -> None:
        threads = _recording_threads(mocker=mocker, target=pipe_library_module, attribute="close_pipe_refs")

        with pytest.raises(PipelexError) as raised:
            await pipeline_run_setup(
                execution_config=get_config().interpreter.pipeline_execution,
                storage_scope="test/scope",
                read_scope=None,
                user_id="test-user",
                mthds_contents=[_NOTES_BUNDLE],
                pipe_code="write_notes",
                pipe_run_mode=PipeRunMode.DRY,
            )

        assert raised.value.caller_params() == {"pipe": "write_notes", "suggestions": ["notes.write_note"]}
        assert threads
        assert threading.current_thread() not in threads

    async def test_the_pipes_a_validation_names_are_selected_off_the_loop(self, mocker: MockerFixture) -> None:
        threads = _recording_threads(mocker=mocker, target=validate_bundle_module, attribute="_pipes_to_dry_run")

        with pytest.raises(PipelexError) as raised:
            await validate_bundle(mthds_contents=[_NOTES_BUNDLE], dry_run_pipe_codes=["write_notes"])
        result = await validate_bundle(mthds_contents=[_NOTES_BUNDLE], dry_run_pipe_codes=["write_note"])

        assert raised.value.caller_params() == {"pipe": "write_notes", "suggestions": ["notes.write_note"]}
        assert [pipe.pipe_ref for pipe in result.pipes] == ["notes.write_note"]
        assert len(threads) == 2
        assert threading.current_thread() not in threads

    async def test_the_pipe_of_a_graph_is_looked_for_off_the_loop(self, load_empty_library: Callable[[], str], mocker: MockerFixture) -> None:
        library_id = load_empty_library()
        threads = _recording_threads(mocker=mocker, target=pipe_library_module, attribute="close_pipe_refs")

        assert await best_effort_graph_spec(pipe_ref="write_notes", library_id=library_id, log_context="test") is None
        assert len(threads) == 1
        assert threading.current_thread() not in threads

    async def test_the_pipe_of_a_graph_that_a_ref_names_waits_for_no_thread(
        self, load_empty_library: Callable[[], str], mocker: MockerFixture
    ) -> None:
        library_id = load_empty_library()
        blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=_NOTES_BUNDLE)
        get_library_manager().load_from_blueprints(library_id=library_id, blueprints=[blueprint])
        derivation = mocker.patch.object(dry_run_in_process, "run_method_derivation")

        assert await best_effort_graph_spec(pipe_ref="notes.write_note", library_id=library_id, log_context="test") is not None
        derivation.assert_not_called()
