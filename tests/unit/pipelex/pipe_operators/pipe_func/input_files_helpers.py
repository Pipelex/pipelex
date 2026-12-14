import asyncio
import threading
import zipfile
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path
from typing import Any

import openpyxl

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.file_content import FileContent
from pipelex.core.stuffs.stuff import Stuff
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.errors.problem import PipelexProblem
from pipelex.pipe_operators.func.pipe_func_input_files import (
    INPUT_FILE_THREADS,
    InputFileToRead,
    PipeFuncInputFilesManifest,
    write_input_files,
)
from pipelex.tools.misc.filetype_utils import FILE_HEAD_NB_BYTES
from pipelex.tools.storage.in_memory_storage_provider import InMemoryStorageProvider

READ_SCOPE = "org_abc"
STORAGE_URI_SCHEME = "pipelex-storage://"
FETCH_TARGET = "pipelex.tools.uri.uri_bytes.fetch_file_and_content_type_from_url_httpx"
XLSX_MIME_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PNG_HEAD = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"


def _workbook_bytes() -> bytes:
    buffer = BytesIO()
    openpyxl.Workbook().save(buffer)
    return buffer.getvalue()


def _bare_zip_bytes() -> bytes:
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("customXml/item1.bin", b"nothing that names a format")
    return buffer.getvalue()


# A workbook's first bytes, which identify it, and those of a zip that say only that it is one, as an Office file's do when
# its identifying entries come late.
XLSX_HEAD = _workbook_bytes()[:FILE_HEAD_NB_BYTES]
BARE_ZIP_HEAD = _bare_zip_bytes()[:FILE_HEAD_NB_BYTES]


def file_to_read(content: FileContent, *, field: str = "report") -> InputFileToRead:
    return InputFileToRead(content=content, input_name=field.split("[", maxsplit=1)[0], field=field)


def problem_params_of(problem: PipelexProblem) -> dict[str, Any]:
    return problem.params.model_dump(exclude_none=True) if problem.params else {}


def stored_document(*, storage: InMemoryStorageProvider, key: str, data: bytes) -> DocumentContent:
    storage.root[key] = data
    return DocumentContent(url=f"{STORAGE_URI_SCHEME}{key}")


def _stuff(*, name: str, content: StuffContent) -> Stuff:
    return StuffFactory.make_stuff(
        concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.DOCUMENT), content=content, name=name
    )


def memory_holding(**contents: StuffContent) -> WorkingMemory:
    return WorkingMemoryFactory.make_from_multiple_stuffs([_stuff(name=name, content=content) for name, content in contents.items()])


async def write_files(
    *,
    files_to_read: list[InputFileToRead],
    directory: Path,
    storage: InMemoryStorageProvider | None = None,
    read_scope: str | None = READ_SCOPE,
    max_file_bytes: int = 1000,
    max_total_bytes: int | None = None,
) -> PipeFuncInputFilesManifest:
    return await write_input_files(
        files_to_read=files_to_read,
        directory=directory,
        read_scope=read_scope,
        storage_provider=storage or InMemoryStorageProvider(),
        max_file_bytes=max_file_bytes,
        max_total_bytes=max_total_bytes,
    )


@asynccontextmanager
async def every_file_thread_busy() -> AsyncGenerator[None]:
    """Keep every thread that writes and deletes input files at work for the scope, so that what is asked of them waits."""
    release = threading.Event()
    busy = [asyncio.ensure_future(INPUT_FILE_THREADS.run(release.wait)) for _ in range(INPUT_FILE_THREADS.max_workers)]
    await asyncio.sleep(0.05)
    try:
        yield
    finally:
        release.set()
        await asyncio.gather(*busy)
