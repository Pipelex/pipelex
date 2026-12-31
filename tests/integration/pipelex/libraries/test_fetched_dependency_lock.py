"""A dependency the runtime fetched is checked against the lock of the method that calls it.

The calling method is a directory on disk, its `methods.lock` at its root beside its `METHODS.toml`. Its bundle calls a
package by address, which no store holds, so it is fetched on a miss, mocked to a local fixture package, and installed
into the (redirected) global methods directory. Nothing reaches the network.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from mthds.method_tree.lister import list_method_tree_at_root
from mthds.package.lock_file import LOCK_FILENAME
from mthds.package.manifest.parser import parse_methods_toml
from mthds.protocol.problem.registry import CoreCode

from pipelex.cli.installed_methods import PROVENANCE_FILENAME
from pipelex.core.method_trees.file_references import BundleFileOrigin
from pipelex.errors.problem import ProblemView
from pipelex.interpreter_hub import get_library_manager
from pipelex.libraries.exceptions import LibraryLoadingError
from pipelex.methods.exceptions import MethodLockInvalidError, MethodLockMismatchError
from pipelex.methods.fetching import FetchedMethodPackage, MethodProvenance
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.validation_error_types import PipeValidationErrorType
from tests.integration.pipelex.libraries.cases import FetchedDependencyLockCases

if TYPE_CHECKING:
    from pathlib import Path

    from pytest_mock import MockerFixture, MockType

    from pipelex.methods.method_ref import MethodRef

DEP_ALIAS = FetchedDependencyLockCases.DEP_ALIAS
OTHER_DIGEST = "sha256:" + "0" * 64


@pytest.fixture(name="global_methods_dir")
def global_methods_dir_fixture(tmp_path: Path, mocker: MockerFixture) -> Path:
    """Point the installed stores at empty temporary directories and enable fetch-on-miss."""
    global_dir = tmp_path / "global-methods"
    mocker.patch("pipelex.cli.installed_methods.GLOBAL_METHODS_DIR", global_dir)
    mocker.patch("pipelex.cli.installed_methods.PROJECT_METHODS_DIR", tmp_path / "project-methods")
    mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
    return global_dir


def _write_dependency(*, package_dir: Path) -> str:
    """Write the dependency package into `package_dir` and return its tree digest."""
    package_dir.mkdir(parents=True)
    (package_dir / "METHODS.toml").write_text(FetchedDependencyLockCases.DEP_MANIFEST, encoding="utf-8")
    (package_dir / "scoring.mthds").write_text(FetchedDependencyLockCases.DEP_BUNDLE, encoding="utf-8")
    return list_method_tree_at_root(package_dir).digest


def _mock_fetch(*, tmp_path: Path, mocker: MockerFixture) -> tuple[MockType, str]:
    """Serve every fetch of the dependency from a local fixture package; return the mock and the fixture tree's digest."""
    package_dir = tmp_path / "fetched-dep"
    digest = _write_dependency(package_dir=package_dir)

    def fetch_fixture(*, ref: MethodRef, **_kwargs: object) -> FetchedMethodPackage:
        return FetchedMethodPackage(
            ref=ref,
            full_address=DEP_ALIAS,
            commit_sha="c" * 40,
            clone_dir=tmp_path,
            package_dir=package_dir,
            manifest=parse_methods_toml(FetchedDependencyLockCases.DEP_MANIFEST),
        )

    return mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", side_effect=fetch_fixture), digest


def _write_caller(*, method_dir: Path, lock: str | None, pipe_ref: str = f"{DEP_ALIAS}->fom_lock_scoring.compute") -> Path:
    """Write the calling method, with its lock at its root when one is given, and return its directory."""
    method_dir.mkdir(parents=True)
    (method_dir / "METHODS.toml").write_text(FetchedDependencyLockCases.CALLER_MANIFEST, encoding="utf-8")
    (method_dir / "caller.mthds").write_text(FetchedDependencyLockCases.caller_calling(pipe_ref=pipe_ref), encoding="utf-8")
    if lock is not None:
        (method_dir / LOCK_FILENAME).write_text(lock, encoding="utf-8")
    return method_dir


def _load(*, method_dir: Path, methods_dirs: list[Path] | None = None) -> set[str]:
    """Load the calling method from its directory, as a run or a validation does, and return the dependency aliases loaded."""
    library_manager = get_library_manager()
    library_id, library = library_manager.open_library()
    try:
        library_manager.load_libraries(library_id=library_id, library_dirs=[method_dir], methods_dirs=methods_dirs)
        return set(library.dependency_libraries)
    finally:
        library_manager.teardown(library_id=library_id)


