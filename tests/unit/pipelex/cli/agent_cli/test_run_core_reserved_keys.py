"""A local `pipelex-agent run` shows its main output's data as it is, in every output: the compact and `--with-memory`
results, `--format json`, the Markdown and `live_run.json` keep each key under its own name, `__class__`, `__module__` and
`__kajson_escaped__` included, and show no class marker or escape entry kajson wrote.
"""

from __future__ import annotations

import asyncio
import io
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from pipelex.cli.agent_cli.commands.agent_output import CliOutputFormat
from pipelex.cli.agent_cli.commands.run._output_helpers import format_run_markdown
from pipelex.cli.agent_cli.commands.run._run_core import run_pipeline_core
from pipelex.cli.agent_cli.commands.run.method_cmd import run_method_cmd
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.stuff_factory import StuffFactory
from tests.unit.pipelex.cli.agent_cli.run_reserved_keys_cases import LocalRunReservedKeys

if TYPE_CHECKING:
    from pathlib import Path

    from pytest_mock import MockerFixture

    from pipelex.core.concepts.native.concept_native import NativeConceptCode
    from pipelex.core.stuffs.stuff_content import StuffContent

RUN_CORE_MODULE = "pipelex.cli.agent_cli.commands.run._run_core"
RUN_METHOD_MODULE = "pipelex.cli.agent_cli.commands.run.method_cmd"
PIPE_CODE = "probe"
STUFF_NAME = "result"


def _run_locally(mocker: MockerFixture, *, concept_code: NativeConceptCode, content: StuffContent, with_memory: bool) -> dict[str, Any]:
    """`run_pipeline_core` over a run whose working memory holds `content` as its main output."""
    stuff = StuffFactory.make_stuff(concept=ConceptFactory.make_native_concept(native_concept_code=concept_code), content=content, name=STUFF_NAME)
    pipe_output = SimpleNamespace(
        working_memory=WorkingMemoryFactory.make_from_single_stuff(stuff),
        graph_spec=None,
        tokens_usages=None,
        result_line=None,
    )
    runner_mock = mocker.MagicMock()
    runner_mock.execute = mocker.AsyncMock(return_value=SimpleNamespace(pipe_output=pipe_output))
    mocker.patch(f"{RUN_CORE_MODULE}.PipelexMTHDSProtocol", return_value=runner_mock)
    mocker.patch(f"{RUN_CORE_MODULE}.get_storage_provider")
    mocker.patch(f"{RUN_CORE_MODULE}.load_stored_values_of_output", new=mocker.AsyncMock(return_value=True))
    return asyncio.run(run_pipeline_core(PIPE_CODE, costs=False, with_memory=with_memory))


def _live_run_json(tmp_path: Path) -> dict[str, Any]:
    disk_output: dict[str, Any] = json.loads(
        (tmp_path / "mthds-wip" / "results" / f"{PIPE_CODE}_output_01" / "live_run.json").read_text(encoding="utf-8")
    )
    return disk_output


def _markdown_json_block(markdown: str) -> Any:
    return json.loads(markdown.split("```json\n", 1)[1].split("\n```", 1)[0])


class TestRunCoreReservedKeys:
    @pytest.fixture
    def tty_stdin(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Make stdin look like a TTY so parse_cli_inputs skips the stdin fallback."""
        mock_stdin = io.StringIO("")
        mock_stdin.isatty = lambda: True  # type: ignore[assignment]
        monkeypatch.setattr("sys.stdin", mock_stdin)

    @pytest.mark.parametrize(
        ("topic", "concept_code", "content", "expected"),
        LocalRunReservedKeys.MAIN_OUTPUTS,
        ids=[case[0] for case in LocalRunReservedKeys.MAIN_OUTPUTS],
    )
    def test_compact_result_markdown_and_live_run_keep_every_key(
        self,
        mocker: MockerFixture,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        topic: str,
        concept_code: NativeConceptCode,
        content: StuffContent,
        expected: Any,
    ) -> None:
        """The compact result is the content's data as it is, and the Markdown and `live_run.json` show the same."""
        monkeypatch.chdir(tmp_path)
        result = _run_locally(mocker, concept_code=concept_code, content=content, with_memory=False)

        assert result == expected, topic
        assert _markdown_json_block(format_run_markdown(result, with_memory=False)) == expected, topic
        assert _live_run_json(tmp_path) == expected, topic

    @pytest.mark.parametrize(
        ("topic", "concept_code", "content", "expected"),
        LocalRunReservedKeys.MAIN_OUTPUTS,
        ids=[case[0] for case in LocalRunReservedKeys.MAIN_OUTPUTS],
    )
    def test_with_memory_main_output_and_working_memory_keep_every_key(
        self,
        mocker: MockerFixture,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        topic: str,
        concept_code: NativeConceptCode,
        content: StuffContent,
        expected: Any,
    ) -> None:
        """`main_stuff.json` is the content's data as it is, and the working memory keeps each of the content's keys."""
        monkeypatch.chdir(tmp_path)
        result = _run_locally(mocker, concept_code=concept_code, content=content, with_memory=True)

        assert json.loads(result["main_stuff"]["json"]) == expected, topic
        disk_output = _live_run_json(tmp_path)
        assert json.loads(disk_output["main_stuff"]["json"]) == expected, topic
        assert disk_output["working_memory"]["root"][STUFF_NAME]["content"] == json.loads(json.dumps(content.smart_dump())), topic

    @pytest.mark.usefixtures("tty_stdin")
    @pytest.mark.parametrize("with_memory", [False, True], ids=["compact", "with_memory"])
    def test_format_json_prints_every_key(
        self,
        mocker: MockerFixture,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        with_memory: bool,
    ) -> None:
        """`--format json` prints the run's result with no key dropped by its name, compact and with the working memory."""
        monkeypatch.chdir(tmp_path)
        _topic, concept_code, content, expected = next(
            case for case in LocalRunReservedKeys.MAIN_OUTPUTS if case[0] == "composite_with_class_and_module_components"
        )
        result = _run_locally(mocker, concept_code=concept_code, content=content, with_memory=with_memory)
        method_mock = mocker.MagicMock()
        method_mock.mthds_files = []
        method_mock.path = tmp_path
        mocker.patch(f"{RUN_METHOD_MODULE}.resolve_method_target", return_value=(PIPE_CODE, [str(tmp_path)], method_mock))
        mocker.patch(f"{RUN_METHOD_MODULE}.make_pipelex_for_agent_cli")
        mocker.patch(f"{RUN_METHOD_MODULE}.Pipelex.teardown_if_needed")
        mocker.patch(f"{RUN_METHOD_MODULE}.run_pipeline_core", new=mocker.AsyncMock(return_value=result))

        run_method_cmd(name="my-method", with_memory=with_memory, output_format=CliOutputFormat.JSON)

        printed = json.loads(capsys.readouterr().out)
        if with_memory:
            assert json.loads(printed["main_stuff"]["json"]) == expected
            assert printed["working_memory"]["root"][STUFF_NAME]["content"] == expected
        else:
            assert printed == expected
        assert "__kajson_escaped__" not in json.dumps(printed)
