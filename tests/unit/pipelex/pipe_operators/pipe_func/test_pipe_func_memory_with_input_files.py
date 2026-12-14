import asyncio
import tempfile
from pathlib import Path

import pytest
from pytest_mock import MockerFixture

from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.pipe_operators.func.exceptions import PipeFuncInputFileError
from pipelex.pipe_operators.func.pipe_func_input_files import (
    memory_with_input_files,
)
from pipelex.tools.storage.in_memory_storage_provider import InMemoryStorageProvider
from tests.unit.pipelex.pipe_operators.pipe_func.input_files_helpers import READ_SCOPE, every_file_thread_busy, memory_holding, stored_document


class TestMemoryWithInputFiles:
    @pytest.mark.asyncio
    async def test_the_files_live_as_long_as_the_call(self, tmp_path: Path, mocker: MockerFixture) -> None:
        mocker.patch.object(tempfile, "tempdir", str(tmp_path))
        storage = InMemoryStorageProvider()
        memory = memory_holding(report=stored_document(storage=storage, key="org_abc/uploads/report.pdf", data=b"report"))

        async with memory_with_input_files(
            working_memory=memory, input_names=["report"], read_scope=READ_SCOPE, storage_provider=storage
        ) as call_memory:
            path = call_memory.file_path(call_memory.get_stuff_as_document(name="report"))
            assert path.read_bytes() == b"report"

        assert not path.exists()
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.asyncio
    async def test_a_failed_read_leaves_nothing_behind(self, tmp_path: Path, mocker: MockerFixture) -> None:
        mocker.patch.object(tempfile, "tempdir", str(tmp_path))
        memory = memory_holding(report=DocumentContent(url="pipelex-storage://org_abc/uploads/missing.pdf"))

        with pytest.raises(PipeFuncInputFileError):
            async with memory_with_input_files(
                working_memory=memory, input_names=["report"], read_scope=READ_SCOPE, storage_provider=InMemoryStorageProvider()
            ):
                pytest.fail("The function must not run")

        assert list(tmp_path.iterdir()) == []

    @pytest.mark.asyncio
    async def test_a_function_that_raises_leaves_nothing_behind(self, tmp_path: Path, mocker: MockerFixture) -> None:
        mocker.patch.object(tempfile, "tempdir", str(tmp_path))
        storage = InMemoryStorageProvider()
        memory = memory_holding(report=stored_document(storage=storage, key="org_abc/uploads/report.pdf", data=b"report"))

        def _failing_function(*, working_memory: WorkingMemory) -> None:
            assert working_memory.file_path(working_memory.get_stuff_as_document(name="report")).is_file()
            msg = "The function failed"
            raise RuntimeError(msg)

        with pytest.raises(RuntimeError, match="The function failed"):
            async with memory_with_input_files(
                working_memory=memory, input_names=["report"], read_scope=READ_SCOPE, storage_provider=storage
            ) as call_memory:
                _failing_function(working_memory=call_memory)

        assert list(tmp_path.iterdir()) == []

    @pytest.mark.asyncio
    async def test_inputs_holding_no_file_touch_no_disk(self, mocker: MockerFixture) -> None:
        make_directory = mocker.patch("pipelex.pipe_operators.func.pipe_func_input_files.tempfile.mkdtemp")

        async with memory_with_input_files(
            working_memory=WorkingMemoryFactory.make_empty(), input_names=["report"], read_scope=None, storage_provider=InMemoryStorageProvider()
        ):
            make_directory.assert_not_called()

    @pytest.mark.asyncio
    async def test_two_calls_at_once_each_have_their_copy(self) -> None:
        storage = InMemoryStorageProvider()
        memory = memory_holding(report=stored_document(storage=storage, key="org_abc/uploads/report.pdf", data=b"report"))
        both_open = asyncio.Barrier(2)

        async def _call(marker: bytes) -> tuple[Path, bytes]:
            async with memory_with_input_files(
                working_memory=memory, input_names=["report"], read_scope=READ_SCOPE, storage_provider=storage
            ) as call_memory:
                path = call_memory.file_path(call_memory.get_stuff_as_document(name="report"))
                path.write_bytes(marker)
                await both_open.wait()
                return path, path.read_bytes()

        (first_path, first_data), (second_path, second_data) = await asyncio.gather(_call(b"first"), _call(b"second"))

        assert first_path != second_path
        assert (first_data, second_data) == (b"first", b"second")

    @pytest.mark.asyncio
    async def test_a_cancellation_while_the_deletion_waits_still_deletes_the_files(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """A deletion no thread has taken yet is withdrawn by the cancellation, and the files are deleted all the same."""
        mocker.patch.object(tempfile, "tempdir", str(tmp_path))
        storage = InMemoryStorageProvider()
        memory = memory_holding(report=stored_document(storage=storage, key="org_abc/uploads/report.pdf", data=b"report"))
        is_open = asyncio.Event()
        may_end = asyncio.Event()

        async def _call() -> None:
            async with memory_with_input_files(working_memory=memory, input_names=["report"], read_scope=READ_SCOPE, storage_provider=storage):
                is_open.set()
                await may_end.wait()

        call = asyncio.ensure_future(_call())
        await asyncio.wait_for(is_open.wait(), timeout=10)
        async with every_file_thread_busy():
            may_end.set()
            await asyncio.sleep(0.05)
            assert not call.done()
            assert list(tmp_path.iterdir()) != []
            call.cancel()
            with pytest.raises(asyncio.CancelledError):
                await call

            assert list(tmp_path.iterdir()) == []

    @pytest.mark.asyncio
    async def test_files_that_cannot_be_deleted_are_reported_without_their_path(self, tmp_path: Path, mocker: MockerFixture) -> None:
        mocker.patch.object(tempfile, "tempdir", str(tmp_path))
        mocker.patch("pipelex.pipe_operators.func.pipe_func_input_files.shutil.rmtree")
        warning = mocker.patch("pipelex.pipe_operators.func.pipe_func_input_files.log.warning")
        storage = InMemoryStorageProvider()
        memory = memory_holding(report=stored_document(storage=storage, key="org_abc/uploads/report.pdf", data=b"report"))

        async with memory_with_input_files(working_memory=memory, input_names=["report"], read_scope=READ_SCOPE, storage_provider=storage):
            warning.assert_not_called()

        warning.assert_called_once()
        assert str(tmp_path) not in str(warning.call_args)
