"""Which version of a package each reference runs, in the store of a runtime that serves callers.

A real git repository in tmp_path holds one package at two tags, with a default branch past both. References to it are
resolved through `resolve_address_based_method`, the store in tmp_path, with the clone and the tag's resolution pointed at
the repository by a `file://` URL. No network.
"""

from __future__ import annotations

import os
import shutil
import subprocess  # ruff: ignore[suspicious-subprocess-import]
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import pytest

from pipelex.libraries.method_load_threads import run_method_load
from pipelex.methods.exceptions import MethodDependencyFetchError, MethodFetchDisabledError, MethodFetchError
from pipelex.methods.fetch_limits import TAG_CHECK_TIMEOUT_SECONDS
from pipelex.methods.fetch_on_miss import (
    AddressesToFetch,
    LoadFetches,
    addresses_to_fetch,
    defer_fetches,
    fetching_off_the_load,
    forget_failed_fetches,
    resolve_address_based_method,
)
from pipelex.methods.fetch_turns import FetchTurn, FetchTurns
from pipelex.methods.fetched_references import bound_references
from pipelex.methods.fetching import FetchedMethodPackage, fetch_method_package
from pipelex.methods.method_ref import parse_method_ref
from pipelex.methods.remote_commit import LS_REMOTE_TIMEOUT_SECONDS, find_remote_commit_sha
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.work_policy import WorkRefusal, work_policy_slot

if TYPE_CHECKING:
    from pathlib import Path

    from pytest_mock import MockerFixture, MockType

    from pipelex.methods.method_ref import MethodRef

REPOSITORY_ADDRESS = "github.com/pipelex-tests/versioned-methods"
FULL_ADDRESS = f"{REPOSITORY_ADDRESS}/scoring"

NAME_LINE = 'name = "scoring"\n'
MANIFEST = f"""\
[package]
{NAME_LINE}address = "{REPOSITORY_ADDRESS}"
version = "0.1.0"
description = "A test package."
"""


class _Remote:
    """The package's repository, and the calls this runtime makes to it."""

    def __init__(self, *, repo_dir: Path, mocker: MockerFixture) -> None:
        self.repo_dir = repo_dir
        self.is_reachable = True
        self.clone_mock: MockType = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", side_effect=self._clone)
        self.check_mock: MockType = mocker.patch("pipelex.methods.fetch_on_miss.find_remote_commit_sha", side_effect=self.check)
        repo_dir.mkdir()
        self._git("init", "--initial-branch=main")

    def _git(self, *args: str) -> str:
        result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
            ["git", "-c", "user.email=test@example.com", "-c", "user.name=Test", "-C", str(self.repo_dir), *args],  # ruff: ignore[start-process-with-partial-path]
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        return result.stdout.strip()

    @property
    def clone_url(self) -> str:
        return f"file://{self.repo_dir}" if self.is_reachable else f"file://{self.repo_dir}-unreachable"

    def _clone(self, *, ref: MethodRef, dest_dir: Path, refuse_structures: bool = False) -> FetchedMethodPackage:
        return fetch_method_package(ref=ref, dest_dir=dest_dir, clone_url=self.clone_url, refuse_structures=refuse_structures)

    def check(self, *, ref: MethodRef, timeout_seconds: float = 60) -> str | None:
        return find_remote_commit_sha(ref=ref, clone_url=self.clone_url, timeout_seconds=timeout_seconds)

    def commit(self, content: str, *, tag: str | None = None, manifest: str = MANIFEST) -> str:
        """Commit the package with this content, move `tag` to the commit when one is given, and return the commit's SHA."""
        (self.repo_dir / "METHODS.toml").write_text(manifest, encoding="utf-8")
        (self.repo_dir / "scoring.mthds").write_text(content, encoding="utf-8")
        self._git("add", "-A")
        self._git("commit", "-m", content)
        if tag is not None:
            self.tag(tag)
        return self._git("rev-parse", "HEAD")

    def tag(self, tag: str) -> None:
        self._git("tag", "--force", "--annotate", tag, "--message", tag)

    def delete_tag(self, tag: str) -> None:
        self._git("tag", "--delete", tag)


