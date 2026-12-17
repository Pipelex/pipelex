from pathlib import Path

from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.pipe_operators.func.pipe_func_returned_files import RETURNED_FILE_URL_PREFIX, mark_returned_files
from tests.unit.pipelex.pipe_operators.pipe_func.returned_files_helpers import workbook_bytes

RECEIVED_URL = "pipelex-storage://org_abc/uploads/u1/budget.xlsx"


def _write(*, directory: Path, name: str, data: bytes) -> Path:
    path = directory / "a1" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class TestMarkReturnedFiles:
    def test_only_the_paths_inside_the_directory_are_made_relative(self, tmp_path: Path) -> None:
        path = _write(directory=tmp_path, name="budget.xlsx", data=workbook_bytes())
        written = DocumentContent(url=str(path))
        as_file_uri = DocumentContent(url=path.as_uri())
        received = DocumentContent(url=RECEIVED_URL)
        outside = DocumentContent(url=str(tmp_path.parent / "elsewhere.xlsx"))

        mark_returned_files(content=ListContent(items=[written, as_file_uri, received, outside]), directory=tmp_path)

        assert written.url == f"{RETURNED_FILE_URL_PREFIX}a1/budget.xlsx"
        assert as_file_uri.url == f"{RETURNED_FILE_URL_PREFIX}a1/budget.xlsx"
        assert received.url == RECEIVED_URL
        assert outside.url == str(tmp_path.parent / "elsewhere.xlsx")
