"""One method gets one verdict: every validation of a bundle builds the same mocks and answers the same."""

import json
import os
import subprocess  # ruff: ignore[suspicious-subprocess-import]
import sys
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from tests.integration.pipelex.pipeline import dry_run_verdict_cases
from tests.integration.pipelex.pipeline.dry_run_verdict_cases import DryRunVerdictCases, validation_outcome

_VALIDATIONS = 5
_SUBPROCESS_TIMEOUT_SECONDS = 300


def _outcomes_in_another_process(hash_seed: str) -> dict[str, dict[str, Any]]:
    result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
        [sys.executable, "-m", dry_run_verdict_cases.__name__],
        env={**os.environ, "PYTHONHASHSEED": hash_seed},
        capture_output=True,
        text=True,
        check=False,
        timeout=_SUBPROCESS_TIMEOUT_SECONDS,
    )
    assert result.returncode == 0, result.stderr
    outcomes: dict[str, dict[str, Any]] = json.loads(
        next(line for line in result.stdout.splitlines() if line.startswith("OUTCOMES ")).split(" ", 1)[1]
    )
    return outcomes


@pytest.mark.asyncio(loop_scope="class")
class TestDryRunVerdict:
    @pytest.mark.parametrize("bundle", DryRunVerdictCases.VALID.values(), ids=DryRunVerdictCases.VALID.keys())
    async def test_a_method_reading_ordinary_numbers_is_valid_every_time(self, bundle: str) -> None:
        outcomes = [await validation_outcome(bundle=bundle) for _ in range(_VALIDATIONS)]
        assert [outcome["refusal"] for outcome in outcomes] == [None] * _VALIDATIONS
        assert outcomes[0]["mocks"]
        assert all(outcome == outcomes[0] for outcome in outcomes)

    @pytest.mark.parametrize("bundle", DryRunVerdictCases.INVALID.values(), ids=DryRunVerdictCases.INVALID.keys())
    async def test_a_refused_call_between_two_days_is_reached_every_time(self, bundle: str) -> None:
        outcomes = [await validation_outcome(bundle=bundle) for _ in range(_VALIDATIONS)]
        assert "'fromordinal'" in outcomes[0]["refusal"]
        assert all(outcome == outcomes[0] for outcome in outcomes)

    async def test_two_processes_give_the_same_verdicts_and_mocks(self) -> None:
        """Python hashes texts differently in each process, and with them orders sets."""
        with ThreadPoolExecutor(max_workers=2) as executor:
            first, second = executor.map(_outcomes_in_another_process, ("1", "2"))
        assert first == second
        assert {name for name, outcome in first.items() if outcome["refusal"] is None} == set(DryRunVerdictCases.VALID)
