from pathlib import Path

import pytest

from pipelex.core.memory.exceptions import WorkingMemoryNewFileError
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory


class TestWorkingMemoryNewFilePath:
    def test_each_call_gives_a_new_path_in_the_directory(self, tmp_path: Path) -> None:
        memory = WorkingMemoryFactory.make_empty().with_returned_files_directory(directory=tmp_path)

        first = memory.new_file_path(name="budget.xlsx")
        second = memory.new_file_path(name="budget.xlsx")

        assert first != second
        assert first.name == second.name == "budget.xlsx"
        assert first.parent.parent == tmp_path
        assert not first.exists()

    def test_a_memory_given_no_directory_refuses(self) -> None:
        with pytest.raises(WorkingMemoryNewFileError):
            WorkingMemoryFactory.make_empty().new_file_path(name="budget.xlsx")

    @pytest.mark.parametrize("name", ["../budget.xlsx", "sub/budget.xlsx", "a\\b.xlsx", "..", " "])
    def test_a_name_holding_a_path_or_nothing_is_refused(self, tmp_path: Path, name: str) -> None:
        memory = WorkingMemoryFactory.make_empty().with_returned_files_directory(directory=tmp_path)

        with pytest.raises(WorkingMemoryNewFileError):
            memory.new_file_path(name=name)
