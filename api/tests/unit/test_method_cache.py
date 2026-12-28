"""Unit tests for the SHA-keyed method clone cache, against real local git repositories.

Everything runs on-disk (`file://` remotes) — no network. Pins the cache's contract: the
reference is resolved to its commit SHA by `ls-remote` before any clone (tags-only for
`@<tag>`), a cached SHA is never re-cloned, a moved tag resolves to a new SHA and a fresh
clone (never cache by tag alone), the bounds evict oldest-first, never while a request — of
this process or of another one sharing the directory — reads the clone, and a clone larger
than the byte limit by itself is refused before it is installed.
"""

import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from pipelex.errors.problem import ProblemView
from pipelex.methods.exceptions import MethodFetchError, MethodPackageTooLargeError
from pipelex.methods.fetching import FetchedMethodPackage, fetch_method_package
from pipelex.methods.method_ref import MethodRef, parse_method_ref
from pipelex.methods.remote_commit import resolve_remote_commit_sha
from pipelex.system.caller_identity import CallerIdentity
from pipelex.system.work_policy import WorkPlace, WorkRefusal, WorkRequest, work_policy_slot
from pytest_mock import MockerFixture

from pipelex_api.exceptions import RunnerMisconfiguredError
from pipelex_api.method_cache import MethodCloneCache, get_method_clone_cache
from tests.unit._constants import STUB_METHOD_MANIFEST, VALID_MTHDS

_REF = parse_method_ref("github.com/pipelex/methods/documents@v0.1.0")
_BARE_REF = parse_method_ref("github.com/pipelex/methods/documents")
#: How long a test waits for a thread or a process to reach a point, which bounds a regression's run.
_JOIN_TIMEOUT_SECONDS = 60.0

# A request of another worker process: it reads a reference's package from the cache directory given, prints `reading`
# while it holds the package, waits for a line on its stdin, then reads the package's bundle and prints `read`.
_READER_SCRIPT = """
import sys
from pathlib import Path

from pipelex.methods.method_ref import parse_method_ref

from pipelex_api.method_cache import MethodCloneCache

cache_dir, clone_url, method_ref = sys.argv[1:4]
cache = MethodCloneCache(root_dir=Path(cache_dir))
with cache.pinned_package(ref=parse_method_ref(method_ref), clone_url=clone_url) as package:
    print("reading", flush=True)
    sys.stdin.readline()
    (package.package_dir / "documents.mthds").read_text(encoding="utf-8")
    print("read", flush=True)
"""


