from io import BytesIO
from typing import Any
from uuid import uuid4

import httpx
import openpyxl
import pytest
from mthds.protocol.problem.registry import CoreCode
from pytest_mock import MockerFixture

from pipelex.base_exceptions import PipelexError
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.errors.problem import ProblemView
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.runtime_hub import get_storage_provider
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.registries.func_registry import pipe_func
from tests.unit.pipelex.tools.misc.served_response import served_response

# No `from __future__ import annotations`: the function a `PipeFunc` calls has its annotations read when it is bound.
_MODULE = "tests.integration.pipelex.pipes.operator.pipe_func.test_pipe_func_returns_files"
READ_SCOPE = "pipe_func_returns_files"
XLSX_MIME_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
CHOSEN_URL = "https://example.com/budgets/2026"

_MTHDS = f"""
domain = "returns_files"
description = "Steps whose functions return the files they built"

[pipe.add_a_row]
type = "PipeFunc"
description = "Add a row to the budget workbook and return the workbook"
inputs = {{ budget = "Document" }}
output = "Document"
function_name = "{_MODULE}.returns_files_add_a_row"

[pipe.count_rows]
type = "PipeFunc"
description = "Count the rows of the workbook"
inputs = {{ budget = "Document" }}
output = "Text"
function_name = "{_MODULE}.returns_files_count_rows"

[pipe.add_and_count]
type = "PipeSequence"
description = "Add a row to the workbook, then count the rows of the returned workbook"
inputs = {{ budget = "Document" }}
output = "Text"
steps = [{{ pipe = "add_a_row", result = "budget" }}, {{ pipe = "count_rows", result = "count" }}]

[pipe.return_a_foreign_address]
type = "PipeFunc"
description = "Return a document at an address the step was never given"
inputs = {{ budget = "Document" }}
output = "Document"
function_name = "{_MODULE}.returns_files_foreign_address"

[pipe.choose_an_address]
type = "PipeFunc"
description = "Choose the web address of the budget workbook"
inputs = {{ address = "Text" }}
output = "Document"
function_name = "{_MODULE}.returns_files_choose_an_address"

[pipe.choose_and_count]
type = "PipeSequence"
description = "Choose the web address of a workbook, then count the rows of the workbook it serves"
inputs = {{ address = "Text" }}
output = "Text"
steps = [{{ pipe = "choose_an_address", result = "budget" }}, {{ pipe = "count_rows", result = "count" }}]

[pipe.return_a_page]
type = "PipeFunc"
description = "Return an HTML page under a text name"
output = "Document"
function_name = "{_MODULE}.returns_files_a_page"
"""


@pipe_func()
def returns_files_add_a_row(working_memory: WorkingMemory) -> DocumentContent:
    document = working_memory.get_stuff_as_document(name="budget")
    workbook = openpyxl.load_workbook(working_memory.file_path(document))
    workbook.worksheets[0].append(["Food", 120])
    path = working_memory.new_file_path(name="budget filled.xlsx")
    workbook.save(path)
    return DocumentContent(url=str(path))


@pipe_func()
def returns_files_count_rows(working_memory: WorkingMemory) -> TextContent:
    workbook = openpyxl.load_workbook(working_memory.file_path(working_memory.get_stuff_as_document(name="budget")))
    return TextContent(text=str(workbook.worksheets[0].max_row))


@pipe_func()
def returns_files_foreign_address(working_memory: WorkingMemory) -> DocumentContent:  # ruff: ignore[unused-function-argument] - a PipeFunc's signature
    return DocumentContent(url="pipelex-storage://another_org/uploads/secret/budget.xlsx")


@pipe_func()
def returns_files_choose_an_address(working_memory: WorkingMemory) -> DocumentContent:
    return DocumentContent(url=working_memory.get_stuff_as_str(name="address"))


@pipe_func()
def returns_files_a_page(working_memory: WorkingMemory) -> DocumentContent:
    path = working_memory.new_file_path(name="notes.txt")
    path.write_text("<html><body>Hello</body></html>", encoding="utf-8")
    return DocumentContent(url=str(path))


def _workbook_bytes() -> bytes:
    workbook = openpyxl.Workbook()
    workbook.worksheets[0].append(["Rent", 900])
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


