import inspect
import sys
import types
from pathlib import Path

from pydantic import BaseModel
from pytest_mock import MockerFixture

from pipelex.system.registries.class_registry_utils import ClassRegistryUtils


class TestClassRegistryUtilsUnit:
    """Unit tests for ClassRegistryUtils using mocks."""

    def test_register_classes_in_file(self, mocker: MockerFixture):
        """Test registering classes from a Python file."""
        # Mock the module utilities to avoid complex file operations
        mock_module = mocker.MagicMock()
        mock_module.__name__ = "test_module"

        # Mock the functions at the location where they're imported in ClassRegistryUtils
        mock_import = mocker.patch(
            "pipelex.system.registries.class_registry_utils.import_module_from_file",
            return_value=mock_module,
        )
        mock_find = mocker.patch(
            "pipelex.system.registries.class_registry_utils.find_classes_in_module",
            return_value=[str, int],
        )

        # Mock the global class registry
        mock_registry = mocker.MagicMock()
        mocker.patch(
            "pipelex.system.registries.class_registry_utils.get_class_registry",
            return_value=mock_registry,
        )

        ClassRegistryUtils.register_classes_in_file(file_path=Path("/fake/path.py"), base_class=None, is_include_imported=False)

        # Verify the mocked functions were called correctly
        mock_import.assert_called_once_with(Path("/fake/path.py"))
        mock_find.assert_called_once_with(module=mock_module, base_class=None, include_imported=False)

        # Verify classes were registered with the global registry
        mock_registry.register_classes.assert_called_once_with(classes=[str, int])

    def test_register_classes_in_folder_unit(self, mocker: MockerFixture):
        """Unit test for registering classes from a folder using mocks."""
        # Mock get_config to return excluded_dirs
        mock_config = mocker.MagicMock()
        mock_config.interpreter.scan.excluded_dirs = ["__pycache__", ".git"]
        mocker.patch("pipelex.system.registries.class_registry_utils.get_config", return_value=mock_config)

        # Mock the file finding and registration
        mock_files = [Path("/fake/file1.py"), Path("/fake/file2.py")]
        mock_find_files = mocker.patch(
            "pipelex.system.registries.class_registry_utils.find_files_in_dir",
            return_value=mock_files,
        )
        mock_register_file = mocker.patch.object(ClassRegistryUtils, "register_classes_in_file")

        ClassRegistryUtils.register_classes_in_folder(
            folder_path=Path("/fake/folder"),
            base_class=BaseModel,
            is_recursive=True,
            is_include_imported=False,
        )

        # Verify find_files_in_dir was called correctly
        mock_find_files.assert_called_once_with(
            dir_path=Path("/fake/folder"),
            pattern="*.py",
            is_recursive=True,
            excluded_dirs=["__pycache__", ".git"],
        )

        # Verify register_classes_in_file was called for each file
        assert mock_register_file.call_count == 2
        mock_register_file.assert_any_call(file_path=Path("/fake/file1.py"), base_class=BaseModel, is_include_imported=False)
        mock_register_file.assert_any_call(file_path=Path("/fake/file2.py"), base_class=BaseModel, is_include_imported=False)


class _ScanBase(BaseModel):
    pass


class _ScannedSubclass(_ScanBase):
    pass


class TestAutoRegisterKeepsModuleScans:
    """`auto_register_all_subclasses` inspects each module once, and registers every class found in each registry."""

    def test_a_second_scan_inspects_only_new_modules_and_registers_everything(self, mocker: MockerFixture):
        first_registry = mocker.MagicMock()
        first_registry.has_class.return_value = False
        mocker.patch("pipelex.system.registries.class_registry_utils.get_class_registry", return_value=first_registry)
        ClassRegistryUtils.auto_register_all_subclasses(base_class=_ScanBase)
        first_registry.register_class.assert_any_call(_ScannedSubclass)

        new_module = types.ModuleType("pipelex_test_scan_new_module")
        new_subclass = type("NewScannedSubclass", (_ScanBase,), {"__module__": new_module.__name__})
        new_module.NewScannedSubclass = new_subclass  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]
        mocker.patch.dict(sys.modules, {new_module.__name__: new_module})

        second_registry = mocker.MagicMock()
        second_registry.has_class.return_value = False
        mocker.patch("pipelex.system.registries.class_registry_utils.get_class_registry", return_value=second_registry)
        getmembers_spy = mocker.spy(inspect, "getmembers")
        ClassRegistryUtils.auto_register_all_subclasses(base_class=_ScanBase)

        # Only the module imported since the first scan is inspected, and every class reaches the new registry.
        inspected = [call.args[0] for call in getmembers_spy.call_args_list]
        assert new_module in inspected
        assert sys.modules[__name__] not in inspected
        second_registry.register_class.assert_any_call(_ScannedSubclass)
        second_registry.register_class.assert_any_call(new_subclass)
