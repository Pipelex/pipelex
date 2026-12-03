from pathlib import Path

from mthds.package.dependency_resolver import ResolvedDependency
from mthds.package.manifest.schema import MTHDS_STANDARD_VERSION, MethodsManifest
from pytest_mock import MockerFixture

from pipelex.libraries.library_factory import LibraryFactory
from pipelex.libraries.library_manager import LibraryManager
from pipelex.tools.log.error_fields import ERROR_MESSAGE_FIELD, ERROR_TYPE_FIELD
from pipelex.tools.log.log_fields import USER_ACTION_FIELD


class TestMthdsVersionWarning:
    """Tests for _warn_if_mthds_version_unsatisfied runtime warning."""

    def test_warning_emitted_when_version_unsatisfied(self, mocker: MockerFixture) -> None:
        """Warning emitted when current MTHDS standard version does not satisfy the constraint."""
        mocker.patch("pipelex.libraries.library_manager.MTHDS_STANDARD_VERSION", "1.0.0")
        mock_log = mocker.patch("pipelex.libraries.library_manager.log")

        manager = LibraryManager()
        manager._warn_if_mthds_version_unsatisfied(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
            mthds_version_constraint="^2.0.0",
            package_address="github.com/org/pkg",
        )

        mock_log.warning.assert_called_once()
        assert mock_log.warning.call_args.args == ("A package requires another MTHDS standard version than this runtime's",)
        fields = mock_log.warning.call_args.kwargs["fields"]
        assert {name: fields[name] for name in ("package_address", "mthds_version_constraint", "mthds_standard_version")} == {
            "package_address": "github.com/org/pkg",
            "mthds_version_constraint": "^2.0.0",
            "mthds_standard_version": "1.0.0",
        }
        assert fields[USER_ACTION_FIELD]

    def test_no_warning_when_version_satisfied(self, mocker: MockerFixture) -> None:
        """No warning emitted when current MTHDS standard version satisfies the constraint."""
        mocker.patch("pipelex.libraries.library_manager.MTHDS_STANDARD_VERSION", "1.0.0")
        mock_log = mocker.patch("pipelex.libraries.library_manager.log")

        manager = LibraryManager()
        manager._warn_if_mthds_version_unsatisfied(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
            mthds_version_constraint="^1.0.0",
            package_address="github.com/org/pkg",
        )

        mock_log.warning.assert_not_called()

    def test_the_runtime_implements_mthds_10_0_0(self, mocker: MockerFixture) -> None:
        """The runtime's own standard version is 10.0.0, so a package requiring `>=9.2.0`, as the standard's examples do, gets no warning."""
        mock_log = mocker.patch("pipelex.libraries.library_manager.log")

        manager = LibraryManager()
        manager._warn_if_mthds_version_unsatisfied(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
            mthds_version_constraint=">=9.2.0",
            package_address="github.com/org/pkg",
        )

        mock_log.warning.assert_not_called()
        assert MTHDS_STANDARD_VERSION == "10.0.0"

    def test_warning_on_unparseable_constraint(self, mocker: MockerFixture) -> None:
        """Warning emitted when the constraint is not parseable by the semver engine."""
        mock_log = mocker.patch("pipelex.libraries.library_manager.log")

        manager = LibraryManager()
        manager._warn_if_mthds_version_unsatisfied(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
            mthds_version_constraint=">>>garbage",
            package_address="github.com/org/pkg",
        )

        mock_log.warning.assert_called_once()
        assert mock_log.warning.call_args.args == ("The MTHDS version constraint of a package could not be parsed",)
        fields = mock_log.warning.call_args.kwargs["fields"]
        assert fields["package_address"] == "github.com/org/pkg"
        assert fields["mthds_version_constraint"] == ">>>garbage"
        assert fields[ERROR_TYPE_FIELD]
        assert fields[ERROR_MESSAGE_FIELD]

    def test_warning_emitted_for_dependency_mthds_version(self, mocker: MockerFixture, tmp_path: Path) -> None:
        """Warning emitted when a dependency manifest has unsatisfied mthds_version."""
        mocker.patch("pipelex.libraries.library_manager.MTHDS_STANDARD_VERSION", "1.0.0")
        mock_log = mocker.patch("pipelex.libraries.library_manager.log")

        # Create a minimal .mthds file so the interpreter can parse it
        mthds_file = tmp_path / "dep.mthds"
        mthds_file.write_text('domain = "dep_domain"\n')

        dep_manifest = MethodsManifest(
            address="github.com/org/dep-pkg",
            version="1.0.0",
            description="A dependency",
            mthds_version="^2.0.0",
        )
        resolved_dep = ResolvedDependency(
            alias="dep_alias",
            address="github.com/org/dep-pkg",
            manifest=dep_manifest,
            package_root=tmp_path,
            mthds_files=[mthds_file],
            exported_pipe_codes=None,
        )

        manager = LibraryManager()
        library = LibraryFactory.make_empty()

        manager._load_single_dependency(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
            library=library,
            library_id="dependency-test",
            package_address="github.com/org/dep-pkg",
            resolved_dep=resolved_dep,
        )

        # Verify a version warning was emitted for the dependency address
        warning_fields = [call_args.kwargs.get("fields", {}) for call_args in mock_log.warning.call_args_list]
        dep_version_warnings = [
            fields
            for fields in warning_fields
            if fields.get("package_address") == "github.com/org/dep-pkg" and fields.get("mthds_version_constraint") == "^2.0.0"
        ]
        assert len(dep_version_warnings) >= 1
