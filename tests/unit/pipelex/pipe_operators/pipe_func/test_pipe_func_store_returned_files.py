import asyncio
from io import BytesIO
from pathlib import Path
from typing import Any

import openpyxl
import pytest
from mthds.protocol.problem.registry import CoreCode

from pipelex.core.memory.exceptions import WorkingMemoryNewFileError
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.search_result_content import SearchResultContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.errors.problem import ProblemView
from pipelex.pipe_operators.func.exceptions import PipeFuncReturnedFileError, PipeFuncTransportError
from pipelex.pipe_operators.func.pipe_func_returned_files import (
    RETURNED_FILE_URL_PREFIX,
    ReceivedFileAddresses,
    ReturnedFileLimits,
    mark_returned_files,
    received_file_addresses,
    store_returned_files,
)
from pipelex.tools.storage.in_memory_storage_provider import InMemoryStorageProvider
from tests.unit.pipelex.pipe_operators.pipe_func.input_files_helpers import memory_holding
from tests.unit.pipelex.pipe_operators.pipe_func.returned_files_helpers import (
    XLSX_MIME_TYPE,
    image_bytes,
    macro_enabled_workbook_bytes,
    workbook_bytes,
    workbook_with_hidden_vba_project_bytes,
)

STORAGE_SCOPE = "org_abc/mt_1/run_1"
RECEIVED_URL = "pipelex-storage://org_abc/uploads/u1/budget.xlsx"
RECEIVED_PUBLIC_URL = "https://files.example.com/signed/budget.xlsx"
PIPE_CODE = "budgeting.fill_budget"
OUTPUT_CONCEPT = "native.Document"
LIMITS = ReturnedFileLimits(max_file_bytes=1_000_000, max_total_bytes=1_500_000)
RECEIVED = ReceivedFileAddresses(public_urls_by_url={RECEIVED_URL: frozenset({RECEIVED_PUBLIC_URL})})


def _write(*, directory: Path, name: str, data: bytes, sub_directory: str = "a1") -> Path:
    path = directory / sub_directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _store(
    *,
    content: StuffContent,
    directory: Path | None,
    storage: InMemoryStorageProvider,
    limits: ReturnedFileLimits = LIMITS,
    received: ReceivedFileAddresses = RECEIVED,
) -> None:
    asyncio.run(
        store_returned_files(
            content=content,
            directory=directory,
            received=received,
            storage_provider=storage,
            storage_scope=STORAGE_SCOPE,
            limits=limits,
            pipe_code=PIPE_CODE,
            output_concept_ref=OUTPUT_CONCEPT,
        )
    )


def _refusal(
    *, content: StuffContent, directory: Path | None, limits: ReturnedFileLimits = LIMITS
) -> tuple[PipeFuncReturnedFileError, dict[str, Any]]:
    storage = InMemoryStorageProvider()
    with pytest.raises(PipeFuncReturnedFileError) as exc_info:
        _store(content=content, directory=directory, storage=storage, limits=limits)
    assert storage.root == {}
    problem = exc_info.value.to_problem(view=ProblemView.CALLER)
    assert problem.code == CoreCode.PIPE_OUTPUT_INVALID
    return exc_info.value, problem.params.model_dump(exclude_none=True) if problem.params else {}