@pytest.fixture(name="store_root")
def store_root_fixture(tmp_path: Path, mocker: MockerFixture) -> Path:
    """A runtime that serves callers, with fetching on and empty stores in tmp; returns the store it keeps for itself."""
    mocker.patch("pipelex.cli.installed_methods.GLOBAL_METHODS_DIR", tmp_path / "global-methods")
    mocker.patch("pipelex.cli.installed_methods.PROJECT_METHODS_DIR", tmp_path / "project-methods")
    mocker.patch("pipelex.methods.fetch_on_miss.runs_methods_for_callers", return_value=True)
    mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
    mocker.patch.dict(os.environ, {"XDG_CACHE_HOME": str(tmp_path / "cache-home")})
    return tmp_path / "cache-home" / "pipelex" / "fetched-methods"


@pytest.fixture(name="remote")
def remote_fixture(tmp_path: Path, mocker: MockerFixture) -> _Remote:
    """The package at v1.0.0, then at v2.0.0, then untagged on the default branch."""
    remote = _Remote(repo_dir=tmp_path / "remote", mocker=mocker)
    remote.commit("# one", tag="v1.0.0")
    remote.commit("# two", tag="v2.0.0")
    remote.commit("# main")
    return remote


def _run(reference: str = FULL_ADDRESS) -> str:
    """The content of the package's bundle as a load of `reference` finds it."""
    return (resolve_address_based_method(full_address=reference).path / "scoring.mthds").read_text(encoding="utf-8")


def _copies(store_root: Path) -> list[str]:
    return sorted(entry.name for entry in store_root.iterdir() if not entry.name.startswith("."))


def _make_checks_due(store_root: Path) -> None:
    """Date every record an hour back, so the next load of a tag checks it with its repository."""
    an_hour_ago = time.time() - 3600
    for record_path in (store_root / ".references").iterdir():
        os.utime(record_path, (an_hour_ago, an_hour_ago))