async def _workbook_url() -> str:
    return await get_storage_provider().store(
        data=_workbook_bytes(), key=f"{READ_SCOPE}/uploads/{uuid4().hex}/budget.xlsx", content_type=XLSX_MIME_TYPE
    )


async def _execute(*, pipe_code: str, inputs: dict[str, Any]) -> PipeOutput:
    protocol = PipelexMTHDSProtocol(
        storage_scope=f"{READ_SCOPE}/mt_returns_files/run_{uuid4().hex}", read_scope=READ_SCOPE, pipe_run_mode=PipeRunMode.LIVE
    )
    result = await protocol.execute(pipe_code=pipe_code, mthds_contents=[_MTHDS], inputs=inputs)
    return result.pipe_output


def _problem_of(error: PipelexError) -> tuple[str, dict[str, Any]]:
    problem = error.to_problem(view=ProblemView.CALLER)
    return problem.code, problem.params.model_dump(exclude_none=True) if problem.params else {}


@pytest.mark.asyncio(loop_scope="class")
class TestPipeFuncReturnsFiles:
    async def test_a_returned_workbook_is_stored_and_the_caller_opens_it(self) -> None:
        output = await _execute(pipe_code="add_a_row", inputs={"budget": DocumentContent(url=await _workbook_url())})

        document = output.main_stuff_as(content_type=DocumentContent)
        assert document.url.startswith(f"pipelex-storage://{READ_SCOPE}/mt_returns_files/")
        assert "/generated/" in document.url
        assert document.mime_type == XLSX_MIME_TYPE
        assert document.filename == "budget filled.xlsx"
        assert document.url.endswith("/budget-filled.xlsx")
        workbook = openpyxl.load_workbook(BytesIO(await get_storage_provider().load(uri=document.url)))
        assert [list(row) for row in workbook.worksheets[0].iter_rows(values_only=True)] == [["Rent", 900], ["Food", 120]]

    async def test_the_next_step_opens_the_returned_workbook(self) -> None:
        output = await _execute(pipe_code="add_and_count", inputs={"budget": DocumentContent(url=await _workbook_url())})

        assert output.main_stuff_as_str == "2"

    async def test_a_web_address_the_function_chose_is_the_run_s_output(self) -> None:
        output = await _execute(pipe_code="choose_an_address", inputs={"address": CHOSEN_URL})

        document = output.main_stuff_as(content_type=DocumentContent)
        assert document.url == CHOSEN_URL
        assert document.public_url == CHOSEN_URL

    async def test_the_next_step_reads_the_web_address_the_function_chose(self, mocker: MockerFixture) -> None:
        def serve(request: httpx.Request) -> httpx.Response:
            assert str(request.url) == CHOSEN_URL
            return served_response(content=_workbook_bytes(), headers={"Content-Type": XLSX_MIME_TYPE})

        mocker.patch("pipelex.tools.misc.file_fetch_utils.SsrfGuardedTransport", return_value=httpx.MockTransport(serve))

        output = await _execute(pipe_code="choose_and_count", inputs={"address": CHOSEN_URL})

        assert output.main_stuff_as_str == "1"

    async def test_the_next_step_is_refused_a_private_address_the_function_chose(self) -> None:
        with pytest.raises(PipelexError) as exc_info:
            await _execute(pipe_code="choose_and_count", inputs={"address": "http://169.254.169.254/latest/meta-data/"})

        assert "private" in str(exc_info.value)

    async def test_an_address_the_step_was_not_given_fails_it_naming_the_field(self) -> None:
        with pytest.raises(PipelexError) as exc_info:
            await _execute(pipe_code="return_a_foreign_address", inputs={"budget": DocumentContent(url=await _workbook_url())})

        code, params = _problem_of(exc_info.value)
        assert code == CoreCode.PIPE_OUTPUT_INVALID
        assert params["fields"] == ["url"]
        assert params["pipe"] == "returns_files.return_a_foreign_address"

    async def test_an_html_page_under_a_text_name_is_refused(self) -> None:
        with pytest.raises(PipelexError) as exc_info:
            await _execute(pipe_code="return_a_page", inputs={})

        code, params = _problem_of(exc_info.value)
        assert code == CoreCode.PIPE_OUTPUT_INVALID
        assert params["fields"] == ["url"]
