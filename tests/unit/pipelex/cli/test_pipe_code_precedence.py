"""A pipe code is looked up in the caller's own library first, then among the pipes installed methods export."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
import typer

from pipelex.cli.agent_cli.commands.agent_output import CliOutputFormat
from pipelex.cli.agent_cli.commands.run.pipe_cmd import run_pipe_cmd as agent_run_pipe_cmd
from pipelex.cli.agent_cli.commands.validate.pipe_cmd import validate_pipe_cmd as agent_validate_pipe_cmd
from pipelex.cli.commands.run.pipe_cmd import run_pipe_cmd
from pipelex.cli.commands.validate.pipe_cmd import validate_pipe_cmd
from pipelex.cli.exceptions import ExportedPipeAmbiguousError
from pipelex.cli.method_resolver import resolve_pipe_from_exports
from pipelex.system.environment import PIPELEXPATH_ENV_KEY

if TYPE_CHECKING:
    from pathlib import Path

    from pytest_mock import MockerFixture

RUN = "pipelex.cli.commands.run.pipe_cmd"
VALIDATE = "pipelex.cli.commands.validate.pipe_cmd"
AGENT_RUN = "pipelex.cli.agent_cli.commands.run.pipe_cmd"
AGENT_VALIDATE = "pipelex.cli.agent_cli.commands.validate.pipe_cmd"


def _bundle(*, domain: str, pipe_code: str) -> str:
    return f"""\
domain = "{domain}"
description = "A bundle"

