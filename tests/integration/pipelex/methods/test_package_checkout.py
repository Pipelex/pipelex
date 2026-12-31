"""What a fetch brings from a repository, against real local git repositories: the package's own files and no other.

The remotes are `file://` ones, with no network. One that allows the filter leaves the files' contents out of the clone, as
GitHub does; one that does not sends them all, and the fetch still writes out the package alone.
"""

from __future__ import annotations

import random
from typing import TYPE_CHECKING

import pytest

from pipelex.methods.exceptions import MethodFetchError, MethodPackageNotFoundError, MethodPackageSymlinkError, MethodPackageTooLargeError
from pipelex.methods.fetching import fetch_method_package
from pipelex.methods.method_ref import parse_method_ref
from pipelex.methods.repository_clone import RepositoryClone
from pipelex.system.caller_identity import CallerIdentity, scoped_caller_identity
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.work_policy import WorkMeasure, WorkPlace, WorkRefusal, WorkRequest, work_policy_slot
from tests.helpers.method_repositories import commit_directory, run_git

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

    from pytest_mock import MockerFixture

    from pipelex.methods.fetching import FetchedMethodPackage

ADDRESS = "github.com/pipelex-tests/checkout"
CALLER = CallerIdentity(user_id="caller-1", extras={"organization": "org-1"})
OTHER_FILE_BYTES = 3 * 1024 * 1024


def _manifest(*, name: str) -> str:
    return f'[package]\nname = "{name}"\naddress = "{ADDRESS}"\nversion = "0.1.0"\ndescription = "A test package."\n'


def _write(path: Path, content: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode() if isinstance(content, str) else content)


def _files(directory: Path) -> set[str]:
    return {
        path.relative_to(directory).as_posix() for path in directory.rglob("*") if path.is_file() and ".git" not in path.relative_to(directory).parts
    }


def _stored_bytes(clone_dir: Path) -> int:
    return sum(path.stat().st_size for path in (clone_dir / ".git" / "objects").rglob("*") if path.is_file())


@pytest.fixture(name="remote")
def remote_fixture(tmp_path: Path) -> Path:
    """A repository of two packages and a large file that belongs to neither."""
    remote = tmp_path / "remote"
    _write(remote / "methods" / "scoring" / "METHODS.toml", _manifest(name="scoring"))
    _write(remote / "methods" / "scoring" / "scoring.mthds", "# scoring")
    _write(remote / "methods" / "scoring" / "templates" / "page.html", "<h1>Score</h1>")
    _write(remote / "methods" / "ranking" / "METHODS.toml", _manifest(name="ranking"))
    _write(remote / "methods" / "ranking" / "ranking.mthds", "# ranking")
    _write(remote / "assets" / "video.bin", random.Random(7).randbytes(OTHER_FILE_BYTES))
    commit_directory(remote, tag="v0.1.0")
    return remote


@pytest.fixture(name="asked")
def asked_fixture() -> Generator[list[WorkRequest], None, None]:
    """The questions a policy that lets everything pass is asked."""
    asked: list[WorkRequest] = []

    def policy(request: WorkRequest, /) -> WorkRefusal | None:
        asked.append(request)
        return None

    work_policy_slot.install(policy=policy)
    yield asked
    work_policy_slot.reset()


def _fetch(
    remote: Path, *, dest_dir: Path, address: str = f"{ADDRESS}/scoring", caller_identity: CallerIdentity | None = None
) -> FetchedMethodPackage:
    return fetch_method_package(ref=parse_method_ref(address), dest_dir=dest_dir, clone_url=f"file://{remote}", caller_identity=caller_identity)


