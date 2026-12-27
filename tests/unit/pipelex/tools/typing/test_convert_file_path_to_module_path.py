import os
from pathlib import Path

import pytest

from pipelex.tools.typing.module_inspector import (
    convert_file_path_to_module_path,
)


class TestConvertFilePathToModulePath:
    def test_simple_relative_path(self):
        """Test conversion of a simple relative path."""
        result = convert_file_path_to_module_path(Path("test_module.py"))
        # Should convert to absolute path and replace separators with underscores
        assert result.endswith("test_module")
        assert ".py" not in result
        assert result.replace("_", "").replace(os.sep, "").isalnum()

    def test_absolute_path(self, tmp_path: Path):
        """Test conversion of an absolute path."""
        file_path = str(tmp_path / "test_file.py")
        result = convert_file_path_to_module_path(Path(file_path))
        # Should contain the temp path components with separators replaced
        assert "test_file" in result
        assert ".py" not in result
        assert "/" not in result
        assert "\\" not in result

    def test_nested_path(self, tmp_path: Path):
        """Test conversion of a nested path."""
        file_path = str(tmp_path / "subdir" / "nested" / "module.py")
        result = convert_file_path_to_module_path(Path(file_path))
        assert "module" in result
        assert "subdir" in result
        assert "nested" in result
        assert ".py" not in result
        assert "/" not in result
        assert "\\" not in result

    @pytest.mark.parametrize(
        ("path", "expected_parts"),
        [
            pytest.param("my-special.module.py", ["my", "special", "module"], id="hyphen_and_dot"),
            pytest.param("my module.py", ["my", "module"], id="space"),
            pytest.param("my-file@name#test.py", ["my", "file", "name", "test"], id="several_special_characters"),
            pytest.param("dir.name/module.py", ["dir", "name", "module"], id="dot_in_directory"),
            pytest.param("modülé.py", ["modülé"], id="unicode_letters_are_kept"),
            # Resolved to an absolute path first, so the name holds the current directory's components.
            pytest.param(".py", [], id="extension_alone"),
            pytest.param("my.module.test.py", ["my", "module", "test"], id="several_dots"),
            pytest.param("C:\\Users\\test\\module.py", ["Users", "test", "module"], id="windows_style_path"),
            pytest.param("simple.py", ["simple"], id="simple"),
            pytest.param("path/to/module.py", ["path", "to", "module"], id="nested"),
            pytest.param("my-module.py", ["my", "module"], id="hyphen"),
            pytest.param("my_module_123.py", ["my_module_123"], id="underscores_and_digits"),
            pytest.param("123module.py", ["123module"], id="leading_digits"),
            pytest.param("123_module.py", ["123_module"], id="leading_digits_and_underscore"),
            pytest.param("special@chars#here.py", ["special", "chars", "here"], id="at_and_hash"),
        ],
    )
    def test_result_is_a_valid_identifier_keeping_its_parts(self, path: str, expected_parts: list[str]):
        """Test that every character an identifier cannot hold becomes an underscore, and the rest of the path is kept."""
        result = convert_file_path_to_module_path(Path(path))

        assert result[0].isalpha() or result[0] == "_"
        assert all(char.isalnum() or char == "_" for char in result)
        assert not result.endswith("_py")
        for part in expected_parts:
            assert part in result

    def test_consistent_results_for_same_path(self):
        """Test that the same path produces the same result."""
        path = "test/module.py"
        result1 = convert_file_path_to_module_path(Path(path))
        result2 = convert_file_path_to_module_path(Path(path))
        assert result1 == result2

    def test_different_paths_produce_different_results(self, tmp_path: Path):
        """Test that different absolute paths produce different results."""
        path1 = str(tmp_path / "module1.py")
        path2 = str(tmp_path / "module2.py")
        result1 = convert_file_path_to_module_path(Path(path1))
        result2 = convert_file_path_to_module_path(Path(path2))
        assert result1 != result2

    def test_uses_absolute_path(self, tmp_path: Path):
        """Test that the function converts to absolute path."""
        # Create a temporary directory and file
        test_dir = tmp_path / "testdir"
        test_dir.mkdir()
        original_cwd = os.getcwd()
        try:
            # Change to test directory
            os.chdir(test_dir)
            # Use relative path
            result = convert_file_path_to_module_path(Path("relative_module.py"))
            # Result should contain the absolute path components
            assert str(test_dir).replace(os.sep, "_") in result or "testdir" in result
        finally:
            # Restore original directory
            os.chdir(original_cwd)

    def test_long_path(self, tmp_path: Path):
        """Test conversion of a very long path."""
        # Create a deeply nested path
        long_path = tmp_path
        for i in range(10):
            long_path /= f"dir{i}"
        file_path = str(long_path / "module.py")
        result = convert_file_path_to_module_path(Path(file_path))
        # Should contain elements from all directory levels
        assert "dir0" in result
        assert "dir9" in result
        assert "module" in result
        assert ".py" not in result

    def test_preserves_uniqueness(self, tmp_path: Path):
        """Test that different paths with similar names produce unique results."""
        path1 = str(tmp_path / "dir1" / "module.py")
        path2 = str(tmp_path / "dir2" / "module.py")
        result1 = convert_file_path_to_module_path(Path(path1))
        result2 = convert_file_path_to_module_path(Path(path2))
        # Even though they have the same filename, full paths should differ
        assert result1 != result2
        assert "dir1" in result1
        assert "dir2" in result2
