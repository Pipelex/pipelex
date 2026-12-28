"""Unit tests for resolve_address_based_method: hit, miss-and-fetch, disabled, and failure diagnostics."""

from __future__ import annotations

import os
import stat
from typing import TYPE_CHECKING

import pytest
from mthds.package.discovery import MANIFEST_FILENAME
from mthds.package.manifest.parser import parse_methods_toml

from pipelex.cli.installed_methods import install_method_package
from pipelex.methods.exceptions import (
    MethodDependencyFetchError,
    MethodFetchDisabledError,
    MethodFetchError,
    MethodInstallError,
    MethodStructuresRefusedError,
)
from pipelex.methods.fetch_on_miss import AddressesToFetch, addresses_to_fetch, resolve_address_based_method, runtime_methods_store
from pipelex.methods.fetching import FetchedMethodPackage, MethodProvenance
from pipelex.methods.method_ref import parse_method_ref
from pipelex.system.work_policy import WorkPlace
from pipelex.tools.log.log_fields import USER_ACTION_FIELD
from tests.helpers.recording_work_policy import recording_work_policy

if TYPE_CHECKING:
    from pathlib import Path

    from pytest_mock import MockerFixture

FULL_ADDRESS = "github.com/pipelex-tests/fom-methods/scoring"
COMMIT_SHA = "b" * 40

MANIFEST = """\
[package]
name = "scoring"
address = "github.com/pipelex-tests/fom-methods"
version = "0.1.0"
description = "A test package for fetch-on-miss tests"
main_pipe = "compute"

[exports.scoring]
pipes = ["compute"]
"""

MANIFEST_WITH_DISPLAY_NAME = MANIFEST.replace('name = "scoring"\n', 'name = "scoring"\ndisplay_name = "Scoring Engine"\n', 1)

STRUCTURES_MODULE = """\
from pipelex.core.stuffs.structured_content import StructuredContent


class Invoice(StructuredContent):
    total: float
"""


def _make_package_dir(base: Path, *, manifest: str = MANIFEST) -> Path:
    package_dir = base / "fetched-pkg"
    package_dir.mkdir(parents=True)
    (package_dir / MANIFEST_FILENAME).write_text(manifest, encoding="utf-8")
    (package_dir / "scoring.mthds").write_text("# placeholder", encoding="utf-8")
    return package_dir


def _make_fetched(package_dir: Path, *, ref_str: str = f"{FULL_ADDRESS}@v0.1.0", manifest: str = MANIFEST) -> FetchedMethodPackage:
    ref = parse_method_ref(ref_str)
    return FetchedMethodPackage(
        ref=ref,
        full_address=FULL_ADDRESS,
        commit_sha=COMMIT_SHA,
        clone_dir=package_dir.parent,
        package_dir=package_dir,
        manifest=parse_methods_toml(manifest),
    )


def _install_copy(methods_dir: Path, *, base: Path, fetched_tag: str | None) -> None:
    """Install the package into `methods_dir`: fetched at `fetched_tag`, or as another installer writes it, recording no fetch."""
    provenance = MethodProvenance(address=FULL_ADDRESS, tag=fetched_tag, commit_sha=COMMIT_SHA) if fetched_tag is not None else None
    install_method_package(
        package_dir=_make_package_dir(base), name="scoring", full_address=FULL_ADDRESS, provenance=provenance, methods_dir=methods_dir
    )


