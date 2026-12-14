import asyncio
import base64
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from mthds.protocol.problem.registry import CoreCode
from pytest_mock import MockerFixture

from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.errors.problem import ProblemView
from pipelex.pipe_operators.func.exceptions import PipeFuncInputFileError
from pipelex.system.entry_file_reads import entry_file_url_digest
from pipelex.tools.misc.bounded_body_decoder import raw_bound_of
from pipelex.tools.misc.exceptions import RemoteFileFetchError
from pipelex.tools.misc.file_fetch_utils import fetch_file_and_content_type_from_url_httpx
from pipelex.tools.network.exceptions import SsrfBlockedError
from pipelex.tools.storage.in_memory_storage_provider import InMemoryStorageProvider
from pipelex.tools.uri.exceptions import UriReadRefusedError
from tests.unit.pipelex.pipe_operators.pipe_func.input_files_helpers import (
    FETCH_TARGET,
    every_file_thread_busy,
    file_to_read,
    problem_params_of,
    stored_document,
    write_files,
)

if TYPE_CHECKING:
    from pipelex.core.stuffs.file_content import FileContent


class TestWriteInputFiles:
    @pytest.mark.asyncio
    async def test_every_form_of_url_is_written(self, tmp_path: Path, mocker: MockerFixture) -> None:
        directory = tmp_path / "files"
        directory.mkdir()
        local_path = tmp_path / "local notes.txt"
        local_path.write_bytes(b"local")
        mocker.patch(FETCH_TARGET, return_value=(b"fetched", "text/csv"))
        storage = InMemoryStorageProvider()
        contents: list[FileContent] = [
            stored_document(storage=storage, key="org_abc/uploads/stored.pdf", data=b"stored"),
            DocumentContent(url="https://files.example.com/export?id=4"),
            DocumentContent(url=f"data:text/plain;base64,{base64.b64encode(b'inline').decode()}"),
            DocumentContent(url=str(local_path)),
            DocumentContent(url=local_path.as_uri()),
        ]

        manifest = await write_files(
            files_to_read=[file_to_read(content, field=f"reports[{index}]") for index, content in enumerate(contents)],
            directory=directory,
            storage=storage,
            read_scope=None,
        )

        assert [(directory / file.path).read_bytes() for file in manifest.files] == [b"stored", b"fetched", b"inline", b"local", b"local"]
        assert [file.path for file in manifest.files] == [
            "1/stored.pdf",
            "2/document.csv",
            "3/document.txt",
            "4/local notes.txt",
            "5/local notes.txt",
        ]
        assert [file.url_digest for file in manifest.files] == [entry_file_url_digest(url=content.url) for content in contents]
        assert manifest.total_bytes == sum(len(data) for data in (b"stored", b"fetched", b"inline", b"local", b"local"))

    @pytest.mark.asyncio
    async def test_two_files_of_one_name_never_meet(self, tmp_path: Path) -> None:
        storage = InMemoryStorageProvider()
        first = stored_document(storage=storage, key="org_abc/uploads/aaa/report.pdf", data=b"first")
        second = stored_document(storage=storage, key="org_abc/uploads/bbb/report.pdf", data=b"second")

        manifest = await write_files(files_to_read=[file_to_read(first), file_to_read(second)], directory=tmp_path, storage=storage)

        assert [file.path for file in manifest.files] == ["1/report.pdf", "2/report.pdf"]
        assert [(tmp_path / file.path).read_bytes() for file in manifest.files] == [b"first", b"second"]

    @pytest.mark.parametrize("url", ["pipelex-storage://org_other/uploads/report.pdf", "/etc/hosts"], ids=["foreign_key", "local_path"])
    @pytest.mark.asyncio
    async def test_a_url_outside_the_read_scope_refuses_the_call_before_any_read(self, tmp_path: Path, mocker: MockerFixture, url: str) -> None:
        storage = InMemoryStorageProvider()
        allowed = stored_document(storage=storage, key="org_abc/uploads/report.pdf", data=b"allowed")
        load = mocker.spy(InMemoryStorageProvider, "load_with_metadata_capped")

        with pytest.raises(UriReadRefusedError) as exc_info:
            await write_files(
                files_to_read=[file_to_read(allowed), file_to_read(DocumentContent(url=url), field="cases[0].proof")],
                directory=tmp_path,
                storage=storage,
            )

        load.assert_not_called()
        assert list(tmp_path.iterdir()) == []
        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem_params_of(problem)["input"] == "cases"
        assert problem.location is not None
        assert problem.location.field == "cases[0].proof"
        assert url not in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_a_file_past_its_own_limit_is_refused(self, tmp_path: Path) -> None:
        storage = InMemoryStorageProvider()
        small = stored_document(storage=storage, key="org_abc/uploads/small.pdf", data=b"x" * 10)
        large = stored_document(storage=storage, key="org_abc/uploads/large.pdf", data=b"x" * 101)

        with pytest.raises(PipeFuncInputFileError, match="limit of 100 bytes for one file") as exc_info:
            await write_files(
                files_to_read=[file_to_read(small), file_to_read(large, field="cases[1].proof")],
                directory=tmp_path,
                storage=storage,
                max_file_bytes=100,
                max_total_bytes=105,
            )

        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.INPUT_TOO_LARGE
        assert problem_params_of(problem) == {"input": "cases", "limit": 100, "size": 101, "unit": "bytes"}
        assert problem.location is not None
        assert problem.location.field == "cases[1].proof"
        # The file already written went with the failure.
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.asyncio
    async def test_files_past_the_limit_of_the_call_are_refused(self, tmp_path: Path) -> None:
        storage = InMemoryStorageProvider()
        first = stored_document(storage=storage, key="org_abc/uploads/first.pdf", data=b"x" * 80)
        second = stored_document(storage=storage, key="org_abc/uploads/second.pdf", data=b"x" * 70)

        with pytest.raises(
            PipeFuncInputFileError, match="takes the files of the call to at least 150 bytes, past the limit of 149 bytes for all of them"
        ) as exc_info:
            await write_files(
                files_to_read=[file_to_read(first), file_to_read(second, field="annex")],
                directory=tmp_path,
                storage=storage,
                max_file_bytes=100,
                max_total_bytes=149,
            )

        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.INPUT_TOO_LARGE
        # The file's own size against what the first file left of the call's limit, so that the caller knows what would fit.
        assert problem_params_of(problem) == {"input": "annex", "limit": 69, "size": 70, "unit": "bytes"}
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize(
        ("compressed_size", "max_total_bytes", "message", "limit"),
        [
            pytest.param(
                230_000,
                300_000,
                "has a compressed body of at least 230,000 bytes, past the 215,536 compressed bytes accepted for what the files before it "
                "leave of the limit of 300,000 bytes for all the files of the call",
                raw_bound_of(limit=150_000),
                id="what_the_call_has_left",
            ),
            pytest.param(
                5_000_000,
                300_000,
                "has a compressed body of at least 5,000,000 bytes, past the limit of 265,536 compressed bytes for one file",
                raw_bound_of(limit=200_000),
                id="past_the_limit_of_one_file_as_well",
            ),
            pytest.param(
                270_000,
                None,
                "has a compressed body of at least 270,000 bytes, past the limit of 265,536 compressed bytes for one file",
                raw_bound_of(limit=200_000),
                id="no_limit_of_the_call",
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_a_compressed_body_past_its_bound_is_refused_in_compressed_bytes(
        self, tmp_path: Path, mocker: MockerFixture, compressed_size: int, max_total_bytes: int | None, message: str, limit: int
    ) -> None:
        """The bound of a compressed body is wider than its limit, and is the call's when the call has less left than one file may hold."""

        def _answer(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, headers={"Content-Encoding": "gzip", "Content-Length": str(compressed_size)}, stream=httpx.ByteStream(b""))

        mocker.patch(FETCH_TARGET, partial(fetch_file_and_content_type_from_url_httpx, transport=httpx.MockTransport(_answer)))
        storage = InMemoryStorageProvider()
        first = stored_document(storage=storage, key="org_abc/uploads/first.pdf", data=b"x" * 150_000)

        with pytest.raises(PipeFuncInputFileError) as exc_info:
            await write_files(
                files_to_read=[file_to_read(first), file_to_read(DocumentContent(url="https://files.example.com/a.csv"), field="annex")],
                directory=tmp_path,
                storage=storage,
                max_file_bytes=200_000,
                max_total_bytes=max_total_bytes,
            )

        assert message in str(exc_info.value)
        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.INPUT_TOO_LARGE
        assert problem_params_of(problem) == {"input": "annex", "limit": limit, "size": compressed_size, "unit": "bytes"}
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.asyncio
    async def test_files_reaching_the_limits_exactly_pass(self, tmp_path: Path) -> None:
        storage = InMemoryStorageProvider()
        files = [
            file_to_read(stored_document(storage=storage, key=f"org_abc/uploads/{name}.pdf", data=data))
            for name, data in (("first", b"x" * 100), ("second", b"x" * 50), ("empty", b""))
        ]

        manifest = await write_files(files_to_read=files, directory=tmp_path, storage=storage, max_file_bytes=100, max_total_bytes=150)

        assert [file.size for file in manifest.files] == [100, 50, 0]

    @pytest.mark.asyncio
    async def test_one_file_is_held_at_a_time(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """Each file is on disk before the next one is read."""
        storage = InMemoryStorageProvider()
        files = [file_to_read(stored_document(storage=storage, key=f"org_abc/uploads/{number}.pdf", data=b"x")) for number in (1, 2, 3)]
        written_before_each_read: list[int] = []
        load = InMemoryStorageProvider.load_with_metadata_capped

        async def _load(provider: InMemoryStorageProvider, **kwargs: Any) -> Any:
            written_before_each_read.append(len(list(tmp_path.glob("*/*"))))
            return await load(provider, **kwargs)

        mocker.patch.object(InMemoryStorageProvider, "load_with_metadata_capped", _load)

        await write_files(files_to_read=files, directory=tmp_path, storage=storage)

        assert written_before_each_read == [0, 1, 2]

    @pytest.mark.parametrize(
        ("url", "code"),
        [
            ("pipelex-storage://org_abc/uploads/missing.pdf", CoreCode.INPUT_REFERENCE_NOT_FOUND),
            ("/no/such/secret-directory/report.pdf", CoreCode.INPUT_REFERENCE_NOT_FOUND),
            ("data:application/pdf;base64,QUJ", CoreCode.INPUT_FILE_UNREADABLE),
            ("data:text/plain,hello", CoreCode.INPUT_FILE_UNREADABLE),
        ],
        ids=["stored", "local", "bad_base64", "not_base64"],
    )
    @pytest.mark.asyncio
    async def test_a_file_that_cannot_be_read_names_its_input_and_never_its_url(self, tmp_path: Path, url: str, code: CoreCode) -> None:
        with pytest.raises(PipeFuncInputFileError) as exc_info:
            await write_files(files_to_read=[file_to_read(DocumentContent(url=url), field="cases[0].proof")], directory=tmp_path, read_scope=None)

        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == code
        assert problem_params_of(problem)["input"] == "cases"
        assert problem.location is not None
        assert problem.location.field == "cases[0].proof"
        assert "cases[0].proof" in str(exc_info.value)
        assert url not in str(exc_info.value)
        assert "secret-directory" not in str(exc_info.value)
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.asyncio
    async def test_a_local_directory_is_not_a_file(self, tmp_path: Path) -> None:
        with pytest.raises(PipeFuncInputFileError) as exc_info:
            await write_files(
                files_to_read=[file_to_read(DocumentContent(url=str(tmp_path)))], directory=tmp_path, read_scope=None, max_file_bytes=10**9
            )

        assert exc_info.value.resolve_error_code() == CoreCode.INPUT_FILE_UNREADABLE
        assert str(tmp_path) not in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_a_url_that_does_not_answer_stays_one_to_retry(self, tmp_path: Path, mocker: MockerFixture) -> None:
        fetch_error = RemoteFileFetchError("The request timed out", host="files.example.com", reason="the request timed out")
        mocker.patch(FETCH_TARGET, side_effect=fetch_error.with_error_code(CoreCode.INPUT_URL_UNREACHABLE))

        with pytest.raises(PipeFuncInputFileError) as exc_info:
            await write_files(
                files_to_read=[file_to_read(DocumentContent(url="https://files.example.com/a.pdf?signature=secret"))], directory=tmp_path
            )

        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.INPUT_URL_UNREACHABLE
        assert problem_params_of(problem) == {"input": "report", "host": "files.example.com"}
        assert "secret" not in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_a_private_address_keeps_its_security_refusal(self, tmp_path: Path, mocker: MockerFixture) -> None:
        mocker.patch(FETCH_TARGET, side_effect=SsrfBlockedError("Refused"))

        with pytest.raises(SsrfBlockedError) as exc_info:
            await write_files(files_to_read=[file_to_read(DocumentContent(url="https://files.example.com/a.pdf"))], directory=tmp_path)

        assert exc_info.value.given_params["input"] == "report"

    @pytest.mark.asyncio
    async def test_a_cancelled_write_leaves_no_file_behind(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """The call is cancelled on its third file, while every thread that could delete the first two is busy."""
        storage = InMemoryStorageProvider()
        files = [
            file_to_read(stored_document(storage=storage, key=f"org_abc/uploads/{number}.pdf", data=b"x"), field=f"reports[{number}]")
            for number in (0, 1, 2)
        ]
        load = InMemoryStorageProvider.load_with_metadata_capped
        third_read_started = asyncio.Event()

        async def _load(provider: InMemoryStorageProvider, **kwargs: Any) -> Any:
            if len(list(tmp_path.glob("*/*"))) == 2:
                third_read_started.set()
                await asyncio.Event().wait()
            return await load(provider, **kwargs)

        mocker.patch.object(InMemoryStorageProvider, "load_with_metadata_capped", _load)
        call = asyncio.ensure_future(write_files(files_to_read=files, directory=tmp_path, storage=storage))
        await asyncio.wait_for(third_read_started.wait(), timeout=10)

        async with every_file_thread_busy():
            call.cancel()
            await asyncio.sleep(0.05)
            # The deletion is queued behind the busy threads, and this cancellation withdraws it from the queue.
            call.cancel()
            with pytest.raises(asyncio.CancelledError):
                await call

            assert list(tmp_path.iterdir()) == []
