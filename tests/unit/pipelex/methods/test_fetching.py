"""Unit tests for fetch_method_package: clone dispatch, SHA recording, bounds, refusal guardrail."""

from __future__ import annotations

import re
import shutil
from typing import TYPE_CHECKING

import pytest
from mthds.package.exceptions import VCSFetchError

from pipelex.methods.exceptions import (
    MethodFetchError,
    MethodPackageSymlinkError,
    MethodPackageTooLargeError,
    MethodStructuresRefusedError,
)
from pipelex.methods.fetching import ensure_package_within_bounds, fetch_method_package
from pipelex.methods.method_ref import parse_method_ref
from tests.helpers.method_repositories import commit_directory

if TYPE_CHECKING:
    from pathlib import Path

    from pytest_mock import MockerFixture

    from pipelex.methods.repository_clone import RepositoryClone

FAKE_SHA = "0123456789abcdef0123456789abcdef01234567"

MANIFEST = """\
[package]
name = "documents"
address = "github.com/Pipelex/methods"
version = "0.1.0"
description = "A test package."
main_pipe = "extract"

[exports.documents]
pipes = ["extract"]
"""

MANIFEST_WITH_DISPLAY_NAME = MANIFEST.replace('name = "documents"\n', 'name = "documents"\ndisplay_name = "Document Extractor"\n', 1)

STRUCTURES_MODULE = """\
from pipelex.core.stuffs.structured_content import StructuredContent


class Invoice(StructuredContent):
    total: float
"""


def _write_package(destination: Path, *, manifest: str = MANIFEST, structures: str | None = None) -> None:
    """What a clone leaves in `destination`: a repository holding the package in a commit, and no file written out."""
    package_dir = destination / "methods" / "documents"
    package_dir.mkdir(parents=True, exist_ok=True)
    (package_dir / "METHODS.toml").write_text(manifest, encoding="utf-8")
    (package_dir / "documents.mthds").write_text("# placeholder", encoding="utf-8")
    if structures is not None:
        (package_dir / "structures.py").write_text(structures, encoding="utf-8")
    commit_directory(destination)
    shutil.rmtree(destination / "methods")


