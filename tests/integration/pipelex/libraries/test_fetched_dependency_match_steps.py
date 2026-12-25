"""A dependency this runtime fetched is listed under the fetched packages' own limit of match steps.

The calling method is a directory on disk whose bundle calls a package by address, which no store holds, so it is
fetched on a miss, mocked to a local fixture package, and installed into the (redirected) global methods directory.
Nothing reaches the network.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from mthds.package.manifest.parser import parse_methods_toml

from pipelex.interpreter_hub import get_library_manager
from pipelex.libraries.exceptions import MethodTreeLoadError
from pipelex.methods.fetching import FetchedMethodPackage
from pipelex.methods.method_ref import parse_method_ref
from pipelex.methods.package_reason import MethodPackageReason
from tests.integration.pipelex.libraries.cases import FetchedDependencyLockCases

if TYPE_CHECKING:
    from pathlib import Path

    from pytest_mock import MockerFixture

DEP_ALIAS = FetchedDependencyLockCases.DEP_ALIAS
GITIGNORE = "".join(f"draft_{index}.mthds\n" for index in range(20))
STEPS_LIMIT = "pipelex.libraries.method_tree_listing.MAX_FETCHED_PACKAGE_MATCH_STEPS"


def _write_dependency(*, package_dir: Path) -> Path:
    package_dir.mkdir(parents=True)
    (package_dir / "METHODS.toml").write_text(FetchedDependencyLockCases.DEP_MANIFEST, encoding="utf-8")
    (package_dir / "scoring.mthds").write_text(FetchedDependencyLockCases.DEP_BUNDLE, encoding="utf-8")
    (package_dir / ".gitignore").write_text(GITIGNORE, encoding="utf-8")
    return package_dir


@pytest.fixture(name="caller_dir")
def caller_dir_fixture(tmp_path: Path, mocker: MockerFixture) -> Path:
    """A method calling a package only a fetch answers, the fetch serving a fixture package that holds a `.gitignore`."""
    mocker.patch("pipelex.cli.installed_methods.GLOBAL_METHODS_DIR", tmp_path / "global-methods")
    mocker.patch("pipelex.cli.installed_methods.PROJECT_METHODS_DIR", tmp_path / "project-methods")
    mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
    fetched = FetchedMethodPackage(
        ref=parse_method_ref(DEP_ALIAS),
        full_address=DEP_ALIAS,
        commit_sha="c" * 40,
        clone_dir=tmp_path,
        package_dir=_write_dependency(package_dir=tmp_path / "fetched-dep"),
        manifest=parse_methods_toml(FetchedDependencyLockCases.DEP_MANIFEST),
    )
    mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", return_value=fetched)
    caller_dir = tmp_path / "caller"
    caller_dir.mkdir()
    (caller_dir / "METHODS.toml").write_text(FetchedDependencyLockCases.CALLER_MANIFEST, encoding="utf-8")
    caller = FetchedDependencyLockCases.caller_calling(pipe_ref=f"{DEP_ALIAS}->fom_lock_scoring.compute")
    (caller_dir / "caller.mthds").write_text(caller, encoding="utf-8")
    return caller_dir


def _load(*, method_dir: Path, methods_dirs: list[Path] | None = None) -> set[str]:
    library_manager = get_library_manager()
    library_id, library = library_manager.open_library()
    try:
        library_manager.load_libraries(library_id=library_id, library_dirs=[method_dir], methods_dirs=methods_dirs)
        return set(library.dependency_libraries)
    finally:
        library_manager.teardown(library_id=library_id)


class TestFetchedDependencyMatchSteps:
    def test_a_fetched_package_loads_under_the_default_limit(self, caller_dir: Path) -> None:
        assert _load(method_dir=caller_dir) == {DEP_ALIAS}

    def test_a_fetched_package_past_its_own_limit_is_refused_by_its_address(self, caller_dir: Path, tmp_path: Path, mocker: MockerFixture) -> None:
        """The calling method lists under this machine's own limits; the package it fetched stops at the smaller number."""
        mocker.patch(STEPS_LIMIT, len(GITIGNORE))

        with pytest.raises(MethodTreeLoadError) as exc_info:
            _load(method_dir=caller_dir)

        assert exc_info.value.problem_params() == {"reason": MethodPackageReason.TOO_MANY_MATCH_STEPS, "limit": len(GITIGNORE)}
        assert DEP_ALIAS in exc_info.value.message
        assert str(tmp_path) not in exc_info.value.message

    def test_a_package_shipped_beside_the_method_keeps_this_machine_s_limits(self, caller_dir: Path, tmp_path: Path, mocker: MockerFixture) -> None:
        """A package the caller's own methods directory holds was not fetched, so the fetched packages' limit is not its."""
        mocker.patch(STEPS_LIMIT, len(GITIGNORE))
        methods_dir = tmp_path / "shipped-methods"
        _write_dependency(package_dir=methods_dir / "scoring")

        assert _load(method_dir=caller_dir, methods_dirs=[methods_dir]) == {DEP_ALIAS}