class TestFetchedDependencyLock:
    @pytest.mark.usefixtures("global_methods_dir")
    @pytest.mark.parametrize("is_recorded", [True, False], ids=["lock recording the fetched tree", "lock naming another address"])
    def test_a_fetched_dependency_the_lock_allows_loads(self, tmp_path: Path, mocker: MockerFixture, is_recorded: bool) -> None:
        fetch_mock, digest = _mock_fetch(tmp_path=tmp_path, mocker=mocker)
        if is_recorded:
            lock = FetchedDependencyLockCases.lock_naming(address=DEP_ALIAS, digest=digest)
        else:
            lock = FetchedDependencyLockCases.lock_naming(address="github.com/invented/other-lib/ranking", digest=OTHER_DIGEST)
        method_dir = _write_caller(method_dir=tmp_path / "caller", lock=lock)

        assert _load(method_dir=method_dir) == {DEP_ALIAS}
        assert fetch_mock.call_count == 1

    @pytest.mark.usefixtures("global_methods_dir")
    @pytest.mark.parametrize("pipe_ref", [f"{DEP_ALIAS}->fom_lock_scoring.compute", f"{DEP_ALIAS}@v0.1.0->fom_lock_scoring.compute"])
    def test_a_fetched_dependency_whose_tree_the_lock_does_not_record_is_refused(self, tmp_path: Path, mocker: MockerFixture, pipe_ref: str) -> None:
        """A reference pinning a tag is looked up in the lock by its address alone, as the installed stores are."""
        _fetch_mock, digest = _mock_fetch(tmp_path=tmp_path, mocker=mocker)
        lock = FetchedDependencyLockCases.lock_naming(address=DEP_ALIAS, digest=OTHER_DIGEST)
        method_dir = _write_caller(method_dir=tmp_path / "caller", lock=lock, pipe_ref=pipe_ref)

        with pytest.raises(MethodLockMismatchError) as exc_info:
            _load(method_dir=method_dir)

        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.SECURITY_INTEGRITY_MISMATCH
        assert problem.params is not None
        assert problem.params.as_wire() == {"dependency": DEP_ALIAS}
        assert OTHER_DIGEST in exc_info.value.message
        assert digest in exc_info.value.message

    @pytest.mark.parametrize("pipe_ref_alias", [DEP_ALIAS, f"{DEP_ALIAS}@v0.1.0"], ids=["unpinned", "pinned"])
    def test_the_copy_an_earlier_fetch_installed_is_checked_too(
        self, global_methods_dir: Path, tmp_path: Path, mocker: MockerFixture, pipe_ref_alias: str
    ) -> None:
        """A first load with no lock installs the fetched copy; a second, locked to another tree, finds it installed and is refused."""
        fetch_mock, digest = _mock_fetch(tmp_path=tmp_path, mocker=mocker)
        pipe_ref = f"{pipe_ref_alias}->fom_lock_scoring.compute"
        assert _load(method_dir=_write_caller(method_dir=tmp_path / "unlocked-caller", lock=None, pipe_ref=pipe_ref)) == {pipe_ref_alias}
        assert (global_methods_dir / "scoring" / PROVENANCE_FILENAME).is_file()

        lock = FetchedDependencyLockCases.lock_naming(address=DEP_ALIAS, digest=OTHER_DIGEST)
        with pytest.raises(MethodLockMismatchError) as exc_info:
            _load(method_dir=_write_caller(method_dir=tmp_path / "locked-caller", lock=lock, pipe_ref=pipe_ref))
        assert fetch_mock.call_count == 1
        assert digest in exc_info.value.message

    @pytest.mark.usefixtures("global_methods_dir")
    def test_a_pin_the_installed_copy_is_not_at_is_refused_before_any_lock_is_read(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """The first fetch pinned no tag, so its copy does not answer a pinned reference, which one item of the verdict says."""
        fetch_mock, digest = _mock_fetch(tmp_path=tmp_path, mocker=mocker)
        assert _load(method_dir=_write_caller(method_dir=tmp_path / "unpinned-caller", lock=None)) == {DEP_ALIAS}

        lock = FetchedDependencyLockCases.lock_naming(address=DEP_ALIAS, digest=digest)
        pipe_ref = f"{DEP_ALIAS}@v0.1.0->fom_lock_scoring.compute"
        with pytest.raises(LibraryLoadingError) as exc_info:
            _load(method_dir=_write_caller(method_dir=tmp_path / "pinned-caller", lock=lock, pipe_ref=pipe_ref))

        (item,) = exc_info.value.pipe_concept_validation_errors or []
        assert item.error_type == PipeValidationErrorType.UNRESOLVED_PACKAGE_DEPENDENCY
        assert item.missing_pipe_code == pipe_ref
        assert "pins the tag v0.1.0" in item.message
        assert "was fetched with no tag" in item.message
        assert "pin no tag in any reference to the package" in item.message
        assert str(tmp_path) not in item.message
        assert fetch_mock.call_count == 1

    @pytest.mark.usefixtures("global_methods_dir")
    @pytest.mark.parametrize("locks_the_fetched_tree", [True, False])
    def test_a_later_batch_calling_a_dependency_an_earlier_batch_fetched_is_checked(
        self, tmp_path: Path, mocker: MockerFixture, locks_the_fetched_tree: bool
    ) -> None:
        """A library loads its directories, then the contents submitted beside them, as a run does: the dependency the
        directories' batch fetched is not loaded again, and the lock submitted with the contents is checked against its tree.
        """
        fetch_mock, digest = _mock_fetch(tmp_path=tmp_path, mocker=mocker)
        host_dir = _write_caller(method_dir=tmp_path / "host-library", lock=None)
        lock = FetchedDependencyLockCases.lock_naming(address=DEP_ALIAS, digest=digest if locks_the_fetched_tree else OTHER_DIGEST)
        submitted = MthdsParser.make_pipelex_bundle_blueprint(
            mthds_content=FetchedDependencyLockCases.caller_calling(pipe_ref=f"{DEP_ALIAS}->fom_lock_scoring.compute", domain="fom_lock_submitted"),
            file_origin=BundleFileOrigin.SUBMITTED_FILES,
        )
        library_manager = get_library_manager()
        library_id, library = library_manager.open_library()
        try:
            library_manager.load_libraries(library_id=library_id, library_dirs=[host_dir])
            assert set(library.dependency_libraries) == {DEP_ALIAS}
            library_manager.add_submitted_files(library_id=library_id, submitted_files={LOCK_FILENAME: lock.encode("utf-8")})
            if locks_the_fetched_tree:
                library_manager.load_from_blueprints(library_id=library_id, blueprints=[submitted])
            else:
                with pytest.raises(MethodLockMismatchError) as exc_info:
                    library_manager.load_from_blueprints(library_id=library_id, blueprints=[submitted])
                assert OTHER_DIGEST in exc_info.value.message
                assert digest in exc_info.value.message
        finally:
            library_manager.teardown(library_id=library_id)
        assert fetch_mock.call_count == 1

    @pytest.mark.usefixtures("global_methods_dir")
    def test_a_lock_that_cannot_be_read_refuses_a_fetched_dependency(self, tmp_path: Path, mocker: MockerFixture) -> None:
        _mock_fetch(tmp_path=tmp_path, mocker=mocker)
        method_dir = _write_caller(method_dir=tmp_path / "caller", lock=FetchedDependencyLockCases.legacy_lock_naming(address=DEP_ALIAS))

        with pytest.raises(MethodLockInvalidError):
            _load(method_dir=method_dir)

    @pytest.mark.usefixtures("global_methods_dir")
    @pytest.mark.parametrize("keeps_fetch_record", [True, False])
    def test_a_shipped_dependency_is_not_checked(self, tmp_path: Path, mocker: MockerFixture, keeps_fetch_record: bool) -> None:
        """A package the method ships travels with its lock, from its author: the runtime fetched nothing to verify."""
        fetch_mock, _digest = _mock_fetch(tmp_path=tmp_path, mocker=mocker)
        methods_dir = tmp_path / "shipped-methods"
        _write_dependency(package_dir=methods_dir / "scoring")
        if keeps_fetch_record:
            # Copied out of a store, the package keeps the record of its fetch.
            provenance = MethodProvenance(address=DEP_ALIAS, tag=None, commit_sha="c" * 40)
            (methods_dir / "scoring" / PROVENANCE_FILENAME).write_text(provenance.model_dump_json(), encoding="utf-8")
        lock = FetchedDependencyLockCases.lock_naming(address=DEP_ALIAS, digest=OTHER_DIGEST)
        method_dir = _write_caller(method_dir=tmp_path / "caller", lock=lock)

        assert _load(method_dir=method_dir, methods_dirs=[methods_dir]) == {DEP_ALIAS}
        fetch_mock.assert_not_called()

    def test_a_copy_installed_without_a_fetch_provenance_is_not_checked(
        self, global_methods_dir: Path, tmp_path: Path, mocker: MockerFixture
    ) -> None:
        """A copy another installer wrote, such as `mthds install`, which verifies the lock itself, is not the runtime's fetch."""
        fetch_mock, _digest = _mock_fetch(tmp_path=tmp_path, mocker=mocker)
        _write_dependency(package_dir=global_methods_dir / "scoring")
        lock = FetchedDependencyLockCases.lock_naming(address=DEP_ALIAS, digest=OTHER_DIGEST)
        method_dir = _write_caller(method_dir=tmp_path / "caller", lock=lock)

        assert _load(method_dir=method_dir) == {DEP_ALIAS}
        fetch_mock.assert_not_called()
