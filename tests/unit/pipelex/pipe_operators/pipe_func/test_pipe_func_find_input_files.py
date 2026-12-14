from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.pipe_operators.func.pipe_func_input_files import (
    find_input_files,
)
from tests.unit.pipelex.pipe_operators.pipe_func.input_files_helpers import memory_holding


class TestFindInputFiles:
    def test_the_files_of_the_declared_inputs_and_no_other(self) -> None:
        memory = memory_holding(
            report=DocumentContent(url="https://files.example.com/report.pdf"),
            annexes=ListContent(items=[DocumentContent(url="https://files.example.com/annex.pdf")]),
            undeclared=DocumentContent(url="https://files.example.com/undeclared.pdf"),
        )

        files = find_input_files(working_memory=memory, input_names=["report", "annexes", "absent_optional"])

        assert [(file.input_name, file.field) for file in files] == [("report", "report"), ("annexes", "annexes[0]")]

    def test_a_url_several_values_name_is_found_once(self) -> None:
        url = "https://files.example.com/report.pdf"
        memory = memory_holding(report=DocumentContent(url=url), copies=ListContent(items=[DocumentContent(url=url, title="The copy")]))

        assert [file.field for file in find_input_files(working_memory=memory, input_names=["report", "copies"])] == ["report"]
