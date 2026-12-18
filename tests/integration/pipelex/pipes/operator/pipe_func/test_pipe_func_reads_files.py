import asyncio
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from urllib.request import url2pathname
from uuid import uuid4

import openpyxl
import pytest
from mthds.protocol.problem.registry import CoreCode
from PIL import Image

from pipelex.base_exceptions import PipelexError
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.errors.problem import ProblemView
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.runtime_hub import get_storage_provider
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.registries.func_registry import pipe_func

# No `from __future__ import annotations`: the function a `PipeFunc` calls has its annotations read when it is bound.
_MODULE = "tests.integration.pipelex.pipes.operator.pipe_func.test_pipe_func_reads_files"
READ_SCOPE = "pipe_func_reads_files"

_MTHDS = f"""
domain = "reads_files"
description = "Steps whose functions open the files of their inputs"

[concept.Claim]
description = "A claim and its proofs"
[concept.Claim.structure]
title = {{ type = "text", description = "The title", required = true }}
photo = {{ type = "concept", concept_ref = "native.Image", description = "The photo", required = true }}

[pipe.read_workbook]
type = "PipeFunc"
description = "Read the first cell of the workbook"
inputs = {{ budget = "Document" }}
output = "Text"
function_name = "{_MODULE}.reads_files_read_workbook"

[pipe.measure_claims]
type = "PipeFunc"
description = "Measure the photo of each claim"
inputs = {{ claims = "Claim[]" }}
output = "Text"
function_name = "{_MODULE}.reads_files_measure_claims"

[pipe.pass_along]
type = "PipeFunc"
description = "Return the document it was given, after opening it"
inputs = {{ budget = "Document" }}
output = "Document"
function_name = "{_MODULE}.reads_files_pass_along"

[pipe.read_undeclared]
type = "PipeFunc"
description = "Open a document the step does not declare"
inputs = {{ photo = "Image" }}
output = "Text"
function_name = "{_MODULE}.reads_files_read_workbook"

[pipe.read_beside_undeclared]
type = "PipeSequence"
description = "Open the workbook in a step that declares it, then in one that does not"
inputs = {{ photo = "Image", budget = "Document" }}
output = "Text"
steps = [{{ pipe = "read_workbook", result = "cell" }}, {{ pipe = "read_undeclared", result = "cell_again" }}]

[pipe.lose_the_file]
type = "PipeFunc"
description = "Delete the stored file of the document, as a file removed while a run goes on"
inputs = {{ budget = "Document" }}
output = "Text"
function_name = "{_MODULE}.reads_files_lose_the_file"

[pipe.read_a_missing_file]
type = "PipeSequence"
description = "Read a document whose file was deleted after the run started"
inputs = {{ budget = "Document" }}
output = "Text"
steps = [{{ pipe = "lose_the_file", result = "lost" }}, {{ pipe = "read_workbook", result = "cell" }}]

[pipe.read_twice]
type = "PipeParallel"
description = "Read one document in two steps at once"
inputs = {{ budget = "Document" }}
output = "Composite"
add_each_output = true
branches = [
  {{ pipe = "overwrite_one", result = "first" }},
  {{ pipe = "overwrite_two", result = "second" }},
]

[pipe.overwrite_one]
type = "PipeFunc"
description = "Overwrite its copy, wait for the other step, and read it again"
inputs = {{ budget = "Document" }}
output = "Text"
function_name = "{_MODULE}.reads_files_overwrite_one"

[pipe.overwrite_two]
type = "PipeFunc"
description = "Overwrite its copy, wait for the other step, and read it again"
inputs = {{ budget = "Document" }}
output = "Text"
function_name = "{_MODULE}.reads_files_overwrite_two"
"""

# The paths the functions were given, for a test to find them deleted once the run is over.
_GIVEN_PATHS: list[Path] = []
# Set by each of the two parallel steps once it has overwritten its own copy.
_OVERWRITTEN: dict[str, asyncio.Event] = {}


@pipe_func()
def reads_files_read_workbook(working_memory: WorkingMemory) -> TextContent:
    path = working_memory.file_path(working_memory.get_stuff_as_document(name="budget"))
    _GIVEN_PATHS.append(path)
    workbook = openpyxl.load_workbook(path)
    return TextContent(text=f"{path.suffix}:{workbook.worksheets[0]['A1'].value}")


@pipe_func()
def reads_files_measure_claims(working_memory: WorkingMemory) -> TextContent:
    sizes: list[str] = []
    for claim in working_memory.get_stuff_as_list(name="claims", item_type=StructuredContent).items:
        photo_content = getattr(claim, "photo")  # ruff: ignore[get-attr-with-constant] - the class is generated from the method
        with Image.open(working_memory.file_path(photo_content)) as photo:
            sizes.append(f"{photo.width}x{photo.height}")
    return TextContent(text=",".join(sizes))


@pipe_func()
def reads_files_pass_along(working_memory: WorkingMemory) -> DocumentContent:
    document = working_memory.get_stuff_as_document(name="budget")
    _GIVEN_PATHS.append(working_memory.file_path(document))
    return document


@pipe_func()
async def reads_files_lose_the_file(working_memory: WorkingMemory) -> TextContent:
    # The local storage the tests use names each stored file by its local path.
    stored_file_url = await get_storage_provider().public_url(uri=working_memory.get_stuff_as_document(name="budget").url)
    assert stored_file_url is not None
    Path(url2pathname(str(urlsplit(stored_file_url).path))).unlink()
    return TextContent(text="lost")


