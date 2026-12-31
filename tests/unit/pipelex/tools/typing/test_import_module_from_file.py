import importlib.machinery
import sys
from pathlib import Path

import pytest

from pipelex.tools.typing import module_inspector
from pipelex.tools.typing.exceptions import ModuleFileError
from pipelex.tools.typing.module_inspector import drop_module_dirs_inserted_under, import_module_from_file
from tests.helpers.cached_bytecode import write_unchecked_cached_module


@pytest.mark.usefixtures("cleanup_sys_modules")
class TestImportModuleFromFile:
    def test_import_valid_python_file(self, tmp_path: Path):
        """Test importing a valid Python file."""
        test_file_path = tmp_path / "test_module_valid.py"
        test_file_path.write_text("""
def test_function():
    return "test_value"

class TestClass:
    pass
""")
        module = import_module_from_file(test_file_path)
        assert hasattr(module, "test_function")
        assert hasattr(module, "TestClass")
        assert module.test_function() == "test_value"

    def test_import_non_python_file_raises_error(self, tmp_path: Path):
        """Test that importing a non-Python file raises ModuleFileError."""
        test_file_path = tmp_path / "test_file.txt"
        test_file_path.write_text("This is not Python code")
        with pytest.raises(ModuleFileError) as excinfo:
            import_module_from_file(test_file_path)
        assert "is not a Python file" in str(excinfo.value)

    def test_import_nonexistent_file_raises_error(self, tmp_path: Path):
        """Test that importing a nonexistent file raises FileNotFoundError."""
        nonexistent_file_path = tmp_path / "nonexistent.py"
        with pytest.raises(FileNotFoundError):
            import_module_from_file(nonexistent_file_path)

    def test_import_file_with_syntax_error_raises_error(self, tmp_path: Path):
        """Test that importing a file with syntax errors raises SyntaxError."""
        test_file_path = tmp_path / "syntax_error.py"
        test_file_path.write_text("""
def test_function(
    return "missing closing parenthesis"
""")
        with pytest.raises(SyntaxError):
            import_module_from_file(test_file_path)

    def test_import_file_with_import_error_raises_error(self, tmp_path: Path):
        """Test that importing a file with import errors raises ImportError."""
        test_file_path = tmp_path / "import_error.py"
        test_file_path.write_text("""
import nonexistent_module
""")
        with pytest.raises(ImportError):
            import_module_from_file(test_file_path)

    def test_module_added_to_sys_modules(self, tmp_path: Path):
        """Test that imported module is added to sys.modules."""
        test_file_path = tmp_path / "test_module_sys.py"
        test_file_path.write_text("""
def test_function():
    return "test_value"
""")
        module = import_module_from_file(test_file_path)
        # The module name is derived from the full file path
        module_name = module.__name__
        assert module_name.endswith("test_module_sys")
        assert module_name in sys.modules
        assert sys.modules[module_name] is module

    def test_two_files_of_one_name_in_two_folders_are_two_modules(self, tmp_path: Path) -> None:
        """A module is named by its file's full path, so a second file of the same name is not answered with the first one's module."""
        file_paths = [tmp_path / "nested" / folder / "same_name.py" for folder in ("first", "second")]
        for file_path in file_paths:
            file_path.parent.mkdir(parents=True)
            file_path.write_text(f'FOLDER = "{file_path.parent.name}"\n', encoding="utf-8")

        modules = [import_module_from_file(file_path) for file_path in file_paths]

        assert [module.FOLDER for module in modules] == ["first", "second"]

    def test_a_module_and_the_ones_it_imports_from_its_folder_run_from_their_source(self, tmp_path: Path) -> None:
        """A helper module, a package's module and a module of a folder without `__init__.py`, each with a cached file of its own beside it."""
        modules = {
            "source_probe_helper.py": "source_probe_helper",
            "source_probe_package/__init__.py": "source_probe_package",
            "source_probe_package/rates.py": "source_probe_package.rates",
            "source_probe_folder/totals.py": "source_probe_folder.totals",
        }
        for module_file in modules:
            source_path = tmp_path / module_file
            source_path.parent.mkdir(exist_ok=True)
            source_path.write_text('ORIGIN = "source"\n', encoding="utf-8")
            write_unchecked_cached_module(source_path=source_path, cached_source='ORIGIN = "cached"\n')
        shapes_path = tmp_path / "source_probe_shapes.py"
        imports = "".join(f"import {module_name}\n" for module_name in modules.values())
        origins = ", ".join(f"{module_name}.ORIGIN" for module_name in modules.values())
        shapes_path.write_text(f'{imports}ORIGINS = ["source", {origins}]\n', encoding="utf-8")
        write_unchecked_cached_module(source_path=shapes_path, cached_source='ORIGINS = ["cached"]\n')
        cached_files = {cached_path: cached_path.read_bytes() for cached_path in tmp_path.rglob("*.pyc")}

        assert import_module_from_file(shapes_path).ORIGINS == ["source"] * 5
        assert {cached_path: cached_path.read_bytes() for cached_path in tmp_path.rglob("*.pyc")} == cached_files

    def test_a_folder_already_on_the_import_path_runs_from_its_source_and_stays_there(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """A folder `PYTHONPATH` lists, say: its modules run from their source, and its entry stays."""
        folder = str(tmp_path.resolve())
        monkeypatch.setattr(sys, "path", [folder, *sys.path])
        helper_path = tmp_path / "source_probe_on_path_helper.py"
        helper_path.write_text('ORIGIN = "source"\n', encoding="utf-8")
        write_unchecked_cached_module(source_path=helper_path, cached_source='ORIGIN = "cached"\n')
        shapes_path = tmp_path / "source_probe_on_path_shapes.py"
        shapes_path.write_text("from source_probe_on_path_helper import ORIGIN\n", encoding="utf-8")

        assert import_module_from_file(shapes_path).ORIGIN == "source"

        drop_module_dirs_inserted_under(directory=tmp_path.resolve())
        assert folder in sys.path

    def test_a_folder_listed_first_through_a_link_runs_from_its_source(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """The import path finds the helper under the link's name, which is the same file as the folder's."""
        folder = tmp_path.resolve() / "folder"
        folder.mkdir()
        link = tmp_path.resolve() / "link"
        link.symlink_to(folder, target_is_directory=True)
        monkeypatch.setattr(sys, "path", [str(link), str(folder), *sys.path])
        helper_path = folder / "source_probe_linked_helper.py"
        helper_path.write_text('ORIGIN = "source"\n', encoding="utf-8")
        write_unchecked_cached_module(source_path=helper_path, cached_source='ORIGIN = "cached"\n')
        shapes_path = folder / "source_probe_linked_shapes.py"
        shapes_path.write_text("from source_probe_linked_helper import ORIGIN\n", encoding="utf-8")

        assert import_module_from_file(shapes_path).ORIGIN == "source"

    def test_a_virtual_environment_beneath_the_folder_keeps_its_own_loader(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        site_packages = tmp_path / ".venv" / "site-packages"
        site_packages.mkdir(parents=True)
        (site_packages / "source_probe_installed.py").write_text("X = 1\n", encoding="utf-8")
        (tmp_path / "source_probe_user.py").write_text("import source_probe_installed as installed\n", encoding="utf-8")
        monkeypatch.setattr(sys, "path", [*sys.path, str(site_packages)])

        module = import_module_from_file(tmp_path / "source_probe_user.py")

        assert type(module.installed.__loader__) is importlib.machinery.SourceFileLoader

    def test_the_finder_leaves_with_the_last_folder(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        # The folders earlier tests of the process imported from keep the finder in place, so this test starts from none.
        monkeypatch.setattr(module_inspector, "_source_only_dirs", [])
        monkeypatch.setattr(sys, "meta_path", [finder for finder in sys.meta_path if type(finder).__module__ != module_inspector.__name__])
        finders = list(sys.meta_path)
        (tmp_path / "source_probe_alone.py").write_text("X = 1\n", encoding="utf-8")
        import_module_from_file(tmp_path / "source_probe_alone.py")
        assert sys.meta_path != finders

        drop_module_dirs_inserted_under(directory=tmp_path.resolve())

        assert sys.meta_path == finders
