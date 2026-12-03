"""`pipelex-agent run --runner hosted` shows its main output's data as it is, in every output: kajson's form, which the
durable route relays for most contents, is read back with every key under its own name, and a plain form, the blocking
route's dump or a `JSON` content's, is shown as it stands.

`run_hosted` is mocked at the agent CLI seam, so no request leaves.
"""

from __future__ import annotations

import io
import json
from typing import TYPE_CHECKING, Any

import pytest
from pipelex_sdk.runs import RunResults

from pipelex.cli.agent_cli.commands.agent_output import CliOutputFormat
from pipelex.cli.agent_cli.commands.run.method_cmd import run_method_cmd
from pipelex.hosted.client_factory import PIPELEX_API_KEY_ENV_KEY, PIPELEX_BASE_URL_ENV_KEY
from pipelex.hosted.hosted_run import HostedRunOutcome, MainStuffEncoding
from pipelex.hosted.run_config import RunExecution
from tests.unit.pipelex.hosted.cases import HostedMainOutputs

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

AGENT_RUN_HOSTED_MODULE = "pipelex.cli.agent_cli.commands.run._run_hosted"
METHOD_REF = "github.com/Pipelex/methods/text_stats@v0.1.7"


class TestRunHostedMainOutput:
    @pytest.fixture(autouse=True)
    def hosted_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A key for the hosted client, no base URL from this machine, and stdin a TTY so no input is read from it."""
        monkeypatch.setenv(PIPELEX_API_KEY_ENV_KEY, "plx_sk_test_not_a_secret")
        monkeypatch.delenv(PIPELEX_BASE_URL_ENV_KEY, raising=False)
        mock_stdin = io.StringIO("")
        mock_stdin.isatty = lambda: True  # type: ignore[assignment]
        monkeypatch.setattr("sys.stdin", mock_stdin)

    @pytest.mark.parametrize(
        ("topic", "results", "encoding", "expected"),
        HostedMainOutputs.SHOWN_DATA,
        ids=[case[0] for case in HostedMainOutputs.SHOWN_DATA],
    )
    @pytest.mark.parametrize(
        ("with_memory", "output_format"),
        [(False, CliOutputFormat.JSON), (True, CliOutputFormat.JSON), (False, CliOutputFormat.MARKDOWN), (True, CliOutputFormat.MARKDOWN)],
        ids=["compact_json", "with_memory_json", "compact_markdown", "with_memory_markdown"],
    )
    def test_every_output_shows_the_main_output_s_data_as_it_is(
        self,
        mocker: MockerFixture,
        capsys: pytest.CaptureFixture[str],
        topic: str,
        results: dict[str, Any],
        encoding: str,
        expected: dict[str, Any],
        with_memory: bool,
        output_format: CliOutputFormat,
    ) -> None:
        """The compact and `--with-memory` JSON and the Markdown show each key under its own name, nothing dropped or added."""
        outcome = HostedRunOutcome(results=RunResults.model_validate(results), main_stuff_encoding=MainStuffEncoding(encoding))
        mocker.patch(f"{AGENT_RUN_HOSTED_MODULE}.run_hosted", new=mocker.AsyncMock(return_value=outcome))

        run_method_cmd(name=METHOD_REF, runner=RunExecution.HOSTED, with_memory=with_memory, output_format=output_format)

        printed = capsys.readouterr().out
        shown: Any
        match output_format:
            case CliOutputFormat.JSON:
                envelope = json.loads(printed)
                shown = envelope["main_stuff"]["json"] if with_memory else envelope
            case CliOutputFormat.MARKDOWN:
                shown = json.loads(printed.split("```json\n", 1)[1].split("\n```", 1)[0])
        assert shown == expected, topic