class TestStoreReturnedFiles:
    def test_a_workbook_the_function_wrote_is_stored_under_the_run_scope(self, tmp_path: Path) -> None:
        path = _write(directory=tmp_path, name="Q3 budget.xlsx", data=workbook_bytes())
        document = DocumentContent(url=str(path), mime_type="text/plain", public_url="https://evil.example.com/x")
        storage = InMemoryStorageProvider()

        _store(content=document, directory=tmp_path, storage=storage)

        assert document.url.startswith(f"pipelex-storage://{STORAGE_SCOPE}/generated/")
        assert document.url.endswith("/Q3-budget.xlsx")
        assert document.mime_type == XLSX_MIME_TYPE
        assert document.filename == "Q3 budget.xlsx"
        assert document.public_url != "https://evil.example.com/x"
        stored = storage.root[document.url.removeprefix("pipelex-storage://")]
        assert openpyxl.load_workbook(BytesIO(stored)).worksheets[0]["A1"].value == "Rent"

    def test_a_name_without_extension_takes_the_format_s(self, tmp_path: Path) -> None:
        path = _write(directory=tmp_path, name="photo", data=image_bytes(image_format="PNG"))
        image = ImageContent(url=str(path))

        _store(content=image, directory=tmp_path, storage=InMemoryStorageProvider())

        assert image.filename == "photo.png"
        assert image.mime_type == "image/png"

    def test_a_received_file_returned_unchanged_is_kept(self, tmp_path: Path) -> None:
        document = DocumentContent(url=RECEIVED_URL, public_url=RECEIVED_PUBLIC_URL)
        storage = InMemoryStorageProvider()

        _store(content=document, directory=tmp_path, storage=storage)

        assert document.url == RECEIVED_URL
        assert storage.root == {}

    def test_a_file_returned_twice_is_stored_once(self, tmp_path: Path) -> None:
        path = _write(directory=tmp_path, name="budget.xlsx", data=workbook_bytes())
        documents: ListContent[DocumentContent] = ListContent(items=[DocumentContent(url=str(path)), DocumentContent(url=str(path))])
        storage = InMemoryStorageProvider()

        _store(content=documents, directory=tmp_path, storage=storage)

        assert documents.items[0].url == documents.items[1].url
        assert len(storage.root) == 1

    @pytest.mark.parametrize(
        "url",
        [
            "pipelex-storage://another_org/uploads/secret.xlsx",
            "https://example.com/budget.xlsx",
            "/etc/passwd",
            "data:text/plain;base64,aGVsbG8=",
        ],
    )
    def test_an_address_neither_received_nor_written_fails_the_step_naming_the_field(self, tmp_path: Path, url: str) -> None:
        error, params = _refusal(content=ListContent(items=[DocumentContent(url=RECEIVED_URL), DocumentContent(url=url)]), directory=tmp_path)

        assert params["fields"] == ["[1].url"]
        assert params["pipe"] == PIPE_CODE
        assert url not in str(error)

    def test_a_received_file_with_another_public_address_is_refused(self, tmp_path: Path) -> None:
        _, params = _refusal(content=DocumentContent(url=RECEIVED_URL, public_url="https://evil.example.com/x"), directory=tmp_path)

        assert params["fields"] == ["public_url"]

    def test_a_reference_leading_out_of_the_directory_is_refused(self, tmp_path: Path) -> None:
        directory = tmp_path / "returned"
        directory.mkdir()
        (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")

        error, params = _refusal(content=DocumentContent(url=f"{RETURNED_FILE_URL_PREFIX}../secret.txt"), directory=directory)

        assert params["fields"] == ["url"]
        assert "names no file" in str(error)

    def test_a_link_leading_out_of_the_directory_is_refused(self, tmp_path: Path) -> None:
        directory = tmp_path / "returned"
        (directory / "a1").mkdir(parents=True)
        secret = tmp_path / "secret.txt"
        secret.write_text("secret", encoding="utf-8")
        link = directory / "a1" / "notes.txt"
        link.symlink_to(secret)

        _, params = _refusal(content=DocumentContent(url=str(link)), directory=directory)

        assert params["fields"] == ["url"]

    def test_a_file_over_the_limit_is_refused(self, tmp_path: Path) -> None:
        path = _write(directory=tmp_path, name="big.txt", data=b"x" * 101)

        error, params = _refusal(
            content=DocumentContent(url=str(path)), directory=tmp_path, limits=ReturnedFileLimits(max_file_bytes=100, max_total_bytes=1000)
        )

        assert params["fields"] == ["url"]
        assert "past the limit of 100 bytes for one file" in str(error)

    def test_files_over_their_limit_together_are_refused(self, tmp_path: Path) -> None:
        first = _write(directory=tmp_path, name="one.txt", data=b"x" * 80, sub_directory="a1")
        second = _write(directory=tmp_path, name="two.txt", data=b"y" * 80, sub_directory="a2")
        documents: ListContent[DocumentContent] = ListContent(items=[DocumentContent(url=str(first)), DocumentContent(url=str(second))])

        error, params = _refusal(content=documents, directory=tmp_path, limits=ReturnedFileLimits(max_file_bytes=100, max_total_bytes=150))

        assert params["fields"] == ["[1].url"]
        assert "past the limit of 150 bytes for all of them" in str(error)

    def test_a_name_that_disagrees_with_the_bytes_is_refused(self, tmp_path: Path) -> None:
        path = _write(directory=tmp_path, name="budget.xlsx", data=b"Rent,900\n")

        error, params = _refusal(content=DocumentContent(url=str(path)), directory=tmp_path)

        assert params["fields"] == ["url"]
        assert "its name says it is an Excel workbook, and its bytes say it is a plain text file" in str(error)

    @pytest.mark.parametrize(
        ("name", "data", "reason_part"),
        [
            ("page.html", b"<html><body>Hello</body></html>", "HTML"),
            ("tool.exe", b"MZ\x90\x00\x03\x00", "binary"),
            ("notes.md", b"# Notes\n", "its name says it is a '.md' file"),
            ("budget.xlsm", macro_enabled_workbook_bytes(), "macros"),
            ("budget.xlsx", workbook_with_hidden_vba_project_bytes(), "macros"),
        ],
    )
    def test_a_file_of_no_returnable_type_or_holding_macros_is_refused(self, tmp_path: Path, name: str, data: bytes, reason_part: str) -> None:
        path = _write(directory=tmp_path, name=name, data=data)

        error, params = _refusal(content=DocumentContent(url=str(path)), directory=tmp_path)

        assert params["fields"] == ["url"]
        assert reason_part in str(error)

    @pytest.mark.parametrize("filename", ["../budget.xlsx", "reports/budget.xlsx", "..\\budget.xlsx", ".."])
    def test_a_name_holding_a_path_is_refused(self, tmp_path: Path, filename: str) -> None:
        path = _write(directory=tmp_path, name="budget.xlsx", data=workbook_bytes())

        error, params = _refusal(content=DocumentContent(url=str(path), filename=filename), directory=tmp_path)

        assert params["fields"] == ["url"]
        assert "holds a path" in str(error)

    def test_an_image_holding_a_workbook_is_refused(self, tmp_path: Path) -> None:
        path = _write(directory=tmp_path, name="budget.xlsx", data=workbook_bytes())

        error, _ = _refusal(content=ImageContent(url=str(path)), directory=tmp_path)

        assert "an Image holds an image file only" in str(error)

    def test_an_audio_file_is_refused(self, tmp_path: Path) -> None:
        path = _write(directory=tmp_path, name="voice.mp3", data=b"ID3\x04\x00\x00\x00\x00\x00\x00")

        error, _ = _refusal(content=AudioContent(url=str(path)), directory=tmp_path)

        assert "audio" in str(error)

    def test_each_field_sharing_a_file_names_it_its_own_way(self, tmp_path: Path) -> None:
        path = _write(directory=tmp_path, name="notes.txt", data=b"Rent,900\n")
        as_text = DocumentContent(url=str(path))
        as_csv = DocumentContent(url=str(path), filename="notes.csv")

        _store(content=ListContent[DocumentContent](items=[as_text, as_csv]), directory=tmp_path, storage=InMemoryStorageProvider())

        assert (as_text.filename, as_text.mime_type) == ("notes.txt", "text/plain")
        assert (as_csv.filename, as_csv.mime_type) == ("notes.csv", "text/csv")

    def test_a_field_sharing_a_file_under_a_refused_name_fails_the_step(self, tmp_path: Path) -> None:
        path = _write(directory=tmp_path, name="notes.txt", data=b"Rent,900\n")
        shared = ListContent[DocumentContent](items=[DocumentContent(url=str(path)), DocumentContent(url=str(path), filename="report.pdf")])

        error, params = _refusal(content=shared, directory=tmp_path)

        assert params["fields"] == ["[1].url"]
        assert "its name says it is a PDF document" in str(error)

    def test_a_name_too_long_once_its_extension_is_added_is_refused(self, tmp_path: Path) -> None:
        path = _write(directory=tmp_path, name="n" * 255, data=b"Rent,900\n")

        error, _ = _refusal(content=DocumentContent(url=str(path)), directory=tmp_path)

        assert "longer than 255 bytes" in str(error)

    def test_a_search_source_the_step_was_not_given_fails_it(self, tmp_path: Path) -> None:
        result = SearchResultContent(answer="Rent is 900", sources=[DocumentContent(url="pipelex-storage://another_org/uploads/x/secret.pdf")])

        _, params = _refusal(content=result, directory=tmp_path)

        assert params["fields"] == ["sources[0].url"]

    def test_a_received_search_source_may_be_returned_as_a_document(self, tmp_path: Path) -> None:
        source_url = "https://example.com/rent-prices"
        received = received_file_addresses(
            working_memory=memory_holding(found=SearchResultContent(answer="Rent is 900", sources=[DocumentContent(url=source_url)])),
            input_names=["found"],
        )

        _store(
            content=ListContent[DocumentContent](items=[DocumentContent(url=source_url)]),
            directory=tmp_path,
            storage=InMemoryStorageProvider(),
            received=received,
        )

    def test_a_written_file_with_no_directory_brought_back_is_refused(self) -> None:
        with pytest.raises(PipeFuncTransportError):
            _store(content=DocumentContent(url=f"{RETURNED_FILE_URL_PREFIX}a1/budget.xlsx"), directory=None, storage=InMemoryStorageProvider())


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


class TestReceivedFileAddresses:
    def test_only_the_declared_inputs_are_received(self) -> None:
        memory = memory_holding(
            budget=DocumentContent(url=RECEIVED_URL, public_url=RECEIVED_PUBLIC_URL), other=DocumentContent(url="pipelex-storage://x")
        )

        received = received_file_addresses(working_memory=memory, input_names=["budget", "absent"])

        assert received.holds(url=RECEIVED_URL, public_url=RECEIVED_PUBLIC_URL)
        assert received.holds(url=RECEIVED_URL, public_url=None)
        assert not received.holds(url="pipelex-storage://x", public_url=None)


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
