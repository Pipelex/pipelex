import inspect
import sys
import warnings
import weakref
from pathlib import Path
from types import ModuleType
from typing import Any

from pipelex import log
from pipelex.config import get_config
from pipelex.runtime_hub import get_class_registry
from pipelex.system.telemetry.otel_constants import OTelLogAttr
from pipelex.tools.log.error_fields import error_fields
from pipelex.tools.misc.file_utils import find_files_in_dir
from pipelex.tools.typing.exceptions import ModuleFileError
from pipelex.tools.typing.module_inspector import (
    find_classes_in_module,
    import_module_from_file,
    import_module_from_file_if_has_classes,
)


class ClassRegistryUtils:
    @classmethod
    def register_classes_in_file(
        cls,
        file_path: Path,
        *,
        base_class: type[Any] | None,
        is_include_imported: bool,
    ) -> None:
        """Processes a Python file to find and register classes."""
        module = import_module_from_file(file_path)

        # Find classes that match criteria
        classes_to_register = find_classes_in_module(
            module=module,
            base_class=base_class,
            include_imported=is_include_imported,
        )

        get_class_registry().register_classes(classes=classes_to_register)

    @classmethod
    def register_classes_in_folder(
        cls,
        folder_path: Path,
        *,
        base_class: type[Any] | None = None,
        is_recursive: bool = True,
        is_include_imported: bool = False,
        force_exclude_dirs: list[Path] | None = None,
    ) -> None:
        """Registers all classes in Python files within folders that are subclasses of base_class.
        If base_class is None, registers all classes.

        Args:
            folder_path: Path to folder containing Python files
            base_class: Optional base class to filter registerable classes
            is_recursive: Whether to search recursively in subdirectories
            is_include_imported: Whether to include classes imported from other modules
            force_exclude_dirs: List of absolute directory paths to exclude from scanning

        """
        python_files = find_files_in_dir(
            dir_path=folder_path,
            pattern="*.py",
            is_recursive=is_recursive,
            excluded_dirs=list(get_config().interpreter.scan.excluded_dirs)
            + [str(force_exclude_dir) for force_exclude_dir in (force_exclude_dirs or [])],
        )

        for python_file in python_files:
            cls.register_classes_in_file(
                file_path=python_file,
                base_class=base_class,
                is_include_imported=is_include_imported,
            )

    @classmethod
    def import_modules_in_folder(
        cls,
        folder_path: Path,
        *,
        is_recursive: bool = True,
        base_class_names: list[str] | None = None,
    ) -> None:
        """Import Python modules without registering their classes.

        This loads modules into sys.modules so their classes are available
        for discovery by auto_register_all_subclasses().

        If base_class_names is provided, uses AST parsing to first check if files
        contain relevant classes before importing them. This avoids executing module-level
        code in files that don't contain the classes you're looking for.

        Args:
            folder_path: Path to folder containing Python files
            is_recursive: Whether to search recursively in subdirectories
            base_class_names: Optional list of base class names (e.g. ["StructuredContent"]).
                            If provided, only imports files that contain classes inheriting
                            from these base classes. If None, imports all Python files.

        """
        python_files = find_files_in_dir(
            dir_path=folder_path,
            pattern="*.py",
            is_recursive=is_recursive,
            excluded_dirs=list(get_config().interpreter.scan.excluded_dirs),
        )

        for python_file in python_files:
            try:
                if base_class_names is not None:
                    # Use AST-based import to avoid executing modules without relevant classes
                    import_module_from_file_if_has_classes(
                        python_file,
                        base_class_names=base_class_names,
                    )
                else:
                    # Import all modules regardless of content
                    import_module_from_file(python_file)
            except ModuleFileError:
                # Expected: file validation issues (directories with .py extension, etc.)
                pass
            except ImportError:
                # Common: missing dependencies, circular imports, relative imports
                pass
            except SyntaxError as exc:
                # Potentially problematic: invalid Python syntax may indicate broken code
                log.warning(
                    "A Python file has a syntax error and was not imported", fields={OTelLogAttr.FILE_PATH: str(python_file), **error_fields(exc=exc)}
                )

    @classmethod
    def auto_register_all_subclasses(
        cls,
        base_class: type[Any],
    ) -> int:
        """Register in the active class registry every subclass of base_class that a loaded module holds.

        This enables auto-discovery of classes that are already in memory,
        making them available to concepts without explicit registration.

        Each module of `sys.modules` is inspected once per base class for the life of the module
        (`_module_subclasses`), so a load only inspects the modules imported since the last one, while every load
        registers every class found in its own registry, a library's registry being its own.

        Args:
            base_class: Base class to filter by (e.g., StructuredContent)

        Returns:
            Number of classes registered

        """
        registered_count = 0
        class_registry = get_class_registry()

        # Create a snapshot of modules to avoid "dictionary changed size during iteration" error
        # (inspect.getmembers can trigger imports which modify sys.modules)
        modules_snapshot = list(sys.modules.values())

        for module in modules_snapshot:
            for subclass in _module_subclasses(module=module, base_class=base_class):
                # Register if not already registered
                if not class_registry.has_class(name=subclass.__name__):
                    class_registry.register_class(subclass)
                    registered_count += 1

        return registered_count


# The subclasses each module holds, by base class, found by `_module_subclasses`. A module is weakly referenced, so its
# entry goes with it, and a module imported again is a new module, inspected again.
_MODULE_SUBCLASSES: "weakref.WeakKeyDictionary[ModuleType, dict[type[Any], tuple[type[Any], ...]]]" = weakref.WeakKeyDictionary()


def _module_subclasses(*, module: Any, base_class: type[Any]) -> tuple[type[Any], ...]:
    """The subclasses of base_class, base_class excluded, that a module holds among its attributes, in the order of their names.

    The answer for a module is kept for the life of the module, a module's classes being set once its import has run;
    a module still being imported is inspected each time and its answer not kept.
    """
    kept = _kept_module_subclasses(module=module).get(base_class)
    if kept is not None:
        return kept
    subclasses: list[type[Any]] = []
    try:
        # Suppress all warnings during inspection (deprecation warnings from dependencies)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            # Find all classes in this module
            for _, obj in inspect.getmembers(module, inspect.isclass):
                # Check if it's a subclass of base_class (but not the base_class itself)
                if obj is not base_class and issubclass(obj, base_class):
                    subclasses.append(obj)
    except (AttributeError, ImportError, TypeError):
        # Expected: some modules in sys.modules can't be inspected
        # - Built-in/native modules (ImportError)
        # - Modules without expected attributes (AttributeError)
        # - Non-module objects (TypeError)
        pass
    found = tuple(subclasses)
    module_spec = getattr(module, "__spec__", None)
    is_importing = bool(getattr(module_spec, "_initializing", False))
    if isinstance(module, ModuleType) and not is_importing:
        try:
            _MODULE_SUBCLASSES.setdefault(module, {})[base_class] = found
        except TypeError:
            # A module object that takes no weak reference, such as a cffi library's: inspected at every load.
            pass
    return found


def _kept_module_subclasses(*, module: Any) -> dict[type[Any], tuple[type[Any], ...]]:
    """The subclasses kept for a module by base class, none for an object that is not a module or takes no weak reference."""
    if not isinstance(module, ModuleType):
        return {}
    try:
        return _MODULE_SUBCLASSES.get(module) or {}
    except TypeError:
        return {}
