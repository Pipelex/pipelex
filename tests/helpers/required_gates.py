"""The one rule that decides whether a test needing an outside tool may skip when the tool is absent.

Some tests need a binary the Python environment does not provide: node for the TypeScript emission gates,
FFmpeg for the audio conversion backend. On a developer's machine they skip without it. A CI job that provisions
the tool sets an environment variable declaring it mandatory, and under that variable an absent tool is a
**failure** instead of a skip, so a broken provisioning step cannot pass as a quiet skip. Every such gate reads
its variable here, so the spellings that mean "not required" cannot drift between gates.
"""

import os
from typing import NoReturn

import pytest

_FALSE_SPELLINGS = {"", "0", "false", "no"}


def gate_is_required(*, env_var: str) -> bool:
    """Whether this run declared the gate named by `env_var` mandatory rather than opportunistic."""
    return os.environ.get(env_var, "").strip().lower() not in _FALSE_SPELLINGS


def skip_or_fail(*, reason: str, env_var: str, fail_hint: str = "", skip_hint: str = "") -> NoReturn:
    """Skip, unless the run declared the gate mandatory, in which case what is missing is the failure."""
    if gate_is_required(env_var=env_var):
        pytest.fail(f"{reason}, and {env_var} is set, so this gate may not skip.{fail_hint}")
    pytest.skip(f"{reason}{skip_hint}")
