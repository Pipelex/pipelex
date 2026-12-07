"""Unit tests for resolve_address_based_method: hit, miss-and-fetch, disabled, and failure diagnostics."""

from __future__ import annotations

import os
import stat
from typing import TYPE_CHECKING

import pytest
from mthds.package.discovery import MANIFEST_FILENAME
from mthds.package.manifest.parser import parse_methods_toml

from pipelex.cli.installed_methods import PROVENANCE_FILENAME, install_method_package
from pipelex.methods.exceptions import (
    MethodDependencyFetchError,
    MethodFetchDisabledError,
    MethodFetchError,
    MethodInstallError,
    MethodStructuresRefusedError,
)
from pipelex.methods.fetch_on_miss import resolve_address_based_method, runtime_methods_store
from pipelex.methods.fetching import FetchedMethodPackage, MethodProvenance
from pipelex.methods.method_ref import parse_method_ref
from pipelex.tools.log.log_fields import USER_ACTION_FIELD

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


@pytest.fixture(name="isolated_methods_dirs")
def isolated_methods_dirs_fixture(tmp_path: Path, mocker: MockerFixture) -> Path:
    """Point the global and project methods directories at empty tmp locations."""
    global_dir = tmp_path / "global-methods"
    mocker.patch("pipelex.cli.installed_methods.GLOBAL_METHODS_DIR", global_dir)
    mocker.patch("pipelex.cli.installed_methods.PROJECT_METHODS_DIR", tmp_path / "project-methods")
    return global_dir


class TestResolveAddressBasedMethod:
    def test_installed_hit_returns_without_fetching(self, isolated_methods_dirs: Path, tmp_path: Path, mocker: MockerFixture) -> None:
        """An installed method short-circuits the fetch entirely."""
        package_dir = _make_package_dir(tmp_path)
        install_method_package(package_dir=package_dir, name="scoring", methods_dir=isolated_methods_dirs)
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package")

        resolved = resolve_address_based_method(full_address=FULL_ADDRESS)

        assert resolved.path == (isolated_methods_dirs / "scoring").resolve()
        fetch_mock.assert_not_called()

    def test_tag_pinned_reference_uses_the_installed_copy(self, isolated_methods_dirs: Path, tmp_path: Path, mocker: MockerFixture) -> None:
        """A `@tag` reference resolves against the installed store by tagless address (installed wins)."""
        package_dir = _make_package_dir(tmp_path)
        install_method_package(package_dir=package_dir, name="scoring", methods_dir=isolated_methods_dirs)
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package")

        resolved = resolve_address_based_method(full_address=f"{FULL_ADDRESS}@v9.9.9")

        assert resolved.path == (isolated_methods_dirs / "scoring").resolve()
        fetch_mock.assert_not_called()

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

    def test_miss_fetches_installs_and_returns_the_method(self, isolated_methods_dirs: Path, tmp_path: Path, mocker: MockerFixture) -> None:
        """The full miss path: fetch, install with provenance, return — and the next resolve hits the install."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        package_dir = _make_package_dir(tmp_path)
        fetched = _make_fetched(package_dir)
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", return_value=fetched)

        resolved = resolve_address_based_method(full_address=f"{FULL_ADDRESS}@v0.1.0")

        assert resolved.path == (isolated_methods_dirs / "scoring").resolve()
        assert (resolved.path / "scoring.mthds").read_text(encoding="utf-8") == "# placeholder"
        assert resolved.provenance is not None
        assert resolved.provenance.commit_sha == COMMIT_SHA
        assert resolved.provenance.tag == "v0.1.0"
        assert (resolved.path / PROVENANCE_FILENAME).is_file()
        assert fetch_mock.call_count == 1

        resolved_again = resolve_address_based_method(full_address=FULL_ADDRESS)
        assert resolved_again.path == resolved.path
        assert fetch_mock.call_count == 1

    @pytest.mark.parametrize(
        ("manifest", "expected_display_name"),
        [
            pytest.param(MANIFEST_WITH_DISPLAY_NAME, "Scoring Engine", id="declared"),
            pytest.param(MANIFEST, None, id="not-declared"),
        ],
    )
    def test_installed_copy_records_the_manifest_display_name(
        self, isolated_methods_dirs: Path, tmp_path: Path, mocker: MockerFixture, manifest: str, expected_display_name: str | None
    ) -> None:
        """The provenance sidecar of a fetched copy keeps the manifest's display name, which the next resolve reads back."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        package_dir = _make_package_dir(tmp_path, manifest=manifest)
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", return_value=_make_fetched(package_dir, manifest=manifest))

        resolved = resolve_address_based_method(full_address=f"{FULL_ADDRESS}@v0.1.0")
        resolved_again = resolve_address_based_method(full_address=FULL_ADDRESS)

        assert fetch_mock.call_count == 1
        assert resolved.path == (isolated_methods_dirs / "scoring").resolve()
        expected = MethodProvenance(address=FULL_ADDRESS, tag="v0.1.0", commit_sha=COMMIT_SHA, display_name=expected_display_name)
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
    def test_fetched_provenance_records_the_bare_address_fetch(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """A bare-address fetch records provenance with no tag."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        package_dir = _make_package_dir(tmp_path)
        fetched = _make_fetched(package_dir, ref_str=FULL_ADDRESS)
        mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", return_value=fetched)

        resolved = resolve_address_based_method(full_address=FULL_ADDRESS)

        assert resolved.provenance == MethodProvenance(address=FULL_ADDRESS, tag=None, commit_sha=COMMIT_SHA)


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

    @pytest.mark.usefixtures("runtime_store")
    def test_the_persons_tools_still_install_into_the_persons_store(self, isolated_methods_dirs: Path, tmp_path: Path, mocker: MockerFixture) -> None:
        """A process that runs its user's own methods installs by name into `~/.mthds/methods/`, as the `mthds` CLI does."""
        mocker.patch("pipelex.methods.fetch_on_miss.runs_methods_for_callers", return_value=False)
        mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", return_value=_make_fetched(_make_package_dir(tmp_path)))

        resolved = resolve_address_based_method(full_address=FULL_ADDRESS)

        assert resolved.path == (isolated_methods_dirs / "scoring").resolve()
