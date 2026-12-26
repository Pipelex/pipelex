import inspect
import sys
import types
from pathlib import Path

import pytest
from kajson.class_registry import ClassRegistry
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

    @pytest.mark.parametrize(
        ("base_class", "expected_names"),
        [(BaseModel, {"ScannedModel"}), (None, {"ScannedModel", "ScannedPlain"})],
    )
    def test_the_classes_of_a_real_file_are_registered(
        self, mocker: MockerFixture, tmp_path: Path, base_class: type[BaseModel] | None, expected_names: set[str]
    ):
        """The classes a file defines reach the registry, narrowed to the base class when one is given."""
        file_path = tmp_path / "scanned_module.py"
        file_path.write_text(
            "from pydantic import BaseModel\n\n\nclass ScannedModel(BaseModel):\n    pass\n\n\nclass ScannedPlain:\n    pass\n",
            encoding="utf-8",
        )
        registry = ClassRegistry()
        mocker.patch("pipelex.system.registries.class_registry_utils.get_class_registry", return_value=registry)

        ClassRegistryUtils.register_classes_in_file(file_path=file_path, base_class=base_class, is_include_imported=False)

        assert set(registry.get_classes_dict()) == expected_names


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
