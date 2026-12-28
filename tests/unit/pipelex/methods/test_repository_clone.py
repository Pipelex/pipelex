"""A git command that fills a clone is stopped, with what it started, as soon as someone refuses its bytes or its time runs out."""

from __future__ import annotations

import os
import sys
import time
from typing import TYPE_CHECKING

import pytest
from mthds.package.exceptions import VCSFetchError

from pipelex.methods.repository_clone import RepositoryClone
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.work_policy import WorkMeasure, WorkPlace, WorkRefusal, WorkRequest, work_policy_slot

if TYPE_CHECKING:
    from pathlib import Path

# How long the stand-in for git would run if nothing stopped it.
_ENDLESS_SECONDS = 60

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the stand-in for git is a shell script")


@pytest.fixture(name="clone_dir")
def clone_dir_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A clone directory, with a `git` on the path that stores a pack in it, starts a helper, and never ends."""
    clone_dir = tmp_path / "clone"
    objects_dir = clone_dir / ".git" / "objects"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    git = bin_dir / "git"
    git.write_text(
        f"#!/bin/sh\nmkdir -p '{objects_dir}/pack'\nsleep {_ENDLESS_SECONDS} &\necho $! > '{tmp_path}/helper.pid'\n"
        f"head -c 5000 /dev/zero > '{objects_dir}/pack/tmp_pack_partial'\nwait\n",
        encoding="utf-8",
    )
    git.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return clone_dir


def _ensure_helper_ended(tmp_path: Path) -> None:
    helper_pid = int((tmp_path / "helper.pid").read_text(encoding="utf-8"))
    for _poll in range(100):
        try:
            os.kill(helper_pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    msg = "the process git started still runs"
    raise AssertionError(msg)


class TestRepositoryClone:
    def test_a_refused_download_is_stopped_while_it_runs(self, clone_dir: Path, tmp_path: Path) -> None:
        asked: list[int] = []

        def policy(request: WorkRequest, /) -> WorkRefusal | None:
            assert request.place == WorkPlace.METHOD_REPOSITORY_CLONE
            asked.append(request.amounts[WorkMeasure.BYTES])
            return WorkRefusal(reason="The repository is large.", advice="Use a smaller one.") if asked[-1] >= 5000 else None

        repository = RepositoryClone(clone_url="https://example.com/r.git", clone_dir=clone_dir, timeout_seconds=_ENDLESS_SECONDS)
        work_policy_slot.install(policy=policy)
        started_at = time.monotonic()
        try:
            with pytest.raises(WorkRefusedError):
                repository.run_transfer(args=["clone"], task="clone it")
        finally:
            work_policy_slot.reset()

        assert time.monotonic() - started_at < _ENDLESS_SECONDS / 2
        assert asked[-1] == 5000
        _ensure_helper_ended(tmp_path)

    def test_whoever_bounds_the_clone_stops_it_too(self, clone_dir: Path, tmp_path: Path) -> None:
        def ensure_clone_size(clone_bytes: int) -> None:
            if clone_bytes >= 5000:
                msg = "no room for it"
                raise ValueError(msg)

        repository = RepositoryClone(
            clone_url="https://example.com/r.git", clone_dir=clone_dir, timeout_seconds=_ENDLESS_SECONDS, ensure_clone_size=ensure_clone_size
        )

        with pytest.raises(ValueError, match="no room"):
            repository.run_transfer(args=["clone"], task="clone it")

        _ensure_helper_ended(tmp_path)

    def test_a_policy_refusing_everything_is_asked_before_git_starts(self, clone_dir: Path, tmp_path: Path) -> None:
        repository = RepositoryClone(clone_url="https://example.com/r.git", clone_dir=clone_dir, timeout_seconds=_ENDLESS_SECONDS)
        work_policy_slot.install(policy=lambda _request, /: WorkRefusal(reason="No package is fetched here.", advice="Send its files."))
        try:
            with pytest.raises(WorkRefusedError):
                repository.run_transfer(args=["clone"], task="clone it")
        finally:
            work_policy_slot.reset()

        assert not (tmp_path / "helper.pid").exists()

    def test_a_download_past_what_was_asked_for_is_stopped_and_still_counted(self, clone_dir: Path, tmp_path: Path) -> None:
        asked: list[int] = []

        def policy(request: WorkRequest, /) -> WorkRefusal | None:
            asked.append(request.amounts[WorkMeasure.BYTES])
            return None

        held: list[int] = []
        repository = RepositoryClone(
            clone_url="https://example.com/r.git", clone_dir=clone_dir, timeout_seconds=_ENDLESS_SECONDS, ensure_clone_size=held.append
        )
        work_policy_slot.install(policy=policy)
        try:
            for _attempt in range(2):
                assert repository.run_transfer(args=["fetch"], task="fetch it", max_received_bytes=4999) is False
                _ensure_helper_ended(tmp_path)
        finally:
            work_policy_slot.reset()

        # What a stopped download brought is removed from the clone, and stays spent for the policy.
        assert asked[-1] == 10000
        assert held[-1] == 5000
        assert repository.is_unanswered is False

    def test_a_clone_out_of_time_is_stopped(self, clone_dir: Path, tmp_path: Path) -> None:
        repository = RepositoryClone(clone_url="https://example.com/r.git", clone_dir=clone_dir, timeout_seconds=0.5)

        with pytest.raises(VCSFetchError, match=r"Timed out trying to clone it within 0\.5 seconds"):
            repository.run_transfer(args=["clone"], task="clone it")

        _ensure_helper_ended(tmp_path)
        # It sent something, so another commit of it may come in time.
        assert repository.is_unanswered is False

    def test_a_repository_that_sent_nothing_in_time_is_unanswered(self, tmp_path: Path) -> None:
        repository = RepositoryClone(clone_url="https://example.com/r.git", clone_dir=tmp_path / "clone", timeout_seconds=0)

        assert repository.is_unanswered

    def test_listing_a_commit_out_of_time_is_stopped(self, clone_dir: Path) -> None:
        repository = RepositoryClone(clone_url="https://example.com/r.git", clone_dir=clone_dir, timeout_seconds=0.5)
        started_at = time.monotonic()

        with pytest.raises(VCSFetchError, match="Timed out trying to list"):
            list(repository.commit_entries(name="METHODS.toml"))

        assert time.monotonic() - started_at < _ENDLESS_SECONDS / 2
