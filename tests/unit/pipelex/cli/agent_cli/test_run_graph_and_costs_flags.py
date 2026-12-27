"""Unit tests: `--graph/--no-graph` and `--costs/--no-costs` of `pipelex-agent run`, on this machine and on a hosted run.

They steer what a run on this machine draws and records. A hosted run does neither, so it refuses one the caller gives,
and runs when the caller gives none.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from pipelex_sdk.runs import RunResults
from typer.testing import CliRunner

from pipelex.cli.agent_cli._agent_cli import app as agent_app
from pipelex.hosted.hosted_run import HostedRunOutcome

if TYPE_CHECKING:
    from pathlib import Path
    from unittest.mock import AsyncMock

    from pytest_mock import MockerFixture

RUN_MODULE = "pipelex.cli.agent_cli.commands.run"
BUNDLE = """domain = "probe"
main_pipe = "summarize"

[pipe.summarize]
type = "PipeLLM"
description = "Summarize"
inputs = { text = "Text" }
output = "Text"
prompt = "Summarize $text"
"""
MANIFEST = """[package]
name = "probe"
address = "github.com/acme/probe"
version = "1.0.0"
description = "A probe"
main_pipe = "summarize"

[exports.probe]
pipes = ["summarize"]
"""
HOSTED_RESULTS: dict[str, Any] = {"pipeline_run_id": "run_7", "main_stuff": {"words": 4}}


@pytest.mark.usefixtures("hosted_env")
@pytest.mark.parametrize("command", ["bundle", "pipe", "method"])
class TestRunGraphAndCostsFlags:
    @pytest.fixture
    def run_args(self, tmp_path: Path, command: str) -> list[str]:
        method_dir = tmp_path / "method"
        method_dir.mkdir()
        (method_dir / "bundle.mthds").write_text(BUNDLE, encoding="utf-8")
        (method_dir / "METHODS.toml").write_text(MANIFEST, encoding="utf-8")
        match command:
            case "bundle":
                target = ["bundle", str(method_dir)]
            case "pipe":
                target = ["pipe", "summarize", "-L", str(method_dir)]
            case _:
                target = ["method", str(method_dir)]
        return ["run", *target, "--format", "json"]

    @pytest.fixture
    def run_hosted(self, mocker: MockerFixture) -> AsyncMock:
        outcome = HostedRunOutcome(results=RunResults.model_validate(HOSTED_RESULTS))
        mocked: AsyncMock = mocker.patch(f"{RUN_MODULE}._run_hosted.run_hosted", new=mocker.AsyncMock(return_value=outcome))
        return mocked

    @pytest.mark.parametrize(
        ("flags", "argument"),
        [
            (["--graph"], "--graph/--no-graph"),
            (["--no-graph"], "--graph/--no-graph"),
            (["--costs"], "--costs/--no-costs"),
            (["--no-costs"], "--costs/--no-costs"),
            (["--no-graph", "--no-costs"], "--graph/--no-graph and --costs/--no-costs"),
        ],
    )
    def test_a_hosted_run_refuses_the_flag_it_is_given(self, run_hosted: AsyncMock, run_args: list[str], flags: list[str], argument: str) -> None:
        result = CliRunner().invoke(agent_app, [*run_args, "--runner", "hosted", *flags])

        assert result.exit_code == 1, result.output
        assert result.stdout == ""
        problem = json.loads(result.stderr)
        assert problem["code"] == "client.argument_invalid"
        assert problem["params"]["argument"] == argument
        assert problem["message"] == (
            f"{argument} only apply to a run on this machine, and this run executes on the hosted API. Pass --runner local to run it here."
        )
        run_hosted.assert_not_awaited()

    def test_the_flag_is_refused_before_the_inputs_are_read(self, run_hosted: AsyncMock, run_args: list[str]) -> None:
        """A caller holding stdin open is answered at once, and inputs that do not parse do not hide the flag."""
        result = CliRunner().invoke(agent_app, [*run_args, "--runner", "hosted", "--no-graph"], input="{not json")

        assert result.exit_code == 1, result.output
        assert json.loads(result.stderr)["params"]["argument"] == "--graph/--no-graph"
        run_hosted.assert_not_awaited()

    def test_a_hosted_run_given_neither_runs(self, run_hosted: AsyncMock, run_args: list[str]) -> None:
        result = CliRunner().invoke(agent_app, [*run_args, "--runner", "hosted"])

        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout) == HOSTED_RESULTS["main_stuff"]
        run_hosted.assert_awaited_once()

    @pytest.mark.parametrize(
        ("flags", "is_graph", "is_costs"),
        [
            ([], True, True),
            (["--graph", "--costs"], True, True),
            (["--no-graph"], False, True),
            (["--no-costs"], True, False),
        ],
    )
    def test_a_local_run_draws_and_records_unless_told_not_to(
        self, mocker: MockerFixture, run_args: list[str], command: str, flags: list[str], is_graph: bool, is_costs: bool
    ) -> None:
        mocker.patch(f"{RUN_MODULE}.{command}_cmd.make_pipelex_for_agent_cli")
        run_core = mocker.patch(f"{RUN_MODULE}.{command}_cmd.run_pipeline_core", new=mocker.AsyncMock(return_value={"words": 4}))

        result = CliRunner().invoke(agent_app, [*run_args, "--runner", "local", *flags])

        assert result.exit_code == 0, result.output
        assert run_core.await_args is not None
        assert run_core.await_args.kwargs["graph"] is is_graph
        assert run_core.await_args.kwargs["costs"] is is_costs