[pipe.{pipe_code}]
type = "PipeCompose"
description = "Say hello"
inputs = {{ topic = "Text" }}
output = "Text"
template = "Hello $topic"
"""


class TestPipeCodePrecedence:
    @pytest.fixture(autouse=True)
    def store(self, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
        """An installed-methods store of its own, no PIPELEXPATH, and a working directory with nothing in it."""
        store_dir = tmp_path / "store"
        store_dir.mkdir()
        mocker.patch("pipelex.cli.installed_methods.GLOBAL_METHODS_DIR", store_dir)
        mocker.patch("pipelex.cli.installed_methods.PROJECT_METHODS_DIR", tmp_path / "project-methods")
        monkeypatch.delenv(PIPELEXPATH_ENV_KEY, raising=False)
        (tmp_path / "cwd").mkdir()
        monkeypatch.chdir(tmp_path / "cwd")
        return store_dir

    def _install(self, *, store: Path, name: str, pipe_code: str = "greet") -> Path:
        method_dir = store / name
        method_dir.mkdir()
        (method_dir / "METHODS.toml").write_text(
            f'[package]\naddress = "github.com/acme/{name}"\nversion = "0.1.0"\ndescription = "A method"\nname = "{name}"\n'
            f'[exports.{name}]\npipes = ["{pipe_code}"]\n',
            encoding="utf-8",
        )
        (method_dir / "bundle.mthds").write_text(_bundle(domain=name, pipe_code=pipe_code), encoding="utf-8")
        return method_dir

    def _library(self, *, parent: Path, content: str) -> Path:
        library_dir = parent / "library"
        library_dir.mkdir()
        (library_dir / "bundle.mthds").write_text(content, encoding="utf-8")
        return library_dir

    @pytest.mark.parametrize("named_by", ["library_dir", "pipelexpath"])
    @pytest.mark.parametrize("installed", [["greetings"], ["greetings", "salutations"]], ids=["one-method", "several-methods"])
    def test_the_library_s_own_pipe_wins(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, store: Path, named_by: str, installed: list[str]
    ) -> None:
        """Several installed methods exporting the code are no ambiguity either: none of them is asked."""
        for name in installed:
            self._install(store=store, name=name)
        library_dir = self._library(parent=tmp_path, content=_bundle(domain="mine", pipe_code="greet"))
        library_dirs: list[str] | None = [str(library_dir)]
        if named_by == "pipelexpath":
            monkeypatch.setenv(PIPELEXPATH_ENV_KEY, str(library_dir))
            library_dirs = None

        assert resolve_pipe_from_exports("greet", library_dirs=library_dirs) is None

    @pytest.mark.parametrize(
        "content",
        [
            pytest.param(_bundle(domain="mine", pipe_code="farewell"), id="another-pipe"),
            pytest.param(_bundle(domain="mine", pipe_code="farewell").replace("Say hello", "Not greet"), id="the-code-in-a-text"),
            pytest.param("domain = ", id="a-bundle-that-does-not-parse-nor-name-it"),
            pytest.param('description = "Do not greet"\n# greet = nobody\noops = \n', id="a-bundle-that-does-not-parse-and-only-mentions-it"),
        ],
    )
    def test_an_installed_method_answers_for_a_pipe_the_library_lacks(self, tmp_path: Path, store: Path, content: str) -> None:
        method_dir = self._install(store=store, name="greetings")
        library_dir = self._library(parent=tmp_path, content=content)

        method = resolve_pipe_from_exports("greet", library_dirs=[str(library_dir)])

        assert method is not None
        assert method.path == method_dir

    def test_a_pipe_declared_with_an_escaped_key_is_the_library_s_own(self, tmp_path: Path, store: Path) -> None:
        self._install(store=store, name="greetings")
        library_dir = self._library(parent=tmp_path, content=_bundle(domain="mine", pipe_code='"gr\\u0065et"'))

        assert resolve_pipe_from_exports("greet", library_dirs=[str(library_dir)]) is None

    @pytest.mark.parametrize("missing", ["gone", "gone.mthds"])
    def test_a_library_entry_that_does_not_exist_declares_nothing(self, tmp_path: Path, store: Path, missing: str) -> None:
        self._install(store=store, name="greetings")

        assert resolve_pipe_from_exports("greet", library_dirs=[str(tmp_path / missing)]) is not None

    @pytest.mark.parametrize(
        "content",
        [
            "[pipe.greet\n",
            "[pipe.greet # to finish\n",
            "[pipe.greet}\n",
            '[pipe]\n"greet" = {\n',
            "[pipe]\ngreet.type = \n",
            "[pipe]\ngreet {\n",
            "pipe = { greet = {\n",
        ],
    )
    def test_a_broken_bundle_declaring_the_pipe_is_left_to_the_load(self, tmp_path: Path, store: Path, content: str) -> None:
        """The library may declare it, so the load reports what is wrong rather than another pipe running in its place."""
        self._install(store=store, name="greetings")
        library_dir = self._library(parent=tmp_path, content=content)

        assert resolve_pipe_from_exports("greet", library_dirs=[str(library_dir)]) is None

    def test_several_installed_methods_are_ambiguous_when_the_library_lacks_the_pipe(self, store: Path) -> None:
        self._install(store=store, name="greetings")
        self._install(store=store, name="salutations")

        with pytest.raises(ExportedPipeAmbiguousError):
            resolve_pipe_from_exports("greet", library_dirs=None)

    def test_a_pipe_nobody_exports_is_left_to_the_library(self, store: Path) -> None:
        self._install(store=store, name="greetings")

        assert resolve_pipe_from_exports("farewell", library_dirs=None) is None

    def test_the_human_commands_say_which_method_answers(
        self, mocker: MockerFixture, capsys: pytest.CaptureFixture[str], tmp_path: Path, store: Path
    ) -> None:
        method_dir = self._install(store=store, name="greetings")
        library_dir = self._library(parent=tmp_path, content=_bundle(domain="mine", pipe_code="farewell"))
        execute_run = mocker.patch(f"{RUN}.execute_run")
        execute_validate = mocker.patch(f"{VALIDATE}.execute_validate")

        run_pipe_cmd(pipe_code="greet", library_dir=[str(library_dir)], hosted=False)
        assert execute_run.call_args.kwargs["library_dir"] == [str(method_dir), str(library_dir)]
        assert f"'greetings' (github.com/acme/greetings), in {method_dir}" in capsys.readouterr().err

        validate_pipe_cmd(pipe_code="greet")
        assert execute_validate.call_args.kwargs["library_dirs"] == [method_dir]
        assert f"'greetings' (github.com/acme/greetings), in {method_dir}" in capsys.readouterr().err

        run_pipe_cmd(pipe_code="farewell", library_dir=[str(library_dir)], hosted=False)
        assert execute_run.call_args.kwargs["library_dir"] == [str(library_dir)]
        assert capsys.readouterr().err == ""

    def test_the_agent_commands_say_it_beside_their_result(self, mocker: MockerFixture, capsys: pytest.CaptureFixture[str], store: Path) -> None:
        """Stdout stays the result alone."""
        method_dir = self._install(store=store, name="greetings")
        for module in (AGENT_RUN, AGENT_VALIDATE):
            mocker.patch(f"{module}.make_pipelex_for_agent_cli")
            mocker.patch(f"{module}.Pipelex.teardown_if_needed")
        mocker.patch(f"{AGENT_RUN}.parse_cli_inputs", return_value=mocker.Mock(pipeline_inputs=None, inputs_base_dir=None))
        run_core = mocker.patch(f"{AGENT_RUN}.run_pipeline_core", new=mocker.AsyncMock(return_value={"text": "Hello"}))
        validate_core = mocker.patch(f"{AGENT_VALIDATE}.validate_pipe_core", new=mocker.AsyncMock(return_value={"success": True}))

        agent_run_pipe_cmd(pipe_code="greet", hosted=False, output_format=CliOutputFormat.JSON)
        printed = capsys.readouterr()
        assert json.loads(printed.out) == {"text": "Hello"}
        assert f"'greetings' (github.com/acme/greetings), in {method_dir}" in printed.err
        assert run_core.call_args.kwargs["library_dirs"] == [str(method_dir)]

        agent_validate_pipe_cmd(pipe_code="greet", output_format=CliOutputFormat.JSON)
        printed = capsys.readouterr()
        assert json.loads(printed.out) == {"success": True}
        assert f"'greetings' (github.com/acme/greetings), in {method_dir}" in printed.err
        assert validate_core.call_args.kwargs["library_dirs"] == [method_dir]

    @pytest.mark.parametrize("error_format", [CliOutputFormat.JSON, CliOutputFormat.MARKDOWN])
    def test_a_failed_agent_run_says_it_inside_its_one_problem(
        self, mocker: MockerFixture, capsys: pytest.CaptureFixture[str], store: Path, error_format: CliOutputFormat
    ) -> None:
        self._install(store=store, name="greetings")
        mocker.patch(f"{AGENT_RUN}.make_pipelex_for_agent_cli")
        mocker.patch(f"{AGENT_RUN}.Pipelex.teardown_if_needed")
        mocker.patch(f"{AGENT_RUN}.parse_cli_inputs", return_value=mocker.Mock(pipeline_inputs=None, inputs_base_dir=None))
        mocker.patch(f"{AGENT_RUN}.run_pipeline_core", new=mocker.AsyncMock(side_effect=ValueError("no greeting")))

        with pytest.raises(typer.Exit):
            agent_run_pipe_cmd(pipe_code="greet", hosted=False, output_format=error_format)

        printed = capsys.readouterr().err
        match error_format:
            case CliOutputFormat.JSON:
                assert "'greetings' (github.com/acme/greetings)" in json.loads(printed)["note"]
            case CliOutputFormat.MARKDOWN:
                assert printed.startswith("## ")
                assert "- **note:** Pipe 'greet' comes from the installed method 'greetings'" in printed