async def _overwrite_and_read(*, working_memory: WorkingMemory, name: str, other: str) -> TextContent:
    path = working_memory.file_path(working_memory.get_stuff_as_document(name="budget"))
    _GIVEN_PATHS.append(path)
    path.write_text(name, encoding="utf-8")
    _OVERWRITTEN[name].set()
    await asyncio.wait_for(_OVERWRITTEN[other].wait(), timeout=20)
    return TextContent(text=path.read_text(encoding="utf-8"))


@pipe_func()
async def reads_files_overwrite_one(working_memory: WorkingMemory) -> TextContent:
    return await _overwrite_and_read(working_memory=working_memory, name="one", other="two")


@pipe_func()
async def reads_files_overwrite_two(working_memory: WorkingMemory) -> TextContent:
    return await _overwrite_and_read(working_memory=working_memory, name="two", other="one")


async def _store(*, data: bytes, name: str, content_type: str) -> str:
    return await get_storage_provider().store(data=data, key=f"{READ_SCOPE}/uploads/{uuid4().hex}/{name}", content_type=content_type)


async def _workbook_url() -> str:
    workbook = openpyxl.Workbook()
    workbook.worksheets[0]["A1"] = "Rent"
    buffer = BytesIO()
    workbook.save(buffer)
    return await _store(data=buffer.getvalue(), name="budget.xlsx", content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


async def _photo_url(*, width: int, height: int) -> str:
    buffer = BytesIO()
    Image.new("RGB", (width, height)).save(buffer, format="PNG")
    return await _store(data=buffer.getvalue(), name="photo.png", content_type="image/png")


async def _execute(*, pipe_code: str, inputs: dict[str, Any]) -> PipeOutput:
    protocol = PipelexMTHDSProtocol(
        storage_scope=f"{READ_SCOPE}/mt_reads_files/run_{uuid4().hex}", read_scope=READ_SCOPE, pipe_run_mode=PipeRunMode.LIVE
    )
    result = await protocol.execute(pipe_code=pipe_code, mthds_contents=[_MTHDS], inputs=inputs)
    return result.pipe_output


@pytest.fixture(autouse=True)
def forget_previous_calls() -> None:
    _GIVEN_PATHS.clear()
    _OVERWRITTEN.clear()


@pytest.mark.asyncio(loop_scope="class")
class TestPipeFuncReadsFiles:
    async def test_a_function_opens_a_workbook(self) -> None:
        output = await _execute(pipe_code="read_workbook", inputs={"budget": DocumentContent(url=await _workbook_url())})

        assert output.main_stuff_as_str == ".xlsx:Rent"
        assert len(_GIVEN_PATHS) == 1
        assert not _GIVEN_PATHS[0].exists()

    async def test_a_function_opens_the_images_nested_in_its_input(self) -> None:
        claims = [
            {"title": "roof", "photo": {"url": await _photo_url(width=30, height=20)}},
            {"title": "door", "photo": {"url": await _photo_url(width=7, height=9)}},
        ]

        output = await _execute(pipe_code="measure_claims", inputs={"claims": {"concept": "reads_files.Claim", "content": claims}})

        assert output.main_stuff_as_str == "30x20,7x9"

    async def test_a_returned_document_keeps_its_own_url(self) -> None:
        output = await _execute(pipe_code="pass_along", inputs={"budget": DocumentContent(url=await _workbook_url())})

        document = output.main_stuff_as(content_type=DocumentContent)
        assert document.url.startswith("pipelex-storage://")
        assert await get_storage_provider().load(uri=document.url)
        assert not _GIVEN_PATHS[0].exists()

    async def test_two_parallel_steps_reading_one_document_each_have_their_copy(self) -> None:
        _OVERWRITTEN.update({"one": asyncio.Event(), "two": asyncio.Event()})

        output = await _execute(pipe_code="read_twice", inputs={"budget": DocumentContent(url=await _workbook_url())})

        assert output.working_memory.get_stuff_as_str("first") == "one"
        assert output.working_memory.get_stuff_as_str("second") == "two"
        assert len(set(_GIVEN_PATHS)) == 2
        assert not any(path.exists() for path in _GIVEN_PATHS)

    async def test_a_file_of_an_undeclared_input_is_refused_and_says_so(self) -> None:
        inputs = {"budget": DocumentContent(url=await _workbook_url()), "photo": ImageContent(url=await _photo_url(width=1, height=1))}

        with pytest.raises(PipelexError) as exc_info:
            await _execute(pipe_code="read_beside_undeclared", inputs=inputs)

        assert exc_info.value.to_problem(view=ProblemView.CALLER).code == CoreCode.PIPE_FUNCTION_RAISED
        causes: list[str] = []
        cause: BaseException | None = exc_info.value
        while cause is not None:
            causes.append(str(cause))
            cause = cause.__cause__
        assert any("none of the inputs the PipeFunc step declares" in text for text in causes)

    async def test_a_missing_file_fails_the_step_before_its_function_runs(self) -> None:
        with pytest.raises(PipelexError) as exc_info:
            await _execute(pipe_code="read_a_missing_file", inputs={"budget": DocumentContent(url=await _workbook_url())})

        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.INPUT_REFERENCE_NOT_FOUND
        assert problem.params is not None
        assert problem.params.model_dump(exclude_none=True)["input"] == "budget"
        assert problem.location is not None
        assert problem.location.pipe == "read_workbook"
        assert _GIVEN_PATHS == []