class TestFetchMethodPackage:
    """Tests for the fetch orchestration with the clone machinery mocked."""

    def test_bare_address_clones_default_branch(self, mocker: MockerFixture, tmp_path: Path) -> None:
        """A tag-less reference clones the default branch and records the resolved SHA."""

        def fake_clone(*, repository: RepositoryClone) -> None:
            assert repository.clone_url == "https://github.com/Pipelex/methods.git"
            _write_package(repository.clone_dir)

        clone_default = mocker.patch("pipelex.methods.fetching.clone_default_branch", side_effect=fake_clone)
        clone_at_tag = mocker.patch("pipelex.methods.fetching.clone_at_version")
        mocker.patch("pipelex.methods.fetching.resolve_head_commit_sha", return_value=FAKE_SHA)

        fetched = fetch_method_package(ref=parse_method_ref("github.com/Pipelex/methods/documents"), dest_dir=tmp_path)

        assert clone_default.call_count == 1
        assert clone_at_tag.call_count == 0
        assert fetched.commit_sha == FAKE_SHA
        assert fetched.full_address == "github.com/Pipelex/methods/documents"
        assert fetched.package_dir == tmp_path / "methods" / "documents"
        assert fetched.manifest.main_pipe == "extract"
        assert fetched.provenance.address == "github.com/Pipelex/methods/documents"
        assert fetched.provenance.tag is None
        assert fetched.provenance.commit_sha == FAKE_SHA

    def test_tagged_ref_clones_at_version(self, mocker: MockerFixture, tmp_path: Path) -> None:
        """A `@<tag>` reference clones at that tag."""

        def fake_clone(*, repository: RepositoryClone, version_tag: str) -> None:
            assert repository.clone_url == "https://github.com/Pipelex/methods.git"
            assert version_tag == "v0.2.0"
            _write_package(repository.clone_dir)

        clone_at_tag = mocker.patch("pipelex.methods.fetching.clone_at_version", side_effect=fake_clone)
        clone_default = mocker.patch("pipelex.methods.fetching.clone_default_branch")
        tag_check = mocker.patch("pipelex.methods.fetching.ensure_cloned_at_tag")
        mocker.patch("pipelex.methods.fetching.resolve_head_commit_sha", return_value=FAKE_SHA)

        fetched = fetch_method_package(ref=parse_method_ref("github.com/Pipelex/methods/documents@v0.2.0"), dest_dir=tmp_path)

        assert clone_at_tag.call_count == 1
        assert clone_default.call_count == 0
        assert tag_check.call_count == 1
        assert fetched.provenance.tag == "v0.2.0"

    @pytest.mark.parametrize(
        ("manifest", "expected_display_name"),
        [
            pytest.param(MANIFEST_WITH_DISPLAY_NAME, "Document Extractor", id="declared"),
            pytest.param(MANIFEST, None, id="not-declared"),
        ],
    )
    def test_provenance_carries_the_manifest_display_name(
        self, mocker: MockerFixture, tmp_path: Path, manifest: str, expected_display_name: str | None
    ) -> None:
        """The provenance records the display name the fetched manifest declares, and null when it declares none."""

        def fake_clone(*, repository: RepositoryClone) -> None:
            assert repository.clone_url == "https://github.com/Pipelex/methods.git"
            _write_package(repository.clone_dir, manifest=manifest)

        mocker.patch("pipelex.methods.fetching.clone_default_branch", side_effect=fake_clone)
        mocker.patch("pipelex.methods.fetching.resolve_head_commit_sha", return_value=FAKE_SHA)

        fetched = fetch_method_package(ref=parse_method_ref("github.com/Pipelex/methods/documents"), dest_dir=tmp_path)

        assert fetched.manifest.display_name == expected_display_name
        assert fetched.provenance.model_dump(mode="json") == {
            "address": "github.com/Pipelex/methods/documents",
            "tag": None,
            "commit_sha": FAKE_SHA,
            "tree_digest": None,
            "display_name": expected_display_name,
        }

    def test_clone_failure_is_a_method_fetch_error(self, mocker: MockerFixture, tmp_path: Path) -> None:
        """A VCS failure surfaces as MethodFetchError naming the reference."""
        mocker.patch("pipelex.methods.fetching.clone_default_branch", side_effect=VCSFetchError("connection refused"))

        with pytest.raises(MethodFetchError, match=re.escape("github.com/Pipelex/methods/documents")):
            fetch_method_package(ref=parse_method_ref("github.com/Pipelex/methods/documents"), dest_dir=tmp_path)

    @pytest.mark.parametrize("spelling", ["as_given", "resolved"])
    def test_clone_failure_names_no_clone_directory(self, mocker: MockerFixture, tmp_path: Path, spelling: str) -> None:
        """Git's progress line naming the clone directory is cut; a line giving git's reason keeps it, the directory masked."""
        dest_dir = tmp_path / "clone"
        named_dir = dest_dir if spelling == "as_given" else dest_dir.resolve()
        git_failure = (
            f"Failed to clone 'https://github.com/Pipelex/methods.git': Cloning into '{named_dir}'...\n"
            f"fatal: could not create work tree dir '{named_dir}': Permission denied\n"
            "remote: Repository not found."
        )
        mocker.patch("pipelex.methods.fetching.clone_default_branch", side_effect=VCSFetchError(git_failure))

        with pytest.raises(MethodFetchError) as exc_info:
            fetch_method_package(ref=parse_method_ref("github.com/Pipelex/methods/documents"), dest_dir=dest_dir)

        message = str(exc_info.value)
        assert str(dest_dir) not in message
        assert str(dest_dir.resolve()) not in message
        assert "Cloning into" not in message
        assert "Failed to clone 'https://github.com/Pipelex/methods.git':" in message
        assert "fatal: could not create work tree dir '<clone directory>': Permission denied" in message
        assert "remote: Repository not found." in message

    def test_a_reason_sharing_the_prefix_line_survives(self, mocker: MockerFixture, tmp_path: Path) -> None:
        """When git's only line names the clone directory, as when it cannot create it, that line is git's whole reason."""
        dest_dir = tmp_path / "clone"
        git_failure = (
            f"Failed to clone 'https://github.com/Pipelex/methods.git': fatal: could not create work tree dir '{dest_dir}': Permission denied"
        )
        mocker.patch("pipelex.methods.fetching.clone_default_branch", side_effect=VCSFetchError(git_failure))

        with pytest.raises(MethodFetchError) as exc_info:
            fetch_method_package(ref=parse_method_ref("github.com/Pipelex/methods/documents"), dest_dir=dest_dir)

        message = str(exc_info.value)
        assert str(dest_dir) not in message
        assert message.endswith(
            "Failed to clone 'https://github.com/Pipelex/methods.git': fatal: could not create work tree dir '<clone directory>': Permission denied"
        )

    def test_refusal_fires_before_any_module_import(self, mocker: MockerFixture, tmp_path: Path) -> None:
        """Guardrail: a fetched package carrying a StructuredContent subclass is refused with the
        rule-naming error before anything reaches the module-import machinery.
        """

        def fake_clone(*, repository: RepositoryClone) -> None:
            assert repository.clone_url == "https://github.com/Pipelex/methods.git"
            _write_package(repository.clone_dir, structures=STRUCTURES_MODULE)

        mocker.patch("pipelex.methods.fetching.clone_default_branch", side_effect=fake_clone)
        mocker.patch("pipelex.methods.fetching.resolve_head_commit_sha", return_value=FAKE_SHA)
        import_module_spy = mocker.patch("pipelex.tools.typing.module_inspector.import_module_from_file")
        import_folder_spy = mocker.patch("pipelex.system.registries.class_registry_utils.ClassRegistryUtils.import_modules_in_folder")

        with pytest.raises(MethodStructuresRefusedError, match="not in-process Python"):
            fetch_method_package(
                ref=parse_method_ref("github.com/Pipelex/methods/documents"),
                dest_dir=tmp_path,
                refuse_structures=True,
            )

        assert import_module_spy.call_count == 0
        assert import_folder_spy.call_count == 0

    def test_without_refusal_flag_structures_package_is_returned(self, mocker: MockerFixture, tmp_path: Path) -> None:
        """The refusal is opt-in: without the flag (local CLI parity-warning mode) the package is returned."""

        def fake_clone(*, repository: RepositoryClone) -> None:
            assert repository.clone_url == "https://github.com/Pipelex/methods.git"
            _write_package(repository.clone_dir, structures=STRUCTURES_MODULE)

        mocker.patch("pipelex.methods.fetching.clone_default_branch", side_effect=fake_clone)
        mocker.patch("pipelex.methods.fetching.resolve_head_commit_sha", return_value=FAKE_SHA)

        fetched = fetch_method_package(ref=parse_method_ref("github.com/Pipelex/methods/documents"), dest_dir=tmp_path)

        assert fetched.full_address == "github.com/Pipelex/methods/documents"

    def test_file_count_bound_is_enforced(self, mocker: MockerFixture, tmp_path: Path) -> None:
        """A selected package with more files than the cap is rejected."""
        package_dir = tmp_path / "pkg"
        package_dir.mkdir()
        for index_file in range(5):
            (package_dir / f"file_{index_file}.mthds").write_text("# x", encoding="utf-8")
        mocker.patch("pipelex.methods.fetching.MAX_FETCHED_PACKAGE_FILES", 3)

        with pytest.raises(MethodPackageTooLargeError, match="files"):
            ensure_package_within_bounds(package_dir=package_dir, package_address="github.com/acme/big")

    def test_total_bytes_bound_is_enforced(self, mocker: MockerFixture, tmp_path: Path) -> None:
        """A selected package larger than the byte cap is rejected."""
        package_dir = tmp_path / "pkg"
        package_dir.mkdir()
        (package_dir / "big.mthds").write_text("x" * 1024, encoding="utf-8")
        mocker.patch("pipelex.methods.fetching.MAX_FETCHED_PACKAGE_TOTAL_BYTES", 512)

        with pytest.raises(MethodPackageTooLargeError, match="bytes"):
            ensure_package_within_bounds(package_dir=package_dir, package_address="github.com/acme/heavy")

    def test_bounds_ignore_git_directory(self, tmp_path: Path) -> None:
        """Files under .git/ do not count toward the ceilings."""
        package_dir = tmp_path / "pkg"
        git_dir = package_dir / ".git" / "objects"
        git_dir.mkdir(parents=True)
        (git_dir / "blob").write_bytes(b"x" * 4096)
        (package_dir / "core.mthds").write_text("# placeholder", encoding="utf-8")

        ensure_package_within_bounds(package_dir=package_dir, package_address="github.com/acme/small")

    def test_a_symlinked_file_is_refused(self, tmp_path: Path) -> None:
        """A package carrying a file symlink is refused — a link's target would bypass the content scans."""
        package_dir = tmp_path / "pkg"
        package_dir.mkdir()
        (package_dir / "core.mthds").write_text("# placeholder", encoding="utf-8")
        outside_file = tmp_path / "outside.txt"
        outside_file.write_text("host content", encoding="utf-8")
        (package_dir / "sneaky.txt").symlink_to(outside_file)

        with pytest.raises(MethodPackageSymlinkError, match=re.escape("'github.com/acme/sneaky' contains a symlink ('sneaky.txt')")) as exc_info:
            ensure_package_within_bounds(package_dir=package_dir, package_address="github.com/acme/sneaky")

        assert str(tmp_path) not in str(exc_info.value)

    def test_a_symlinked_directory_is_refused(self, tmp_path: Path) -> None:
        """A package carrying a directory symlink is refused too."""
        package_dir = tmp_path / "pkg"
        package_dir.mkdir()
        (package_dir / "core.mthds").write_text("# placeholder", encoding="utf-8")
        outside_dir = tmp_path / "outside-dir"
        outside_dir.mkdir()
        (outside_dir / "secret.txt").write_text("host content", encoding="utf-8")
        (package_dir / "vendored").symlink_to(outside_dir, target_is_directory=True)

        with pytest.raises(MethodPackageSymlinkError, match="vendored"):
            ensure_package_within_bounds(package_dir=package_dir, package_address="github.com/acme/linked")

    def test_a_symlinked_package_dir_is_refused(self, tmp_path: Path) -> None:
        """A package directory that is itself a symlink is refused before any walk."""
        real_dir = tmp_path / "real-pkg"
        real_dir.mkdir()
        (real_dir / "core.mthds").write_text("# placeholder", encoding="utf-8")
        linked_dir = tmp_path / "linked-pkg"
        linked_dir.symlink_to(real_dir, target_is_directory=True)

        with pytest.raises(MethodPackageSymlinkError, match="is a symlink"):
            ensure_package_within_bounds(package_dir=linked_dir, package_address="github.com/acme/aliased")