class TestResolveAddressBasedMethod:
    @pytest.mark.parametrize(
        ("reference", "fetched_tag"),
        [
            pytest.param(FULL_ADDRESS, None, id="unpinned"),
            pytest.param(f"{FULL_ADDRESS}@v0.1.0", None, id="pinned to the version of a copy another installer wrote"),
            pytest.param(f"{FULL_ADDRESS}@stable", "stable", id="pinned to the tag the copy was fetched at"),
        ],
    )
    def test_an_installed_copy_answers_without_fetching(
        self, isolated_methods_dirs: Path, tmp_path: Path, mocker: MockerFixture, reference: str, fetched_tag: str | None
    ) -> None:
        """An installed method short-circuits the fetch, for an unpinned reference as for one pinning the tag the copy is at."""
        _install_copy(isolated_methods_dirs, base=tmp_path, fetched_tag=fetched_tag)
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package")

        resolved = resolve_address_based_method(full_address=reference)

        assert resolved.path == (isolated_methods_dirs / "scoring").resolve()
        fetch_mock.assert_not_called()

    @pytest.mark.parametrize("is_fetch_enabled", [True, False])
    @pytest.mark.parametrize(
        ("fetched_tag", "expected"),
        [
            (
                None,
                (
                    "of version 0.1.0, records no tag and is of another version than the one that tag names, so it is not used. {remedy}, "
                    "or pin the tag of the version 0.1.0 in every reference"
                ),
            ),
            ("v0.1.0", "of version 0.1.0, was fetched at the tag v0.1.0, so it is not used. {remedy}, or pin the tag v0.1.0 in every reference"),
        ],
        ids=["another installer's copy", "fetched at another tag"],
    )
    def test_a_pin_the_installed_copy_is_not_at_is_refused(
        self, isolated_methods_dirs: Path, tmp_path: Path, mocker: MockerFixture, fetched_tag: str | None, expected: str, is_fetch_enabled: bool
    ) -> None:
        """The installed layout holds one copy of a package: a reference pinning another tag never runs it, and it stays in place."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=is_fetch_enabled)
        _install_copy(isolated_methods_dirs, base=tmp_path, fetched_tag=fetched_tag)
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package")
        pinned = f"{FULL_ADDRESS}@v9.9.9"

        assert addresses_to_fetch(full_addresses=[pinned]) == AddressesToFetch(missing=[], to_check=[])
        with pytest.raises(MethodDependencyFetchError) as exc_info:
            resolve_address_based_method(full_address=pinned)

        message = str(exc_info.value)
        assert pinned in message
        remedy = (
            "Remove the installed copy so that the pinned tag is fetched"
            if is_fetch_enabled
            else "Fetching is disabled on this runtime, so install the package at the pinned tag in place of that copy"
        )
        assert expected.format(remedy=remedy) in message
        assert str(tmp_path) not in message
        assert (isolated_methods_dirs / "scoring" / "scoring.mthds").is_file()
        fetch_mock.assert_not_called()

    def test_the_copy_at_the_pinned_tag_answers_among_several_stores(
        self, isolated_methods_dirs: Path, tmp_path: Path, mocker: MockerFixture
    ) -> None:
        """A store searched first holds another version: the pinned reference is answered by the store holding its tag."""
        project_dir = tmp_path / "project-methods"
        _install_copy(project_dir, base=tmp_path / "other", fetched_tag="v0.2.0")
        _install_copy(isolated_methods_dirs, base=tmp_path, fetched_tag="v0.1.0")
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package")

        assert resolve_address_based_method(full_address=f"{FULL_ADDRESS}@v0.1.0").path == (isolated_methods_dirs / "scoring").resolve()
        assert resolve_address_based_method(full_address=FULL_ADDRESS).path == (project_dir / "scoring").resolve()
        fetch_mock.assert_not_called()

    def test_another_version_installed_during_the_fetch_is_refused(self, isolated_methods_dirs: Path, tmp_path: Path, mocker: MockerFixture) -> None:
        """Another process installs the package at another tag while this one fetches: its copy is not taken for the pinned one."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        fetched = _make_fetched(_make_package_dir(tmp_path))

        def fetch_while_another_installs(**_kwargs: object) -> FetchedMethodPackage:
            _install_copy(isolated_methods_dirs, base=tmp_path / "other", fetched_tag="v0.2.0")
            return fetched

        mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", side_effect=fetch_while_another_installs)

        with pytest.raises(MethodDependencyFetchError, match="was fetched at the tag v0"):
            resolve_address_based_method(full_address=f"{FULL_ADDRESS}@v0.1.0")

    @pytest.mark.usefixtures("isolated_methods_dirs")
    def test_miss_with_fetch_disabled_raises_the_disabled_diagnostic(self, mocker: MockerFixture) -> None:
        """A miss with fetch-on-miss disabled names the address, the switch as the runtime's, and a remedy naming no directory."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=False)
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package")

        with pytest.raises(MethodFetchDisabledError) as exc_info:
            resolve_address_based_method(full_address=FULL_ADDRESS)

        message = str(exc_info.value)
        assert FULL_ADDRESS in message
        assert "PIPELEX_METHODS_FETCH_ON_MISS" in message
        assert "fetch_on_miss" in message
        assert "install the package where this runtime runs" in message
        assert "ship the package with the bundle under `.mthds/methods/<name>/`" in message
        assert "~/.mthds" not in message
        fetch_mock.assert_not_called()

    @pytest.mark.usefixtures("isolated_methods_dirs")
    def test_miss_with_failing_fetch_raises_the_failure_diagnostic(self, mocker: MockerFixture) -> None:
        """A failed fetch surfaces as a diagnostic naming the address, with the fetch error as cause."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        fetch_error = MethodFetchError("Failed to fetch method 'github.com/...': clone timed out")
        mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", side_effect=fetch_error)

        with pytest.raises(MethodDependencyFetchError) as exc_info:
            resolve_address_based_method(full_address=f"{FULL_ADDRESS}@v0.1.0")

        message = str(exc_info.value)
        assert f"{FULL_ADDRESS}@v0.1.0" in message
        assert "fetching it failed" in message
        assert "clone timed out" in message
        assert "Correct the address or the tag" in message
        assert "ship the package with the bundle under `.mthds/methods/<name>/`" in message
        assert exc_info.value.__cause__ is fetch_error

    @pytest.mark.usefixtures("isolated_methods_dirs")
    def test_miss_with_unfetchable_address_raises_a_diagnostic(self) -> None:
        """An address-based alias that is not a fetchable reference gets a diagnostic, not a silent pass."""
        with pytest.raises(MethodDependencyFetchError, match="this runtime cannot fetch it") as exc_info:
            resolve_address_based_method(full_address="example.com/foo/bar")
        assert "ship the package with the bundle under `.mthds/methods/<name>/`" in str(exc_info.value)

    @pytest.mark.parametrize(
        ("reference", "expected_tag", "manifest", "expected_display_name"),
        [
            pytest.param(f"{FULL_ADDRESS}@v0.1.0", "v0.1.0", MANIFEST_WITH_DISPLAY_NAME, "Scoring Engine", id="display name declared"),
            pytest.param(f"{FULL_ADDRESS}@v0.1.0", "v0.1.0", MANIFEST, None, id="display name not declared"),
            pytest.param(FULL_ADDRESS, None, MANIFEST, None, id="fetched by its bare address"),
        ],
    )
    def test_installed_copy_records_the_provenance_of_its_fetch(
        self,
        isolated_methods_dirs: Path,
        tmp_path: Path,
        mocker: MockerFixture,
        reference: str,
        expected_tag: str | None,
        manifest: str,
        expected_display_name: str | None,
    ) -> None:
        """The provenance sidecar of a fetched copy keeps the tag of the reference, none for a bare address, and the manifest's
        display name, which the next resolve reads back.
        """
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        package_dir = _make_package_dir(tmp_path, manifest=manifest)
        fetched = _make_fetched(package_dir, ref_str=reference, manifest=manifest)
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", return_value=fetched)

        resolved = resolve_address_based_method(full_address=reference)
        resolved_again = resolve_address_based_method(full_address=FULL_ADDRESS)

        assert fetch_mock.call_count == 1
        assert resolved.path == (isolated_methods_dirs / "scoring").resolve()
        expected = MethodProvenance(address=FULL_ADDRESS, tag=expected_tag, commit_sha=COMMIT_SHA, display_name=expected_display_name)
        assert resolved.provenance == expected
        assert resolved_again.provenance == expected

    def test_bare_name_collision_across_addresses_is_a_loud_error(self, isolated_methods_dirs: Path, tmp_path: Path, mocker: MockerFixture) -> None:
        """Two packages sharing the bare name never silently load or overwrite each other — the collision names both addresses."""
        package_dir = _make_package_dir(tmp_path)
        install_method_package(package_dir=package_dir, name="scoring", full_address=FULL_ADDRESS, methods_dir=isolated_methods_dirs)

        other_address = "github.com/other-org/other-methods/scoring"
        other_manifest = MANIFEST.replace("github.com/pipelex-tests/fom-methods", "github.com/other-org/other-methods")
        other_dir = tmp_path / "other-pkg"
        other_dir.mkdir()
        (other_dir / MANIFEST_FILENAME).write_text(other_manifest, encoding="utf-8")
        (other_dir / "scoring.mthds").write_text("# other", encoding="utf-8")
        other_fetched = FetchedMethodPackage(
            ref=parse_method_ref(other_address),
            full_address=other_address,
            commit_sha=COMMIT_SHA,
            clone_dir=tmp_path,
            package_dir=other_dir,
            manifest=parse_methods_toml(other_manifest),
        )
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", return_value=other_fetched)

        with pytest.raises(MethodInstallError) as exc_info:
            resolve_address_based_method(full_address=other_address)

        message = str(exc_info.value)
        assert other_address in message
        assert FULL_ADDRESS in message
        assert str(isolated_methods_dirs / "scoring") in message
        installed_bundle = (isolated_methods_dirs / "scoring" / "scoring.mthds").read_text(encoding="utf-8")
        assert installed_bundle == "# placeholder", "the first package's install was not overwritten"

    @pytest.mark.usefixtures("isolated_methods_dirs")
    def test_sandbox_hosted_fetch_refuses_structures_and_the_refusal_surfaces_unwrapped(self, mocker: MockerFixture) -> None:
        """On a sandbox-hosted deployment the fetch hard-refuses structure-declaring packages, and the rule-naming error is not swallowed."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        mocker.patch("pipelex.methods.fetch_on_miss.is_pipe_func_sandbox_hosted", return_value=True)
        refusal = MethodStructuresRefusedError("hosted execution accepts MTHDS concepts and sandboxed PipeFuncs, not in-process Python")
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", side_effect=refusal)

        with pytest.raises(MethodStructuresRefusedError) as exc_info:
            resolve_address_based_method(full_address=FULL_ADDRESS)

        assert exc_info.value is refusal
        assert fetch_mock.call_args.kwargs["refuse_structures"] is True

    @pytest.mark.usefixtures("isolated_methods_dirs")
    def test_local_fetch_of_structures_warns_with_the_remedy(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """Locally a structure-declaring package still installs, and the warning predicting the hosted refusal gives its remedy."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        mocker.patch("pipelex.methods.fetch_on_miss.is_pipe_func_sandbox_hosted", return_value=False)
        package_dir = _make_package_dir(tmp_path)
        (package_dir / "structures.py").write_text(STRUCTURES_MODULE, encoding="utf-8")
        mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", return_value=_make_fetched(package_dir))
        warning_spy = mocker.patch("pipelex.methods.fetch_on_miss.log.warning")

        resolved = resolve_address_based_method(full_address=FULL_ADDRESS)

        assert (resolved.path / "structures.py").is_file()
        structures_warnings = [
            call
            for call in warning_spy.call_args_list
            if call.args[0] == "A fetched method declares Python structure classes, which hosted runs refuse"
        ]
        assert len(structures_warnings) == 1
        assert structures_warnings[0].kwargs["fields"] == {
            "package_address": FULL_ADDRESS,
            "structure_classes": "structures.py defines Invoice",
            USER_ACTION_FIELD: "Declare these types as MTHDS concepts with inline structures",
        }

    @pytest.mark.usefixtures("isolated_methods_dirs")
    def test_a_fetch_the_policy_lets_through_is_not_refused_for_its_warning(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """Off a sandbox-hosted deployment the scan only feeds a warning, so a policy refusing its parse costs the warning alone."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        mocker.patch("pipelex.methods.fetch_on_miss.is_pipe_func_sandbox_hosted", return_value=False)
        package_dir = _make_package_dir(tmp_path)
        (package_dir / "structures.py").write_text(STRUCTURES_MODULE, encoding="utf-8")
        mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", return_value=_make_fetched(package_dir))

        with recording_work_policy(limits={WorkPlace.PYTHON_PARSE: 0}) as policy:
            resolved = resolve_address_based_method(full_address=FULL_ADDRESS)

        assert WorkPlace.PYTHON_PARSE in {request.place for request in policy.requests}
        assert (resolved.path / "structures.py").is_file()


def _make_other_fetched(tmp_path: Path, *, owner_repo: str, commit_sha: str = COMMIT_SHA) -> FetchedMethodPackage:
    """A fetched package named `scoring` at another address, its bundle naming that address."""
    other_address = f"github.com/{owner_repo}/scoring"
    other_manifest = MANIFEST.replace("github.com/pipelex-tests/fom-methods", f"github.com/{owner_repo}")
    other_dir = tmp_path / f"pkg-{owner_repo.replace('/', '-')}"
    other_dir.mkdir()
    (other_dir / MANIFEST_FILENAME).write_text(other_manifest, encoding="utf-8")
    (other_dir / "scoring.mthds").write_text(f"# {owner_repo}", encoding="utf-8")
    return FetchedMethodPackage(
        ref=parse_method_ref(other_address),
        full_address=other_address,
        commit_sha=commit_sha,
        clone_dir=tmp_path,
        package_dir=other_dir,
        manifest=parse_methods_toml(other_manifest),
    )


@pytest.fixture(name="runtime_store")
def runtime_store_fixture(isolated_methods_dirs: Path, tmp_path: Path, mocker: MockerFixture) -> Path:
    """A runtime that serves callers, its cache directory in tmp; returns where its own store goes."""
    _ = isolated_methods_dirs
    mocker.patch("pipelex.methods.fetch_on_miss.runs_methods_for_callers", return_value=True)
    cache_home = tmp_path / "cache-home"
    mocker.patch.dict(os.environ, {"XDG_CACHE_HOME": str(cache_home)})
    mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
    return cache_home / "pipelex" / "fetched-methods"


class TestRuntimeStore:
    def test_two_packages_sharing_a_name_both_install_and_load(
        self, runtime_store: Path, isolated_methods_dirs: Path, tmp_path: Path, mocker: MockerFixture
    ) -> None:
        """A runtime serving callers keys its store by address and commit: a second address with the same name installs too."""
        first = _make_other_fetched(tmp_path, owner_repo="first-org/methods")
        second = _make_other_fetched(tmp_path, owner_repo="second-org/methods")
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", side_effect=[first, second])

        resolved_first = resolve_address_based_method(full_address=first.full_address)
        resolved_second = resolve_address_based_method(full_address=second.full_address)

        assert resolved_first.path.parent == runtime_store.resolve()
        assert resolved_second.path.parent == runtime_store.resolve()
        assert resolved_first.path != resolved_second.path
        assert (resolved_first.path / "scoring.mthds").read_text(encoding="utf-8") == "# first-org/methods"
        assert (resolved_second.path / "scoring.mthds").read_text(encoding="utf-8") == "# second-org/methods"
        assert COMMIT_SHA in resolved_first.path.name
        assert not isolated_methods_dirs.exists(), "the person's store is never written by a runtime that serves callers"

        assert resolve_address_based_method(full_address=first.full_address).path == resolved_first.path
        assert resolve_address_based_method(full_address=second.full_address).path == resolved_second.path
        assert fetch_mock.call_count == 2

    def test_the_store_is_kept_in_the_users_cache_directory(self, runtime_store: Path, tmp_path: Path, mocker: MockerFixture) -> None:
        """The store lives under `$XDG_CACHE_HOME`, apart from the configuration directory, and only its user can enter it."""
        mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", return_value=_make_fetched(_make_package_dir(tmp_path)))

        resolved = resolve_address_based_method(full_address=FULL_ADDRESS)

        assert runtime_methods_store() == runtime_store
        assert resolved.path.parent == runtime_store.resolve()
        assert stat.S_IMODE(runtime_store.stat().st_mode) == 0o700

    @pytest.mark.usefixtures("runtime_store")
    def test_the_store_falls_back_to_the_cache_in_the_home_directory(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """With no absolute `$XDG_CACHE_HOME`, the store is under `~/.cache`."""
        mocker.patch.dict(os.environ, {"XDG_CACHE_HOME": "relative/cache"})
        mocker.patch("pipelex.methods.fetch_on_miss.Path.home", return_value=tmp_path / "home")

        assert runtime_methods_store() == tmp_path / "home" / ".cache" / "pipelex" / "fetched-methods"

    @pytest.mark.usefixtures("runtime_store")
    def test_a_package_in_the_persons_store_is_still_found(self, isolated_methods_dirs: Path, tmp_path: Path, mocker: MockerFixture) -> None:
        """A package installed in `~/.mthds/methods/`, as `mthds install` puts it, answers the runtime without a fetch."""
        install_method_package(package_dir=_make_package_dir(tmp_path), name="scoring", methods_dir=isolated_methods_dirs)
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package")

        resolved = resolve_address_based_method(full_address=FULL_ADDRESS)

        assert resolved.path == (isolated_methods_dirs / "scoring").resolve()
        fetch_mock.assert_not_called()