def _git(*args: str, cwd: Path) -> str:
    result = subprocess.run(  # noqa: S603 — fixed argv against the test's own tmp repo
        ["git", "-c", "user.email=test@example.com", "-c", "user.name=Test", "-c", "commit.gpgsign=false", *args],  # noqa: S607
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return result.stdout.strip()


@pytest.fixture
def origin(tmp_path: Path) -> tuple[str, Path]:
    """A local origin repository holding the stub package, tagged `v0.1.0`; returns (clone_url, repo_dir)."""
    repo = tmp_path / "origin"
    package_dir = repo / "methods" / "documents"
    package_dir.mkdir(parents=True)
    (package_dir / "METHODS.toml").write_text(STUB_METHOD_MANIFEST, encoding="utf-8")
    (package_dir / "documents.mthds").write_text(VALID_MTHDS, encoding="utf-8")
    _git("init", "-b", "main", cwd=repo)
    _git("add", "-A", cwd=repo)
    _git("commit", "-m", "seed package", cwd=repo)
    _git("tag", "-a", "v0.1.0", "-m", "first tag", cwd=repo)
    return f"file://{repo}", repo


def _tag_a_new_version(*, repo: Path, tag: str) -> MethodRef:
    """Commit a change to the origin's package and tag it; returns the reference naming that tag."""
    (repo / "methods" / "documents" / f"{tag}.mthds").write_text(VALID_MTHDS.replace('"smoke"', f'"{tag.replace(".", "_")}"'), encoding="utf-8")
    _git("add", "-A", cwd=repo)
    _git("commit", "-m", f"version {tag}", cwd=repo)
    _git("tag", "-a", tag, "-m", f"tag {tag}", cwd=repo)
    return parse_method_ref(f"github.com/pipelex/methods/documents@{tag}")


def _age(*, clone_dir: Path) -> None:
    """Make a cache entry visibly older than the ones installed next: mtime is the eviction order."""
    old = time.time() - 120
    os.utime(clone_dir, (old, old))


class _EvictingRequest:
    """A request, on a thread of its own, whose miss installs a clone and so runs the eviction."""

    def __init__(self, *, cache: MethodCloneCache, ref: MethodRef, clone_url: str) -> None:
        self.package: FetchedMethodPackage | None = None
        self._cache = cache
        self._ref = ref
        self._clone_url = clone_url
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self.thread.start()

    def _run(self) -> None:
        with self._cache.pinned_package(ref=self._ref, clone_url=self._clone_url) as package:
            self.package = package


class TestMethodCloneCache:
    def test_resolve_remote_commit_sha_for_tag_and_head(self, origin: tuple[str, Path]):
        clone_url, repo = origin
        head_sha = _git("rev-parse", "HEAD", cwd=repo)
        # An annotated tag resolves to its PEELED commit SHA — the same value `rev-parse HEAD`
        # reports inside a clone at that tag — not the tag object's own SHA.
        assert resolve_remote_commit_sha(ref=_REF, clone_url=clone_url) == head_sha
        # A bare reference resolves the default branch HEAD.
        assert resolve_remote_commit_sha(ref=_BARE_REF, clone_url=clone_url) == head_sha

    def test_branch_names_are_refused_as_tags(self, origin: tuple[str, Path]):
        clone_url, _ = origin
        branch_ref = parse_method_ref("github.com/pipelex/methods/documents@main")
        with pytest.raises(MethodFetchError, match="does not name a git tag") as exc_info:
            resolve_remote_commit_sha(ref=branch_ref, clone_url=clone_url)
        assert exc_info.value.resolve_error_code() == "method.not_found"
        # The caller reads which reference was refused, never the code's title alone.
        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.to_wire()["params"] == {"method_ref": branch_ref.ref_str}
        assert branch_ref.ref_str in problem.detail

    def test_a_cached_sha_is_never_recloned(self, origin: tuple[str, Path], tmp_path: Path, mocker: MockerFixture):
        clone_url, repo = origin
        head_sha = _git("rev-parse", "HEAD", cwd=repo)
        cache = MethodCloneCache(root_dir=tmp_path / "cache")
        fetch_spy = mocker.spy(cache, "_package_from_clone")
        clone_spy = mocker.patch("pipelex_api.method_cache.fetch_method_package", wraps=fetch_method_package)

        with cache.pinned_package(ref=_REF, clone_url=clone_url) as first:
            pass

        with cache.pinned_package(ref=_REF, clone_url=clone_url) as second:
            pass

        assert clone_spy.call_count == 1, "the second request must be served from the cache"
        assert fetch_spy.call_count == 2, "location + bounds re-run on every request"
        assert first.commit_sha == head_sha
        assert second.commit_sha == head_sha
        assert first.package_dir == second.package_dir
        assert first.clone_dir == second.clone_dir
        assert first.clone_dir.parent == tmp_path / "cache"
        assert first.clone_dir.name.startswith(f"{head_sha}-")
        # Provenance is the honest record: address, tag, and the resolved SHA.
        assert first.provenance.address == "github.com/pipelex/methods/documents"
        assert first.provenance.tag == "v0.1.0"

    def test_two_packages_of_a_commit_are_two_entries(self, origin: tuple[str, Path], tmp_path: Path):
        """A clone holds the files of the package it was fetched for, so another package of the commit is fetched on its own."""
        clone_url, repo = origin
        other_dir = repo / "methods" / "invoices"
        other_dir.mkdir()
        (other_dir / "METHODS.toml").write_text(STUB_METHOD_MANIFEST.replace('name = "documents"', 'name = "invoices"'), encoding="utf-8")
        (other_dir / "invoices.mthds").write_text(VALID_MTHDS, encoding="utf-8")
        _git("add", "-A", cwd=repo)
        _git("commit", "-m", "a second package", cwd=repo)
        cache = MethodCloneCache(root_dir=tmp_path / "cache")
        # An address is matched without regard to case, so it names the same entry however it is written.
        refs = [parse_method_ref(f"github.com/pipelex/methods/{name}") for name in ("documents", "invoices", "Documents")]

        packages: list[FetchedMethodPackage] = []
        for ref in refs:
            with cache.pinned_package(ref=ref, clone_url=clone_url) as package:
                packages.append(package)
                assert sorted(path.name for path in package.package_dir.iterdir()) == ["METHODS.toml", f"{package.package_dir.name}.mthds"]

        documents, invoices, documents_again = packages
        assert documents.commit_sha == invoices.commit_sha
        assert documents.clone_dir != invoices.clone_dir
        assert documents_again.clone_dir == documents.clone_dir

    def test_a_clone_past_the_cache_limit_is_stopped_before_its_package_is_written(
        self, origin: tuple[str, Path], tmp_path: Path, mocker: MockerFixture
    ):
        clone_url, repo = origin
        # A repository that ignores the filter sends every file with the clone, this one included.
        (repo / "large.bin").write_bytes(os.urandom(256 * 1024))
        _git("add", "-A", cwd=repo)
        _git("commit", "-m", "a large file", cwd=repo)
        mocker.patch("pipelex_api.method_cache.MAX_METHOD_CACHE_TOTAL_BYTES", 64 * 1024)
        write_manifests = mocker.patch("pipelex.methods.fetching._write_manifests")
        cache = MethodCloneCache(root_dir=tmp_path / "cache")

        with pytest.raises(MethodPackageTooLargeError, match="65536-byte limit"), cache.pinned_package(ref=_BARE_REF, clone_url=clone_url):
            pass

        write_manifests.assert_not_called()

    def test_the_policy_is_told_whom_a_missing_package_is_fetched_for(self, origin: tuple[str, Path], tmp_path: Path):
        clone_url, _ = origin
        caller_identity = CallerIdentity(user_id="user_42", extras={"organization": "org_acme"})
        asked: list[WorkRequest] = []

        def policy(request: WorkRequest, /) -> WorkRefusal | None:
            asked.append(request)
            return None

        cache = MethodCloneCache(root_dir=tmp_path / "cache")
        work_policy_slot.install(policy=policy)
        try:
            with cache.pinned_package(ref=_REF, clone_url=clone_url, caller_identity=caller_identity):
                pass
            asked_for_the_fetch = list(asked)
            with cache.pinned_package(ref=_REF, clone_url=clone_url, caller_identity=caller_identity):
                pass
        finally:
            work_policy_slot.reset()

        assert {request.place for request in asked} == {WorkPlace.METHOD_REPOSITORY_CLONE, WorkPlace.METHOD_PACKAGE_FETCH}
        assert all(request.caller_identity == caller_identity for request in asked)
        assert asked == asked_for_the_fetch, "a package served from the cache costs no fetch to ask about"

    def test_a_moved_tag_resolves_to_a_fresh_clone(self, origin: tuple[str, Path], tmp_path: Path):
        clone_url, repo = origin
        cache = MethodCloneCache(root_dir=tmp_path / "cache")
        with cache.pinned_package(ref=_REF, clone_url=clone_url) as first:
            pass

        # Move the tag: a new commit, and v0.1.0 forced onto it. Never cache by tag alone —
        # the same reference must now fetch the NEW commit.
        (repo / "methods" / "documents" / "extra.mthds").write_text(VALID_MTHDS.replace('"smoke"', '"extra"'), encoding="utf-8")
        _git("add", "-A", cwd=repo)
        _git("commit", "-m", "move the tag", cwd=repo)
        _git("tag", "-f", "-a", "v0.1.0", "-m", "moved tag", cwd=repo)

        with cache.pinned_package(ref=_REF, clone_url=clone_url) as second:
            pass
        assert second.commit_sha != first.commit_sha
        assert first.clone_dir.is_dir()
        assert second.clone_dir.is_dir()

    def test_age_bound_evicts_stale_entries(self, origin: tuple[str, Path], tmp_path: Path, mocker: MockerFixture):
        clone_url, repo = origin
        mocker.patch("pipelex_api.method_cache.MAX_METHOD_CACHE_AGE_SECONDS", 3600)
        cache = MethodCloneCache(root_dir=tmp_path / "cache")
        with cache.pinned_package(ref=_REF, clone_url=clone_url) as first:
            pass
        stale = time.time() - 7200
        os.utime(first.clone_dir, (stale, stale))

        second_ref = _tag_a_new_version(repo=repo, tag="v0.2.0")
        with cache.pinned_package(ref=second_ref, clone_url=clone_url) as second:
            pass

        assert not first.clone_dir.exists(), "an entry unused past the age bound is evicted"
        assert second.clone_dir.is_dir()

    def test_an_eviction_spares_a_clone_a_request_is_reading(self, origin: tuple[str, Path], tmp_path: Path, mocker: MockerFixture):
        """A concurrent request's miss installs at once but spares the clone being read, which the bounds evict once it is released."""
        clone_url, repo = origin
        mocker.patch("pipelex_api.method_cache.MAX_METHOD_CACHE_CLONES", 1)
        cache = MethodCloneCache(root_dir=tmp_path / "cache")
        second_ref = _tag_a_new_version(repo=repo, tag="v0.2.0")
        evicting = _EvictingRequest(cache=cache, ref=second_ref, clone_url=clone_url)

        with cache.pinned_package(ref=_REF, clone_url=clone_url) as first:
            _age(clone_dir=first.clone_dir)
            evicting.start()
            evicting.thread.join(timeout=_JOIN_TIMEOUT_SECONDS)
            assert not evicting.thread.is_alive(), "the second request installs without waiting for the first to finish reading"
            assert first.clone_dir.is_dir(), "a clone a request is reading is never evicted"
            assert (first.package_dir / "documents.mthds").read_text(encoding="utf-8") == VALID_MTHDS

        assert not first.clone_dir.exists(), "once nothing reads a clone, the bounds evict it"
        assert evicting.package is not None
        assert evicting.package.clone_dir.is_dir()

    def test_a_request_does_not_wait_on_another_requests_reads(self, origin: tuple[str, Path], tmp_path: Path):
        """A cache hit is served while another request is still reading a different package out of the cache."""
        clone_url, repo = origin
        cache = MethodCloneCache(root_dir=tmp_path / "cache")
        second_ref = _tag_a_new_version(repo=repo, tag="v0.2.0")
        with cache.pinned_package(ref=second_ref, clone_url=clone_url):
            pass
        served = threading.Event()

        def _read_the_second_package() -> None:
            with cache.pinned_package(ref=second_ref, clone_url=clone_url) as package:
                (package.package_dir / "documents.mthds").read_text(encoding="utf-8")
                served.set()

        with cache.pinned_package(ref=_REF, clone_url=clone_url):
            other_request = threading.Thread(target=_read_the_second_package, daemon=True)
            other_request.start()
            assert served.wait(timeout=_JOIN_TIMEOUT_SECONDS), "a request waited on another request's reads"
        other_request.join(timeout=_JOIN_TIMEOUT_SECONDS)

    def test_a_pin_whose_holder_ended_does_not_keep_its_clone(self, origin: tuple[str, Path], tmp_path: Path, mocker: MockerFixture):
        """A pin left by a process that ended without releasing it is free, so the bounds evict its clone."""
        clone_url, repo = origin
        mocker.patch("pipelex_api.method_cache.MAX_METHOD_CACHE_CLONES", 1)
        cache_dir = tmp_path / "cache"
        cache = MethodCloneCache(root_dir=cache_dir)
        with cache.pinned_package(ref=_REF, clone_url=clone_url) as first:
            pass
        _age(clone_dir=first.clone_dir)
        (cache_dir / ".pins").mkdir(exist_ok=True)
        (cache_dir / ".pins" / f"{first.clone_dir.name}.left-behind.pin").touch()

        with cache.pinned_package(ref=_tag_a_new_version(repo=repo, tag="v0.2.0"), clone_url=clone_url):
            pass

        assert not first.clone_dir.exists()
        assert list((cache_dir / ".pins").iterdir()) == []

    def test_an_eviction_spares_a_clone_another_process_is_reading(self, origin: tuple[str, Path], tmp_path: Path, mocker: MockerFixture):
        """Worker processes sharing the cache directory never evict a clone one of them is reading."""
        clone_url, repo = origin
        mocker.patch("pipelex_api.method_cache.MAX_METHOD_CACHE_CLONES", 1)
        cache_dir = tmp_path / "cache"
        cache = MethodCloneCache(root_dir=cache_dir)
        with cache.pinned_package(ref=_REF, clone_url=clone_url) as first:
            pass
        _age(clone_dir=first.clone_dir)
        second_ref = _tag_a_new_version(repo=repo, tag="v0.2.0")
        evicting = _EvictingRequest(cache=cache, ref=second_ref, clone_url=clone_url)

        reader = subprocess.Popen(  # noqa: S603 — this interpreter, running the test's own script
            [sys.executable, "-c", _READER_SCRIPT, str(cache_dir), clone_url, _REF.ref_str],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert reader.stdout is not None
            assert reader.stdin is not None
            assert reader.stdout.readline().strip() == "reading", "the reader process never started reading"
            evicting.start()
            evicting.thread.join(timeout=_JOIN_TIMEOUT_SECONDS)
            assert not evicting.thread.is_alive(), "this process installs without waiting for the other process to finish reading"
            assert first.clone_dir.is_dir(), "a clone another process is reading is never evicted"
            stdout, stderr = reader.communicate(input="done\n", timeout=_JOIN_TIMEOUT_SECONDS)
        finally:
            if reader.poll() is None:
                reader.kill()
        assert reader.returncode == 0, stderr
        assert stdout.strip() == "read"
        # The reader process runs under the default bounds, so its release evicts nothing: this process's next eviction does.
        cache.enforce_bounds()
        assert not first.clone_dir.exists(), "once nothing reads a clone, the bounds evict it"

    def test_a_clone_over_the_cache_limit_is_refused_with_its_size_and_the_limit(
        self, origin: tuple[str, Path], tmp_path: Path, mocker: MockerFixture
    ):
        clone_url, _ = origin
        limit = 1024
        mocker.patch("pipelex_api.method_cache.MAX_METHOD_CACHE_TOTAL_BYTES", limit)
        cache_dir = tmp_path / "cache"
        cache = MethodCloneCache(root_dir=cache_dir)

        with pytest.raises(MethodPackageTooLargeError) as exc_info, cache.pinned_package(ref=_REF, clone_url=clone_url):
            pass

        error = exc_info.value
        assert error.resolve_error_code() == "method.package_invalid"
        problem = error.to_problem(view=ProblemView.CALLER)
        assert problem.to_wire()["params"] == {"reason": "repository_too_large", "limit": limit}
        size_match = re.search(r"takes (\d+) bytes", str(error))
        assert size_match is not None, str(error)
        assert int(size_match.group(1)) > limit
        assert f"{limit}-byte limit" in str(error)
        # Nothing of the refused clone stays on disk: no cache entry, and no staging copy.
        assert [entry.name for entry in cache_dir.iterdir() if not entry.name.startswith(".")] == []
        assert list((cache_dir / ".staging").iterdir()) == []

    def test_an_entry_alone_over_the_byte_limit_is_not_kept(self, tmp_path: Path, mocker: MockerFixture):
        """The bounds keep no entry for being the newest: one over the byte limit by itself goes."""
        mocker.patch("pipelex_api.method_cache.MAX_METHOD_CACHE_TOTAL_BYTES", 1024)
        cache_dir = tmp_path / "cache"
        oversized = cache_dir / ("a" * 40)
        oversized.mkdir(parents=True)
        (oversized / "content.bin").write_bytes(b"x" * 2048)
        within = cache_dir / ("b" * 40)
        within.mkdir()
        (within / "content.bin").write_bytes(b"x" * 512)
        _age(clone_dir=within)

        MethodCloneCache(root_dir=cache_dir).enforce_bounds()

        assert not oversized.exists(), "an entry over the byte limit by itself is never kept, newest or not"
        assert within.is_dir(), "an entry within the limits stays"

    def test_the_process_applies_its_bounds_to_the_entries_it_finds(self, tmp_path: Path, mocker: MockerFixture):
        """Entries an earlier process left under other bounds are held to this process's bounds on its first use of the cache."""
        mocker.patch("pipelex_api.method_cache.MAX_METHOD_CACHE_TOTAL_BYTES", 1024)
        cache_dir = tmp_path / "cache"
        oversized = cache_dir / ("a" * 40)
        oversized.mkdir(parents=True)
        (oversized / "content.bin").write_bytes(b"x" * 2048)
        mocker.patch.dict(os.environ, {"METHOD_CACHE_DIR": str(cache_dir)})

        get_method_clone_cache.cache_clear()
        try:
            get_method_clone_cache()
        finally:
            get_method_clone_cache.cache_clear()

        assert not oversized.exists()

    @pytest.mark.skipif(sys.platform == "win32", reason="Windows keeps a temp dir per user, so the default root is not checked")
    def test_the_default_root_is_created_private_to_the_servers_user(self, tmp_path: Path, mocker: MockerFixture):
        mocker.patch("pipelex_api.method_cache.get_optional_env", return_value=None)
        mocker.patch("pipelex_api.method_cache.tempfile.gettempdir", return_value=str(tmp_path))

        get_method_clone_cache.cache_clear()
        try:
            get_method_clone_cache()
        finally:
            get_method_clone_cache.cache_clear()

        assert (tmp_path / "pipelex-api-method-cache").stat().st_mode & 0o077 == 0

    @pytest.mark.skipif(sys.platform == "win32", reason="Windows keeps a temp dir per user, so the default root is not checked")
    def test_a_default_root_others_could_only_read_is_closed_to_them(self, tmp_path: Path, mocker: MockerFixture):
        """A default root an earlier release left readable by others is kept, its mode closed to them."""
        mocker.patch("pipelex_api.method_cache.get_optional_env", return_value=None)
        mocker.patch("pipelex_api.method_cache.tempfile.gettempdir", return_value=str(tmp_path))
        default_root = tmp_path / "pipelex-api-method-cache"
        default_root.mkdir()
        default_root.chmod(0o755)

        get_method_clone_cache.cache_clear()
        try:
            get_method_clone_cache()
        finally:
            get_method_clone_cache.cache_clear()

        assert default_root.stat().st_mode & 0o777 == 0o700

    @pytest.mark.skipif(sys.platform == "win32", reason="Windows keeps a temp dir per user, so the default root is not checked")
    @pytest.mark.parametrize("taken_how", ["writable by others", "a link", "a link to nothing", "a file", "another user's"])
    def test_a_default_root_another_user_could_write_is_refused(self, tmp_path: Path, mocker: MockerFixture, taken_how: str):
        """A default root someone else took first is not used: the refusal names the setting that names a private directory."""
        mocker.patch("pipelex_api.method_cache.get_optional_env", return_value=None)
        mocker.patch("pipelex_api.method_cache.tempfile.gettempdir", return_value=str(tmp_path))
        default_root = tmp_path / "pipelex-api-method-cache"
        match taken_how:
            case "writable by others":
                default_root.mkdir()
                default_root.chmod(0o777)
            case "a link":
                (tmp_path / "elsewhere").mkdir(mode=0o700)
                default_root.symlink_to(tmp_path / "elsewhere")
            case "a link to nothing":
                default_root.symlink_to(tmp_path / "nothing")
            case "a file":
                default_root.write_text("", encoding="utf-8")
            case _:
                default_root.mkdir(mode=0o700)
                mocker.patch("pipelex_api.method_cache.os.getuid", return_value=os.getuid() + 1)

        get_method_clone_cache.cache_clear()
        try:
            with pytest.raises(RunnerMisconfiguredError) as exc_info:
                get_method_clone_cache()
        finally:
            get_method_clone_cache.cache_clear()

        assert exc_info.value.component == "METHOD_CACHE_DIR"
        assert not (tmp_path / "elsewhere" / ".lock").exists(), "nothing is written through a default root another user could write"
        assert not default_root.is_dir() or not (default_root / ".lock").exists()

    def test_the_git_configuration_of_the_server_user_does_not_reach_the_fetch(self, origin: tuple[str, Path], tmp_path: Path, mocker: MockerFixture):
        """A global git configuration rewriting the repository's URL elsewhere, and prompts turned on, leave the fetch as it is."""
        clone_url, _ = origin
        user_config = tmp_path / "user.gitconfig"
        user_config.write_text(f'[url "file://{tmp_path}/elsewhere/"]\n\tinsteadOf = {clone_url}\n', encoding="utf-8")
        mocker.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(user_config), "GIT_TERMINAL_PROMPT": "1"})
        run_spy = mocker.spy(subprocess, "run")

        commit_sha = resolve_remote_commit_sha(ref=_REF, clone_url=clone_url)

        assert len(commit_sha) == 40
        environment = run_spy.call_args.kwargs["env"]
        assert environment["GIT_CONFIG_GLOBAL"] == os.devnull
        assert environment["GIT_CONFIG_NOSYSTEM"] == "1"
        assert environment["GIT_TERMINAL_PROMPT"] == "0"

    def test_nonexistent_repository_is_a_fetch_error(self, tmp_path: Path):
        with pytest.raises(MethodFetchError, match="could not reach the repository") as exc_info:
            resolve_remote_commit_sha(ref=_BARE_REF, clone_url=f"file://{tmp_path}/no-such-repo")
        # One exit status of `git ls-remote` covers a missing repository and an unreachable host, so the
        # code is the transient one until the fetch tells them apart.
        assert exc_info.value.resolve_error_code() == "method.fetch_failed"
        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.to_wire()["params"] == {"method_ref": _BARE_REF.ref_str}
        assert _BARE_REF.ref_str in problem.detail