class TestRuntimeStoreVersions:
    @pytest.mark.parametrize("first", ["", "@v1.0.0", "@v2.0.0"], ids=["unpinned first", "v1 first", "v2 first"])
    def test_every_reference_runs_its_own_version_whatever_was_fetched_first(self, store_root: Path, remote: _Remote, first: str) -> None:
        expected = {"": "# main", "@v1.0.0": "# one", "@v2.0.0": "# two"}
        _run(FULL_ADDRESS + first)

        for _load in range(2):
            assert {suffix: _run(FULL_ADDRESS + suffix) for suffix in expected} == expected

        assert len(_copies(store_root)) == 3
        assert remote.clone_mock.call_count == 3

    def test_an_unpinned_reference_keeps_the_first_copy_fetched(self, store_root: Path, remote: _Remote) -> None:
        assert _run() == "# main"
        remote.commit("# main, later")
        _make_checks_due(store_root)

        assert _run() == "# main"
        assert remote.clone_mock.call_count == 1
        remote.check_mock.assert_not_called()

    def test_a_tag_is_checked_with_its_repository_once_in_a_while(self, store_root: Path, remote: _Remote) -> None:
        pinned = f"{FULL_ADDRESS}@v1.0.0"
        for _load in range(3):
            _run(pinned)
        assert remote.check_mock.call_count == 1

        _make_checks_due(store_root)
        for _load in range(3):
            assert _run(pinned) == "# one"
        assert remote.check_mock.call_count == 2
        assert remote.clone_mock.call_count == 1

    def test_a_tag_moved_upstream_runs_its_new_commit_once_checked(self, store_root: Path, remote: _Remote) -> None:
        pinned = f"{FULL_ADDRESS}@v1.0.0"
        assert _run(pinned) == "# one"
        remote.commit("# one, again", tag="v1.0.0")
        assert _run(pinned) == "# one"

        _make_checks_due(store_root)

        assert _run(pinned) == "# one, again"
        assert len(_copies(store_root)) == 2

    def test_a_tag_known_to_have_moved_never_runs_its_old_commit(self, store_root: Path, remote: _Remote, mocker: MockerFixture) -> None:
        """The tag's new commit cannot be fetched, then its repository cannot be reached: the old commit answers neither load."""
        mocker.patch("pipelex.methods.fetch_on_miss.FAILED_FETCH_RETRY_SECONDS", 0)
        pinned = f"{FULL_ADDRESS}@v1.0.0"
        _run(pinned)
        remote.commit("# one, again", tag="v1.0.0", manifest=MANIFEST.replace("versioned-methods", "renamed-methods"))
        _make_checks_due(store_root)
        with pytest.raises(MethodDependencyFetchError, match="No package at address"):
            _run(pinned)

        remote.is_reachable = False
        with pytest.raises(MethodDependencyFetchError, match="could not reach the repository"):
            _run(pinned)

    def test_a_tag_deleted_upstream_is_refused(self, store_root: Path, remote: _Remote) -> None:
        pinned = f"{FULL_ADDRESS}@v1.0.0"
        _run(pinned)
        remote.delete_tag("v1.0.0")
        _make_checks_due(store_root)

        with pytest.raises(MethodDependencyFetchError, match="does not name a git tag"):
            _run(pinned)

    @pytest.mark.usefixtures("store_root")
    def test_a_branch_is_no_tag(self, remote: _Remote) -> None:
        with pytest.raises(MethodDependencyFetchError, match="branch names are not accepted"):
            _run(f"{FULL_ADDRESS}@main")
        remote.clone_mock.assert_not_called()

    def test_the_copy_held_answers_when_the_repository_cannot_be_reached(self, store_root: Path, remote: _Remote) -> None:
        """The tag's last commit is run, and its repository is not asked again by the next load; a tag never held is refused."""
        pinned = f"{FULL_ADDRESS}@v1.0.0"
        _run(pinned)
        _make_checks_due(store_root)
        remote.is_reachable = False

        assert [_run(pinned) for _load in range(3)] == ["# one"] * 3
        assert remote.check_mock.call_count == 2
        with pytest.raises(MethodDependencyFetchError, match="could not reach the repository"):
            _run(f"{FULL_ADDRESS}@v2.0.0")

    def test_only_the_check_of_a_copy_held_gives_up_early(self, store_root: Path, remote: _Remote) -> None:
        pinned = f"{FULL_ADDRESS}@v1.0.0"
        _run(pinned)
        _make_checks_due(store_root)
        _run(pinned)

        timeouts = [call.kwargs["timeout_seconds"] for call in remote.check_mock.call_args_list]
        assert timeouts == [LS_REMOTE_TIMEOUT_SECONDS, pytest.approx(TAG_CHECK_TIMEOUT_SECONDS, abs=1)]  # pyright: ignore[reportUnknownMemberType]
        assert TAG_CHECK_TIMEOUT_SECONDS < LS_REMOTE_TIMEOUT_SECONDS

    def test_a_check_that_fails_runs_what_another_load_learnt_meanwhile(self, store_root: Path, remote: _Remote) -> None:
        """While this load's check fails, another load finds that the tag moved: this one runs the new commit too, not the old one."""
        pinned = f"{FULL_ADDRESS}@v1.0.0"
        _run(pinned)
        moved_to = remote.commit("# one, again", tag="v1.0.0")
        _make_checks_due(store_root)
        found_by_the_other_load: list[str] = []

        def fail_after_another_load(*, ref: MethodRef, **_kwargs: object) -> str:
            if not found_by_the_other_load:
                found_by_the_other_load.append(moved_to)
                found_by_the_other_load.append(_run(pinned))
                msg = f"Timed out resolving method '{ref.ref_str}' against the remote repository"
                raise MethodFetchError(msg)
            return moved_to

        remote.check_mock.side_effect = fail_after_another_load

        assert _run(pinned) == "# one, again"
        assert found_by_the_other_load == [moved_to, "# one, again"]

    def test_a_check_that_fails_leaves_what_an_earlier_one_learns(self, store_root: Path, remote: _Remote) -> None:
        """This load asks first, another load's check fails, then this one hears that the tag moved: its answer is the one kept."""
        pinned = f"{FULL_ADDRESS}@v1.0.0"
        _run(pinned)
        remote.commit("# one, again", tag="v1.0.0")
        _make_checks_due(store_root)
        ran_by_the_other_load: list[str] = []

        def answer_after_another_check_failed(*, ref: MethodRef, **_kwargs: object) -> str | None:
            if ran_by_the_other_load:
                msg = f"Timed out resolving method '{ref.ref_str}' against the remote repository"
                raise MethodFetchError(msg)
            ran_by_the_other_load.append("")
            ran_by_the_other_load.append(_run(pinned))
            return remote.check(ref=ref)

        remote.check_mock.side_effect = answer_after_another_check_failed

        assert _run(pinned) == "# one, again"
        assert ran_by_the_other_load == ["", "# one"]
        assert _run(pinned) == "# one, again"

    def test_the_later_of_two_checks_decides_whichever_ends_first(self, store_root: Path, remote: _Remote) -> None:
        """This load asks before the tag is deleted and hears back after another load found it gone: its answer is not recorded."""
        pinned = f"{FULL_ADDRESS}@v1.0.0"
        first_commit = remote.check(ref=parse_method_ref(pinned))
        _run(pinned)
        _make_checks_due(store_root)
        found_by_the_other_load: list[None] = []

        def answer_after_another_load(**_kwargs: object) -> str | None:
            if found_by_the_other_load:
                return None
            found_by_the_other_load.append(None)
            with pytest.raises(MethodDependencyFetchError, match="does not name a git tag"):
                _run(pinned)
            return first_commit

        remote.check_mock.side_effect = answer_after_another_load

        assert _run(pinned) == "# one"
        forget_failed_fetches()
        with pytest.raises(MethodDependencyFetchError, match="does not name a git tag"):
            _run(pinned)

    @pytest.mark.parametrize(
        ("bound", "limit"),
        [("MAX_FETCHES_PER_LOAD", 1), ("LOAD_FETCH_SECONDS", 0)],
        ids=["as many checks as one load makes", "no time left to fetch"],
    )
    @pytest.mark.parametrize("is_off_the_load", [False, True], ids=["on the load's thread", "off the load's thread"])
    @pytest.mark.asyncio
    async def test_the_bounds_of_a_load_never_refuse_a_copy_held(
        self, store_root: Path, remote: _Remote, mocker: MockerFixture, bound: str, limit: int, is_off_the_load: bool
    ) -> None:
        """Every tag is due to be checked: the load checks what its bounds allow, and runs the copies held for the others."""
        references = [f"{FULL_ADDRESS}@v1.0.0", f"{FULL_ADDRESS}@v2.0.0"]
        for reference in references:
            _run(reference)
        checks_before = remote.check_mock.call_count
        _make_checks_due(store_root)
        mocker.patch(f"pipelex.methods.fetch_on_miss.{bound}", limit)

        def load() -> list[str]:
            load_fetches = LoadFetches(batch=frozenset(references))
            to_fetch = addresses_to_fetch(full_addresses=references, load_fetches=load_fetches)
            assert to_fetch.missing == []
            defer_fetches(full_addresses=to_fetch.to_check, extra_search_dirs=None, load_fetches=load_fetches)
            return [
                (resolve_address_based_method(full_address=reference, load_fetches=load_fetches).path / "scoring.mthds").read_text(encoding="utf-8")
                for reference in references
            ]

        assert (await fetching_off_the_load(load=lambda: run_method_load(load)) if is_off_the_load else load()) == ["# one", "# two"]
        assert remote.check_mock.call_count == checks_before + limit

    def test_a_load_that_gets_no_turn_to_fetch_runs_the_copy_held(self, store_root: Path, remote: _Remote, mocker: MockerFixture) -> None:
        pinned = f"{FULL_ADDRESS}@v1.0.0"
        _run(pinned)
        _make_checks_due(store_root)
        # The load has its whole fetch time left: checking a tag whose copy it holds never waits that long.
        mocker.patch("pipelex.methods.fetch_on_miss.TAG_CHECK_TIMEOUT_SECONDS", 0.05)
        busy_turns = FetchTurns(max_running=1)
        busy_turns.ask(caller_id=None)
        mocker.patch("pipelex.methods.fetch_on_miss._FETCH_TURNS", busy_turns)

        assert _run(pinned) == "# one"
        assert remote.check_mock.call_count == 1

    def test_a_repository_that_could_not_be_reached_leaves_the_copy_held_answering(self, store_root: Path, remote: _Remote) -> None:
        """Another package of the repository failed to be fetched at the same tag: the copy held still answers for its own."""
        pinned = f"{FULL_ADDRESS}@v1.0.0"
        _run(pinned)
        _make_checks_due(store_root)
        remote.is_reachable = False
        for name in ("ranking", "sorting"):
            with pytest.raises(MethodDependencyFetchError):
                resolve_address_based_method(full_address=f"{REPOSITORY_ADDRESS}/{name}@v1.0.0")

        assert remote.check_mock.call_count == 2, "the second package was answered with the repository's failure"
        assert _run(pinned) == "# one"

    def test_a_refused_check_runs_the_copy_held(self, store_root: Path, remote: _Remote) -> None:
        pinned = f"{FULL_ADDRESS}@v1.0.0"
        _run(pinned)
        _make_checks_due(store_root)
        work_policy_slot.install(policy=lambda request, /: WorkRefusal(reason=f"No {request.place} now.", advice="Try again later."))  # pyright: ignore[reportUnknownLambdaType]
        try:
            assert _run(pinned) == "# one"
            with pytest.raises(WorkRefusedError):
                _run(f"{FULL_ADDRESS}@v2.0.0")
        finally:
            work_policy_slot.reset()
        assert remote.check_mock.call_count == 1

    @pytest.mark.parametrize(("limit", "checks"), [(30, 1), (0.05, 0)], ids=["time left to ask", "no time left"])
    def test_the_wait_for_a_turn_to_fetch_is_part_of_the_time_to_check_a_tag(
        self, store_root: Path, remote: _Remote, mocker: MockerFixture, limit: float, checks: int
    ) -> None:
        pinned = f"{FULL_ADDRESS}@v1.0.0"
        _run(pinned)
        _make_checks_due(store_root)
        remote.check_mock.reset_mock()
        mocker.patch("pipelex.methods.fetch_on_miss.TAG_CHECK_TIMEOUT_SECONDS", limit)

        def wait_late(_turn: FetchTurn, *, timeout_seconds: float) -> bool:
            assert timeout_seconds <= limit
            time.sleep(0.1)
            return True

        mocker.patch.object(FetchTurn, "wait", wait_late)

        assert _run(pinned) == "# one"
        assert remote.check_mock.call_count == checks
        for call in remote.check_mock.call_args_list:
            assert call.kwargs["timeout_seconds"] <= limit - 0.1

    def test_a_tag_checked_while_the_load_waited_is_not_checked_again(self, store_root: Path, remote: _Remote, mocker: MockerFixture) -> None:
        """A load whose tag is due finds, once its turn to fetch has come, that another load checked it meanwhile."""
        pinned = f"{FULL_ADDRESS}@v1.0.0"
        _run(pinned)
        _make_checks_due(store_root)

        def wait_for_another_check(_turn: FetchTurn, **_kwargs: object) -> bool:
            for record_path in (store_root / ".references").iterdir():
                os.utime(record_path)
            return True

        mocker.patch.object(FetchTurn, "wait", wait_for_another_check)

        assert _run(pinned) == "# one"
        assert remote.check_mock.call_count == 1

    def test_a_copy_removed_during_its_check_is_fetched_again(self, store_root: Path, remote: _Remote) -> None:
        pinned = f"{FULL_ADDRESS}@v1.0.0"
        commit_sha = remote.check(ref=parse_method_ref(pinned))
        _run(pinned)
        _make_checks_due(store_root)

        def answer_after_the_copy_left(**_kwargs: object) -> str | None:
            shutil.rmtree(store_root / _copies(store_root)[0])
            return commit_sha

        remote.check_mock.side_effect = answer_after_the_copy_left

        assert _run(pinned) == "# one"
        assert remote.clone_mock.call_count == 2

    def test_with_fetching_disabled_only_what_is_held_runs(self, store_root: Path, remote: _Remote, mocker: MockerFixture) -> None:
        pinned = f"{FULL_ADDRESS}@v1.0.0"
        _run(pinned)
        _make_checks_due(store_root)
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=False)

        assert _run(pinned) == "# one"
        for missing in (FULL_ADDRESS, f"{FULL_ADDRESS}@v2.0.0"):
            with pytest.raises(MethodFetchDisabledError):
                _run(missing)
        assert remote.check_mock.call_count == 1

    def test_two_tags_of_one_commit_share_its_copy(self, store_root: Path, remote: _Remote) -> None:
        remote.tag("latest")
        assert _run() == "# main"
        latest = resolve_address_based_method(full_address=f"{FULL_ADDRESS}@latest")

        assert latest.provenance is not None
        assert latest.provenance.tag == "latest"
        assert len(_copies(store_root)) == 1
        assert remote.clone_mock.call_count == 1

    @pytest.mark.parametrize("suffix", ["", "@v1.0.0"], ids=["unpinned", "pinned"])
    @pytest.mark.parametrize("manifest", [MANIFEST, MANIFEST.replace(NAME_LINE, "")], ids=["named", "nameless"])
    def test_two_concurrent_fetches_of_one_copy_both_load_it(
        self, store_root: Path, tmp_path: Path, mocker: MockerFixture, suffix: str, manifest: str
    ) -> None:
        """Both loads miss and clone at once; the second to install finds the first's copy and uses it."""
        remote = _Remote(repo_dir=tmp_path / "concurrent-remote", mocker=mocker)
        remote.commit("# one", tag="v1.0.0", manifest=manifest)
        reference = (FULL_ADDRESS if manifest == MANIFEST else REPOSITORY_ADDRESS) + suffix
        both_cloned = threading.Barrier(2, timeout=30)

        def clone_together(*, ref: MethodRef, dest_dir: Path, refuse_structures: bool) -> FetchedMethodPackage:
            fetched = fetch_method_package(ref=ref, dest_dir=dest_dir, clone_url=remote.clone_url, refuse_structures=refuse_structures)
            both_cloned.wait()
            return fetched

        remote.clone_mock.side_effect = clone_together
        with ThreadPoolExecutor(max_workers=2) as loads:
            ran = list(loads.map(_run, [reference, reference]))

        assert ran == ["# one", "# one"]
        assert len(_copies(store_root)) == 1
        assert _run(reference) == "# one"
        assert remote.clone_mock.call_count == 2

    def test_a_fetch_that_fails_half_way_leaves_nothing_behind(self, store_root: Path, remote: _Remote, mocker: MockerFixture) -> None:
        """The copy into the store stops after its first file: nothing is found there, and the next fetch installs the package whole."""
        mocker.patch("pipelex.methods.fetch_on_miss.FAILED_FETCH_RETRY_SECONDS", 0)
        pinned = f"{FULL_ADDRESS}@v1.0.0"

        def copy_one_file(source: Path, destination: Path, **_kwargs: object) -> None:
            shutil.copy(source / "METHODS.toml", destination)
            msg = "No space left on device"
            raise OSError(msg)

        copy_mock = mocker.patch("pipelex.cli.installed_methods.shutil.copytree", side_effect=copy_one_file)
        with pytest.raises(Exception, match="No space left on device"):
            _run(pinned)
        assert list(store_root.iterdir()) == []

        mocker.stop(copy_mock)
        assert _run(pinned) == "# one"
        assert remote.clone_mock.call_count == 2

    def test_a_copy_the_bound_removed_is_fetched_again(self, store_root: Path, remote: _Remote, mocker: MockerFixture) -> None:
        """Each version is a copy the bound on the store counts: the least recently used leaves, its record with it."""
        mocker.patch("pipelex.methods.fetched_copies.MAX_KEPT_FETCHED_PACKAGES", 1)
        mocker.patch("pipelex.methods.fetched_copies.RECENT_USE_SECONDS", 0)
        assert _run(f"{FULL_ADDRESS}@v1.0.0") == "# one"
        assert _run(f"{FULL_ADDRESS}@v2.0.0") == "# two"

        assert len(_copies(store_root)) == 1
        assert len(list((store_root / ".references").iterdir())) == 1
        assert _run(f"{FULL_ADDRESS}@v1.0.0") == "# one"
        assert remote.clone_mock.call_count == 3

    def test_the_records_of_many_tags_are_bounded(self, store_root: Path, remote: _Remote, mocker: MockerFixture) -> None:
        """Tags of one commit share its copy, so the bound on the copies does not bound their records, which have their own."""
        mocker.patch("pipelex.methods.fetched_references.MAX_KEPT_FETCHED_PACKAGES", 1)
        tags = [f"tag-{tag_index}" for tag_index in range(6)]
        for tag in tags:
            remote.tag(tag)
            assert _run(f"{FULL_ADDRESS}@{tag}") == "# main"

        assert len(list((store_root / ".references").iterdir())) == 4
        assert remote.clone_mock.call_count == 1
        bound_references(store_root=store_root / "no-such-store")

    def test_an_unpinned_reference_keeps_its_first_copy_while_the_store_holds_it(
        self, store_root: Path, remote: _Remote, mocker: MockerFixture
    ) -> None:
        """More tags of its commit than the store records leave it its copy; once that copy is removed, no record of it stays."""
        mocker.patch("pipelex.methods.fetched_references.MAX_KEPT_FETCHED_PACKAGES", 1)
        assert _run() == "# main"
        for tag_index in range(6):
            remote.tag(f"tag-{tag_index}")
            assert _run(f"{FULL_ADDRESS}@tag-{tag_index}") == "# main"
        remote.commit("# main, later")

        assert _run() == "# main"
        assert remote.clone_mock.call_count == 1
        assert len(list((store_root / ".references").iterdir())) == 5

        mocker.patch("pipelex.methods.fetched_copies.MAX_KEPT_FETCHED_PACKAGES", 1)
        mocker.patch("pipelex.methods.fetched_copies.RECENT_USE_SECONDS", 0)
        assert _run(f"{FULL_ADDRESS}@v1.0.0") == "# one"
        assert len(list((store_root / ".references").iterdir())) == 1
        assert _run() == "# main, later"

    @pytest.mark.usefixtures("store_root")
    def test_the_persons_copy_answers_only_the_tag_it_is_at(self, tmp_path: Path, remote: _Remote) -> None:
        """An operator installed the package for this runtime: it answers its own version, and another tag is fetched beside it."""
        installed_dir = tmp_path / "global-methods" / "scoring"
        installed_dir.mkdir(parents=True)
        (installed_dir / "METHODS.toml").write_text(MANIFEST, encoding="utf-8")
        (installed_dir / "scoring.mthds").write_text("# operator", encoding="utf-8")

        assert _run() == "# operator"
        assert _run(f"{FULL_ADDRESS}@v0.1.0") == "# operator"
        remote.check_mock.assert_not_called()
        assert _run(f"{FULL_ADDRESS}@v2.0.0") == "# two"

    @pytest.mark.asyncio
    async def test_a_load_whose_fetches_run_off_its_thread_runs_each_tag(self, store_root: Path, remote: _Remote) -> None:
        """One load calls the package at two tags and unpinned: each is handed out as a fetch of its own, and checked again when due."""
        references = [f"{FULL_ADDRESS}@v1.0.0", f"{FULL_ADDRESS}@v2.0.0", FULL_ADDRESS]
        attempts: list[AddressesToFetch] = []

        def load() -> list[str]:
            load_fetches = LoadFetches(batch=frozenset(references))
            to_fetch = addresses_to_fetch(full_addresses=references, load_fetches=load_fetches)
            attempts.append(to_fetch)
            defer_fetches(full_addresses=[*to_fetch.missing, *to_fetch.to_check], extra_search_dirs=None, load_fetches=load_fetches)
            return [_run(reference) for reference in references]

        assert await fetching_off_the_load(load=lambda: run_method_load(load)) == ["# one", "# two", "# main"]
        _make_checks_due(store_root)
        assert await fetching_off_the_load(load=lambda: run_method_load(load)) == ["# one", "# two", "# main"]

        nothing = AddressesToFetch(missing=[], to_check=[])
        assert attempts == [
            AddressesToFetch(missing=references, to_check=[]),
            nothing,
            AddressesToFetch(missing=[], to_check=references[:2]),
            nothing,
        ]
        assert remote.clone_mock.call_count == 3