class TestPackageCheckout:
    @pytest.mark.parametrize(
        ("tag", "allows_filter"),
        [
            pytest.param("", True, id="default branch"),
            pytest.param("@v0.1.0", True, id="tag"),
            pytest.param("", False, id="a repository ignoring the filter"),
        ],
    )
    def test_a_fetch_writes_the_package_alone(self, remote: Path, tmp_path: Path, tag: str, allows_filter: bool) -> None:
        """A repository that ignores the filter sends its other files too, and the package alone is still written."""
        run_git("config", "uploadpack.allowFilter", str(allows_filter).lower(), repo_dir=remote)
        clone_dir = tmp_path / "clone"

        fetched = _fetch(remote, dest_dir=clone_dir, address=f"{ADDRESS}/scoring{tag}")

        assert _files(fetched.package_dir) == {"METHODS.toml", "scoring.mthds", "templates/page.html"}
        assert (fetched.package_dir / "templates" / "page.html").read_text(encoding="utf-8") == "<h1>Score</h1>"
        assert _files(clone_dir) == {f"methods/scoring/{path}" for path in _files(fetched.package_dir)}
        assert not (clone_dir / "assets").exists()
        if allows_filter:
            assert _stored_bytes(clone_dir) < OTHER_FILE_BYTES // 10
        else:
            assert _stored_bytes(clone_dir) >= OTHER_FILE_BYTES

    def test_a_package_at_the_root_brings_the_whole_repository(self, tmp_path: Path) -> None:
        remote = tmp_path / "remote"
        _write(remote / "METHODS.toml", _manifest(name="whole"))
        _write(remote / "whole.mthds", "# whole")
        # A package it ships: its manifest is read to locate the package, and written with the rest.
        _write(remote / ".mthds" / "methods" / "inner" / "METHODS.toml", _manifest(name="inner"))
        commit_directory(remote)

        fetched = _fetch(remote, dest_dir=tmp_path / "clone", address=ADDRESS)

        assert fetched.package_dir == tmp_path / "clone"
        assert _files(fetched.package_dir) == {"METHODS.toml", "whole.mthds", ".mthds/methods/inner/METHODS.toml"}

    def test_a_directory_name_git_could_read_as_a_pattern_is_taken_as_written(self, tmp_path: Path) -> None:
        remote = tmp_path / "remote"
        _write(remote / "met[h]ods" / "*" / "METHODS.toml", _manifest(name="scoring"))
        _write(remote / "met[h]ods" / "*" / "scoring.mthds", "# scoring")
        _write(remote / "methods" / "other" / "other.mthds", "# other")
        commit_directory(remote)

        fetched = _fetch(remote, dest_dir=tmp_path / "clone")

        assert _files(tmp_path / "clone") == {"met[h]ods/*/METHODS.toml", "met[h]ods/*/scoring.mthds"}
        assert fetched.package_dir == tmp_path / "clone" / "met[h]ods" / "*"

    def test_a_package_of_too_many_files_is_refused_before_any_is_downloaded(
        self, remote: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("pipelex.methods.fetching.MAX_FETCHED_PACKAGE_FILES", 2)
        clone_dir = tmp_path / "clone"

        with pytest.raises(MethodPackageTooLargeError, match="2 files"):
            _fetch(remote, dest_dir=clone_dir)

        assert _files(clone_dir) == set()

    @pytest.mark.parametrize("is_compressible", [True, False])
    def test_a_package_of_too_many_bytes_is_refused_before_any_is_written(
        self, remote: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_compressible: bool
    ) -> None:
        monkeypatch.setattr("pipelex.methods.fetching.MAX_FETCHED_PACKAGE_TOTAL_BYTES", 64 * 1024)
        _write(
            remote / "methods" / "scoring" / "large.bin", bytes(OTHER_FILE_BYTES) if is_compressible else random.Random(8).randbytes(OTHER_FILE_BYTES)
        )
        commit_directory(remote)
        clone_dir = tmp_path / "clone"

        with pytest.raises(MethodPackageTooLargeError, match="65536 bytes"):
            _fetch(remote, dest_dir=clone_dir)

        assert _files(clone_dir) == set()

    def test_the_files_are_written_as_the_commit_stores_them(self, remote: Path, tmp_path: Path, asked: list[WorkRequest]) -> None:
        """A `.gitattributes` asking for other line endings, another encoding or git's own text changes no byte written."""
        text = "# $Id$\n" * 100
        _write(remote / "methods" / "scoring" / "notes.txt", text)
        _write(remote / "methods" / "scoring" / "wide.txt", text)
        commit_directory(remote)
        # Committed apart, so git stores the files above as they are.
        _write(remote / "methods" / "scoring" / ".gitattributes", "* text eol=crlf ident\nwide.txt working-tree-encoding=UTF-32\n")
        run_git("add", "methods/scoring/.gitattributes", repo_dir=remote)
        run_git("commit", "--quiet", "-m", "attributes", repo_dir=remote)

        fetched = _fetch(remote, dest_dir=tmp_path / "clone")

        assert (fetched.package_dir / "notes.txt").read_bytes() == text.encode()
        assert (fetched.package_dir / "wide.txt").read_bytes() == text.encode()
        written_bytes = sum((fetched.package_dir / path).stat().st_size for path in _files(fetched.package_dir))
        assert [request.amounts.get(WorkMeasure.BYTES) for request in asked if request.place == WorkPlace.METHOD_PACKAGE_FETCH] == [
            None,
            written_bytes,
        ]

    def test_a_submodule_of_the_package_leaves_no_directory(self, remote: Path, tmp_path: Path) -> None:
        commit_sha = run_git("rev-parse", "HEAD", repo_dir=remote)
        run_git("update-index", "--add", "--cacheinfo", f"160000,{commit_sha},methods/scoring/module", repo_dir=remote)
        run_git("commit", "--quiet", "-m", "a submodule", repo_dir=remote)

        fetched = _fetch(remote, dest_dir=tmp_path / "clone")

        assert {path.name for path in fetched.package_dir.iterdir()} == {"METHODS.toml", "scoring.mthds", "templates"}

    def test_a_manifest_whose_download_is_stopped_is_skipped_and_the_others_read(self, remote: Path, tmp_path: Path, mocker: MockerFixture) -> None:
        """A download weighing more than manifests can is stopped: the large one is found, left out and named."""
        _write(remote / "methods" / "large" / "METHODS.toml", random.Random(9).randbytes(OTHER_FILE_BYTES))
        commit_directory(remote)
        large_sha = run_git("rev-parse", "HEAD:methods/large/METHODS.toml", repo_dir=remote)
        bring_contents = RepositoryClone.bring_contents
        brought: list[list[str]] = []

        def stop_the_large_one(repository: RepositoryClone, *, object_shas: list[str], task: str, max_received_bytes: int) -> bool:
            assert max_received_bytes < OTHER_FILE_BYTES
            if large_sha in object_shas:
                return False
            brought.append(object_shas)
            return bring_contents(repository, object_shas=object_shas, task=task, max_received_bytes=max_received_bytes)

        mocker.patch.object(RepositoryClone, "bring_contents", autospec=True, side_effect=stop_the_large_one)

        with pytest.raises(MethodPackageNotFoundError) as exc_info:
            _fetch(remote, dest_dir=tmp_path / "clone", address=f"{ADDRESS}/absent")

        message = str(exc_info.value)
        assert f"Packages it contains: {ADDRESS}/ranking, {ADDRESS}/scoring." in message
        assert "methods/large/METHODS.toml: exceeds the manifest size ceiling" in message
        assert sum(len(object_shas) for object_shas in brought) == 2

    def test_a_file_whose_name_only_ends_like_a_manifest_is_no_manifest(self, remote: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("pipelex.methods.package_locator.MAX_SCANNED_MANIFESTS", 2)
        for name in ("a\tMETHODS.toml", "MY_METHODS.toml"):
            _write(remote / name, "not a manifest")
        commit_directory(remote)

        assert _fetch(remote, dest_dir=tmp_path / "clone").full_address == f"{ADDRESS}/scoring"

    def test_a_link_in_the_package_is_refused_by_its_path(self, remote: Path, tmp_path: Path) -> None:
        (remote / "methods" / "scoring" / "linked.mthds").symlink_to("scoring.mthds")
        commit_directory(remote)

        with pytest.raises(MethodPackageSymlinkError, match=r"'linked\.mthds'"):
            _fetch(remote, dest_dir=tmp_path / "clone")

    def test_a_miss_names_the_manifests_it_skipped_and_why(self, remote: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        for module in ("fetching", "package_locator"):
            monkeypatch.setattr(f"pipelex.methods.{module}.MAX_MANIFEST_FILE_BYTES", 1024)
        _write(remote / "large" / "METHODS.toml", "# " + "x" * 4096)
        _write(remote / "broken" / "METHODS.toml", "not [valid toml")
        _write(remote / "folder" / "METHODS.toml" / "notes.txt", "a folder of that name")
        (remote / "linked").mkdir()
        (remote / "linked" / "METHODS.toml").symlink_to("../methods/scoring/METHODS.toml")
        commit_directory(remote)

        with pytest.raises(MethodPackageNotFoundError) as exc_info:
            _fetch(remote, dest_dir=tmp_path / "clone", address=f"{ADDRESS}/absent")

        message = str(exc_info.value)
        assert f"Packages it contains: {ADDRESS}/ranking, {ADDRESS}/scoring." in message
        assert "large/METHODS.toml: exceeds the manifest size ceiling of 1024 bytes" in message
        assert "broken/METHODS.toml: " in message
        assert "folder/METHODS.toml: is not a regular file" in message
        assert "linked/METHODS.toml: is a symlink" in message

    def test_a_path_leaving_the_clone_is_refused(self, remote: Path, tmp_path: Path) -> None:
        """A tree git itself never writes, put together by hand: a checkout refuses its path, and so does the fetch."""
        blob_sha = run_git("rev-parse", "HEAD:methods/scoring/METHODS.toml", repo_dir=remote)
        inner_path = tmp_path / "inner-tree"
        inner_path.write_bytes(b"100644 METHODS.toml\0" + bytes.fromhex(blob_sha))
        inner_sha = run_git("hash-object", "-w", "-t", "tree", "--literally", str(inner_path), repo_dir=remote)
        outer_path = tmp_path / "outer-tree"
        outer_path.write_bytes(b"40000 ..\0" + bytes.fromhex(inner_sha))
        outer_sha = run_git("hash-object", "-w", "-t", "tree", "--literally", str(outer_path), repo_dir=remote)
        commit_sha = run_git("commit-tree", outer_sha, "-m", "by hand", repo_dir=remote)
        run_git("update-ref", "refs/heads/main", commit_sha, repo_dir=remote)

        with pytest.raises(MethodFetchError, match="no checkout can write"):
            _fetch(remote, dest_dir=tmp_path / "clone")

        assert not (tmp_path / "METHODS.toml").exists()


class TestPackageFetchWorkPolicy:
    def test_the_policy_is_told_the_clone_then_the_package_and_for_whom(self, remote: Path, tmp_path: Path, asked: list[WorkRequest]) -> None:
        fetched = _fetch(remote, dest_dir=tmp_path / "clone", caller_identity=CALLER)

        package_bytes = sum((fetched.package_dir / path).stat().st_size for path in _files(fetched.package_dir))
        assert [dict(request.amounts) for request in asked if request.place == WorkPlace.METHOD_PACKAGE_FETCH] == [
            {WorkMeasure.ITEMS: 3},
            {WorkMeasure.BYTES: package_bytes, WorkMeasure.ITEMS: 3},
        ]
        clone_amounts = [request.amounts[WorkMeasure.BYTES] for request in asked if request.place == WorkPlace.METHOD_REPOSITORY_CLONE]
        assert clone_amounts == sorted(clone_amounts)
        assert clone_amounts[-1] == _stored_bytes(tmp_path / "clone")
        assert {request.caller_identity.user_id if request.caller_identity else None for request in asked} == {CALLER.user_id}

    def test_a_fetch_given_no_caller_reads_the_current_one(self, remote: Path, tmp_path: Path, asked: list[WorkRequest]) -> None:
        with scoped_caller_identity(caller_identity=CALLER):
            _fetch(remote, dest_dir=tmp_path / "clone")

        assert asked
        assert all(request.caller_identity == CALLER for request in asked)

    @pytest.mark.parametrize(
        ("place", "measure"),
        [
            (WorkPlace.METHOD_REPOSITORY_CLONE, WorkMeasure.BYTES),
            (WorkPlace.METHOD_PACKAGE_FETCH, WorkMeasure.ITEMS),
            (WorkPlace.METHOD_PACKAGE_FETCH, WorkMeasure.BYTES),
        ],
    )
    def test_a_refusal_leaves_the_package_unwritten(self, remote: Path, tmp_path: Path, place: WorkPlace, measure: WorkMeasure) -> None:
        def policy(request: WorkRequest, /) -> WorkRefusal | None:
            if request.place == place and measure in request.amounts:
                return WorkRefusal(reason="This is over the limit.", advice="Ask for less.")
            return None

        work_policy_slot.install(policy=policy)
        try:
            with pytest.raises(WorkRefusedError, match="Ask for less") as exc_info:
                _fetch(remote, dest_dir=tmp_path / "clone")
        finally:
            work_policy_slot.reset()

        assert exc_info.value.place == place
        assert not (tmp_path / "clone" / "methods" / "scoring" / "scoring.mthds").exists()
