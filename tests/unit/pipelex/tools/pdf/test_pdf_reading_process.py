"""Each PDF is read in a process of its own, which ends with the reading, and reads the same as this one does."""

from __future__ import annotations

import asyncio
import os
import signal
import sys
import tempfile
import threading
import tracemalloc
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any

import pytest
from mthds.protocol.problem.registry import CoreCode
from pypdfium2 import PdfiumError
from typing_extensions import override

from pipelex.base_exceptions import PipelexUnexpectedError
from pipelex.config import PDF_READING_FALLBACK
from pipelex.errors.problem import ProblemView
from pipelex.system.caller_identity import CallerIdentity, scoped_caller_identity
from pipelex.system.child_process import ChildProcess
from pipelex.system.exceptions import ProcessOutOfMemoryError, WorkRefusedError
from pipelex.system.process_memory import ProcessPlace
from pipelex.system.work_policy import WorkMeasure, WorkPlace
from pipelex.tools.misc.image_utils import ImageFormat
from pipelex.tools.pdf import pdf_reader_program, pdf_session
from pipelex.tools.pdf import pypdfium2_renderer as renderer_module
from pipelex.tools.pdf.exceptions import PdfDocumentUnreadableError, PdfReadingStoppedError
from pipelex.tools.pdf.pdf_reader_program import Frame, read_frame, skip_to_start, write_frame
from pipelex.tools.pdf.pdf_session import DrawnPage, EmptyAnswer, LoadedText, PageSizes, PdfSession
from pipelex.tools.pdf.pypdfium2_renderer import PdfInput, pypdfium2_renderer
from pipelex.tools.pdf.reading_turns import ReadingTurns
from tests.helpers.pdf_reading import read_pdfs_here, read_pdfs_with, record_processes
from tests.helpers.process_memory import process_memory_capped
from tests.helpers.recording_work_policy import recording_work_policy
from tests.unit.pipelex.tools.pdf.pdf_builder import (
    blank_pages_pdf,
    gray_image_xobject,
    jpeg_2000_image_xobject,
    jpeg_image_xobject,
    pages_with_images_pdf,
    pdf_with_a_page_that_does_not_load,
    text_pages_pdf,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable

    from PIL import Image
    from pytest_mock import MockerFixture

_MEGABYTE = 1024 * 1024
needs_signals = pytest.mark.skipif(sys.platform == "win32", reason="Windows has no signals")

# Says it is ready, as the program Pipelex ships does, then does something else once it is asked for a page.
_READY = """
import json, os, signal, struct, sys, time
sys.stdout.buffer.write(b"\\x00pipelex-pdf-reader\\x00")
def answer(**header):
    data = json.dumps(header).encode()
    sys.stdout.buffer.write(struct.pack(">IQ", len(data), 0) + data)
    sys.stdout.buffer.flush()
def asked():
    header_length, body_length = struct.unpack(">IQ", sys.stdin.buffer.read(12))
    sys.stdin.buffer.read(header_length + body_length)
answer(is_ready=True)
asked()
answer(nb_pages=1)
asked()
"""


def _keep_pixels(page_view: Image.Image) -> tuple[str, tuple[int, int], bytes]:
    return page_view.mode, page_view.size, page_view.tobytes()


async def _keep(encoded: tuple[str, tuple[int, int], bytes]) -> tuple[str, tuple[int, int], bytes]:  # ruff: ignore[unused-async]
    return encoded


async def _page_views(*, pdf_input: PdfInput, dpi: int = 72) -> list[tuple[str, tuple[int, int], bytes]]:
    return await pypdfium2_renderer.render_page_views(
        pdf_input=pdf_input, dpi=dpi, limits=PDF_READING_FALLBACK, encode_page_view=_keep_pixels, store_page_view=_keep
    )


async def _all_read(*, pdf_input: PdfInput) -> list[object]:
    """All that is read from a PDF: how many pages, their text, their views, and their images as they are and as PNG."""
    images = [
        await pypdfium2_renderer.extract_embedded_images_from_pdf(
            pdf_input=pdf_input, limits=PDF_READING_FALLBACK, max_nb_images=None, output_format=output_format
        )
        for output_format in (None, ImageFormat.PNG)
    ]
    return [
        await pypdfium2_renderer.count_pdf_pages(pdf_input=pdf_input),
        await pypdfium2_renderer.extract_text_from_pdf_pages(pdf_input=pdf_input),
        await _page_views(pdf_input=pdf_input, dpi=100),
        images,
    ]


def _program(*, directory: Path, code: str) -> Path:
    path = directory / "program.py"
    path.write_text(code, encoding="utf-8")
    return path


@pytest.mark.asyncio(loop_scope="class")
class TestPdfReadingProcess:
    @pytest.mark.parametrize(
        "pdf",
        [
            pytest.param(text_pages_pdf(page_texts=["First page", "Second page"]), id="text"),
            pytest.param(blank_pages_pdf(page_sizes=[(200, 100), (33, 71)]), id="blank-pages-of-two-sizes"),
            pytest.param(
                pages_with_images_pdf(
                    page_images=[
                        [jpeg_image_xobject(width=40, height=30), gray_image_xobject(width=12, height=9)],
                        [jpeg_2000_image_xobject(width=20, height=30, declared_width=20, declared_height=30)],
                    ]
                ),
                id="images",
            ),
        ],
    )
    async def test_a_pdf_reads_the_same_in_a_process_of_its_own_as_in_this_one(self, pdf: bytes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        path = tmp_path / "déjà vu.pdf"
        path.write_bytes(pdf)
        processes = record_processes(monkeypatch=monkeypatch)
        read_apart = [await _all_read(pdf_input=pdf_input) for pdf_input in (pdf, path, str(path))]
        nb_processes = len(processes)

        read_pdfs_here(monkeypatch=monkeypatch)
        read_here = await _all_read(pdf_input=pdf)

        assert read_apart == [read_here] * 3
        assert nb_processes == 3 * 5
        assert len(processes) == nb_processes

    @pytest.mark.parametrize("is_read_here", [False, True], ids=["process", "here"])
    async def test_what_cannot_be_read_fails_the_same_way(self, is_read_here: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        if is_read_here:
            read_pdfs_here(monkeypatch=monkeypatch)

        with pytest.raises(PdfiumError):
            await pypdfium2_renderer.extract_text_from_pdf_pages(pdf_input=b"not a PDF")
        with pytest.raises(PdfiumError):
            await pypdfium2_renderer.extract_text_from_pdf_pages(pdf_input=b"")
        with pytest.raises(PdfDocumentUnreadableError):
            await pypdfium2_renderer.count_pdf_pages(pdf_input=b"not a PDF")
        with pytest.raises(FileNotFoundError):
            await pypdfium2_renderer.extract_text_from_pdf_pages(pdf_input=tmp_path / "absent.pdf")
        with pytest.raises(PdfDocumentUnreadableError, match="Page 2 of the PDF could not be drawn"):
            await _page_views(pdf_input=pdf_with_a_page_that_does_not_load())
        with pytest.raises(ValueError, match="exceeds page dimensions"):
            await _page_views(pdf_input=blank_pages_pdf(page_sizes=[(20, 20)]), dpi=0)

    @needs_signals
    async def test_a_document_that_ends_its_process_is_refused_as_unreadable(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        read_pdfs_with(_program(directory=tmp_path, code=_READY + "os.kill(os.getpid(), signal.SIGABRT)"), monkeypatch=monkeypatch)

        with pytest.raises(PdfReadingStoppedError) as exc_info:
            await _page_views(pdf_input=blank_pages_pdf(page_sizes=[(20, 20)]))

        problem = exc_info.value.with_input(input_name="report").to_problem(view=ProblemView.CALLER).to_wire()
        assert problem["code"] == CoreCode.INPUT_FILE_UNREADABLE

    @pytest.mark.parametrize(
        "ending",
        [
            pytest.param("os.kill(os.getpid(), signal.SIGKILL)", id="stopped-by-the-system", marks=needs_signals),
            pytest.param("answer(failure='memory', message='')", id="refused-the-memory"),
        ],
    )
    async def test_a_process_out_of_memory_leaves_this_one_running(self, ending: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        pdf = text_pages_pdf(page_texts=["Note"])
        with monkeypatch.context() as patched:
            read_pdfs_with(_program(directory=tmp_path, code=_READY + ending), monkeypatch=patched)
            with pytest.raises(ProcessOutOfMemoryError) as exc_info:
                await pypdfium2_renderer.extract_text_from_pdf_pages(pdf_input=pdf)

        assert exc_info.value.place == ProcessPlace.PDF_READING_PROCESS
        assert await pypdfium2_renderer.extract_text_from_pdf_pages(pdf_input=pdf) == ["Note"]

    async def test_where_the_program_cannot_run_the_pdf_is_read_here(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        processes = record_processes(monkeypatch=monkeypatch)
        read_pdfs_with(_program(directory=tmp_path, code="import a_module_nobody_installed"), monkeypatch=monkeypatch)

        texts = await pypdfium2_renderer.extract_text_from_pdf_pages(pdf_input=text_pages_pdf(page_texts=["Note"]))

        assert texts == ["Note"]
        assert len(processes) == 1

    async def test_where_the_system_starts_no_process_the_pdf_is_read_here_unless_it_has_a_cap(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(sys, "executable", os.path.join(os.sep, "no", "such", "python"))
        pdf = text_pages_pdf(page_texts=["Note"])

        assert await pypdfium2_renderer.extract_text_from_pdf_pages(pdf_input=pdf) == ["Note"]
        with process_memory_capped(max_bytes=600 * _MEGABYTE), pytest.raises(PipelexUnexpectedError):
            await pypdfium2_renderer.extract_text_from_pdf_pages(pdf_input=pdf)

    async def test_an_ordinary_pdf_is_read_within_a_cap(self):
        with process_memory_capped(max_bytes=300 * _MEGABYTE) as requests, scoped_caller_identity(caller_identity=CallerIdentity(user_id="someone")):
            texts = await pypdfium2_renderer.extract_text_from_pdf_pages(pdf_input=text_pages_pdf(page_texts=["Note"]))

        assert texts == ["Note"]
        [request] = requests
        assert request.place == ProcessPlace.PDF_READING_PROCESS
        assert request.caller_identity == CallerIdentity(user_id="someone")

    @pytest.mark.skipif(sys.platform != "linux", reason="Only Linux tells a process the memory it holds")
    async def test_a_pdf_that_needs_more_memory_than_its_cap_is_refused(self):
        """The cap is less than the process holds once it is ready, so any PDF needs more."""
        with process_memory_capped(max_bytes=_MEGABYTE), pytest.raises(WorkRefusedError) as exc_info:
            await pypdfium2_renderer.count_pdf_pages(pdf_input=blank_pages_pdf(page_sizes=[(20, 20)]))

        assert exc_info.value.place == ProcessPlace.PDF_READING_PROCESS

    async def test_a_pdf_in_memory_is_read_from_a_file_that_is_gone_after(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
        pdf = text_pages_pdf(page_texts=["Note"])

        assert await pypdfium2_renderer.extract_text_from_pdf_pages(pdf_input=pdf) == ["Note"]
        with pytest.raises(PdfiumError):
            await pypdfium2_renderer.extract_text_from_pdf_pages(pdf_input=b"not a PDF")
        assert list(tmp_path.iterdir()) == []

        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "absent"))
        assert await pypdfium2_renderer.extract_text_from_pdf_pages(pdf_input=pdf) == ["Note"]

    @needs_signals
    async def test_a_cancelled_reading_is_stopped_at_once(self, monkeypatch: pytest.MonkeyPatch):
        processes = record_processes(monkeypatch=monkeypatch)
        reached_second_page = asyncio.Event()

        async def hold_the_first_page(_encoded: object) -> None:  # ruff: ignore[unused-async]
            # From here on the process does nothing more, as one busy with a page that never ends would.
            os.kill(processes[0]._process.pid, signal.SIGSTOP)  # ruff: ignore[private-member-access] # pyright: ignore[reportPrivateUsage]
            reached_second_page.set()

        reading = asyncio.create_task(
            pypdfium2_renderer.render_page_views(
                pdf_input=blank_pages_pdf(page_sizes=[(20, 20)] * 2),
                dpi=72,
                limits=PDF_READING_FALLBACK,
                encode_page_view=_keep_pixels,
                store_page_view=hold_the_first_page,
            )
        )
        await reached_second_page.wait()
        await asyncio.sleep(0.05)
        assert not reading.done()

        reading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(reading, timeout=5)

        [process] = processes
        assert process.wait_for_exit() == -signal.SIGKILL

    async def test_a_reading_given_up_as_its_process_starts_opens_the_pdf_nowhere(self, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch):
        read_here = mocker.spy(pdf_reader_program.PdfReader, "answer")
        started = threading.Event()
        record_processes(monkeypatch=monkeypatch, first_started=started)

        reading = asyncio.create_task(pypdfium2_renderer.count_pdf_pages(pdf_input=blank_pages_pdf(page_sizes=[(20, 20)])))
        await asyncio.to_thread(started.wait)
        reading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reading

        read_here.assert_not_called()

    async def test_a_document_whose_page_view_is_being_stored_holds_up_no_other(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(renderer_module, "_PAGE_TURNS", ReadingTurns(max_turns=1))
        # Longer than the other document waits, so that closing this one is not what lets it be read.
        monkeypatch.setattr(renderer_module, "_LONGEST_STORING_SECONDS_KEPT_OPEN", 60)
        pdf = blank_pages_pdf(page_sizes=[(20, 20)] * 2)

        async def read_another(_encoded: object) -> int:
            return await asyncio.wait_for(pypdfium2_renderer.count_pdf_pages(pdf_input=pdf), timeout=20)

        with scoped_caller_identity(caller_identity=CallerIdentity(user_id="someone")):
            nb_pages_of_others = await pypdfium2_renderer.render_page_views(
                pdf_input=pdf, dpi=72, limits=PDF_READING_FALLBACK, encode_page_view=_keep_pixels, store_page_view=read_another
            )

        assert nb_pages_of_others == [2, 2]

    async def test_a_document_whose_page_view_is_slow_to_be_stored_holds_up_no_other_and_no_process(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(renderer_module, "_DOCUMENT_TURNS", ReadingTurns(max_turns=1))
        monkeypatch.setattr(renderer_module, "_LONGEST_STORING_SECONDS_KEPT_OPEN", 0.01)
        processes = record_processes(monkeypatch=monkeypatch)
        pdf = blank_pages_pdf(page_sizes=[(20, 20), (30, 30)])
        nb_open: list[int] = []

        async def read_another(page_size: tuple[int, int]) -> tuple[int, int]:
            assert await asyncio.wait_for(pypdfium2_renderer.count_pdf_pages(pdf_input=pdf), timeout=20) == 2
            nb_open.append(sum(1 for process in processes if not process.from_child.closed))
            return page_size

        page_sizes = await pypdfium2_renderer.render_page_views(
            pdf_input=pdf, dpi=72, limits=PDF_READING_FALLBACK, encode_page_view=lambda page_view: page_view.size, store_page_view=read_another
        )

        assert page_sizes == [(20, 20), (30, 30)]
        assert nb_open == [0, 0]

    @pytest.mark.parametrize("seconds_kept_open", [0.01, 60])
    async def test_a_rendering_given_up_while_a_page_view_is_stored_gives_up_the_storing(
        self, monkeypatch: pytest.MonkeyPatch, seconds_kept_open: float
    ):
        monkeypatch.setattr(renderer_module, "_LONGEST_STORING_SECONDS_KEPT_OPEN", seconds_kept_open)
        processes = record_processes(monkeypatch=monkeypatch)
        is_storing = asyncio.Event()
        given_up: list[bool] = []

        async def store_without_end(_encoded: object) -> None:
            is_storing.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                given_up.append(True)
                raise

        rendering = asyncio.create_task(
            pypdfium2_renderer.render_page_views(
                pdf_input=blank_pages_pdf(page_sizes=[(20, 20)] * 2),
                dpi=72,
                limits=PDF_READING_FALLBACK,
                encode_page_view=_keep_pixels,
                store_page_view=store_without_end,
            )
        )
        await is_storing.wait()
        await asyncio.sleep(0.1)
        rendering.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(rendering, timeout=5)

        assert given_up == [True]
        assert all(process.from_child.closed for process in processes)

    async def test_a_rendering_given_up_twice_ends_after_the_storing(self):
        is_storing = asyncio.Event()
        ends: list[str] = []

        async def store_and_tidy_up(_encoded: object) -> None:
            is_storing.set()
            try:
                await asyncio.Event().wait()
            finally:
                try:
                    await asyncio.Event().wait()
                finally:
                    await asyncio.sleep(0.05)
                    ends.append("storing")

        rendering = asyncio.create_task(
            pypdfium2_renderer.render_page_views(
                pdf_input=blank_pages_pdf(page_sizes=[(20, 20)]),
                dpi=72,
                limits=PDF_READING_FALLBACK,
                encode_page_view=_keep_pixels,
                store_page_view=store_and_tidy_up,
            )
        )
        rendering.add_done_callback(lambda _rendering: ends.append("rendering"))
        await is_storing.wait()
        for _ in range(2):
            rendering.cancel()
            await asyncio.sleep(0.2)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(rendering, timeout=5)

        assert ends == ["storing", "rendering"]

    @pytest.mark.skipif(sys.platform == "win32", reason="Windows does not replace or remove a file that is open")
    @pytest.mark.parametrize("is_replaced", [True, False])
    async def test_every_page_view_is_of_the_document_first_opened(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_replaced: bool):
        monkeypatch.setattr(renderer_module, "_LONGEST_STORING_SECONDS_KEPT_OPEN", 0)
        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "temporary"))
        (tmp_path / "temporary").mkdir()
        pdf_path = tmp_path / "document.pdf"
        pdf_path.write_bytes(blank_pages_pdf(page_sizes=[(20, 20), (30, 30), (40, 40)]))
        other_path = tmp_path / "other.pdf"
        other_path.write_bytes(blank_pages_pdf(page_sizes=[(50, 50)] * 2))

        async def change_the_file(page_size: tuple[int, int]) -> tuple[int, int]:
            await asyncio.sleep(0.05)
            if is_replaced and other_path.exists():
                other_path.replace(pdf_path)
            elif not is_replaced:
                pdf_path.unlink(missing_ok=True)
            return page_size

        page_sizes = await pypdfium2_renderer.render_page_views(
            pdf_input=pdf_path,
            dpi=72,
            limits=PDF_READING_FALLBACK,
            encode_page_view=lambda page_view: page_view.size,
            store_page_view=change_the_file,
        )

        assert page_sizes == [(20, 20), (30, 30), (40, 40)]
        assert list((tmp_path / "temporary").iterdir()) == []

    async def test_a_pdf_held_in_memory_is_written_again_once_however_often_it_is_opened(
        self, tmp_path: Path, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(renderer_module, "_LONGEST_STORING_SECONDS_KEPT_OPEN", 0)
        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
        written = mocker.spy(pdf_session.tempfile, "mkstemp")
        processes = record_processes(monkeypatch=monkeypatch)

        async def store_slowly(page_size: tuple[int, int]) -> tuple[int, int]:
            await asyncio.sleep(0.05)
            return page_size

        await pypdfium2_renderer.render_page_views(
            pdf_input=blank_pages_pdf(page_sizes=[(20, 20)] * 4),
            dpi=72,
            limits=PDF_READING_FALLBACK,
            encode_page_view=lambda page_view: page_view.size,
            store_page_view=store_slowly,
        )

        assert len(processes) == 4
        assert written.call_count == 2
        assert list(tmp_path.iterdir()) == []

    @needs_signals
    async def test_a_process_asked_to_stop_with_this_one_finishes_its_document(self, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch):
        read_here = mocker.spy(pdf_reader_program.PdfReader, "answer")
        started: list[ChildProcess] = []

        class _ProcessAskedToStop(ChildProcess):
            def __init__(self, **kwargs: Any) -> None:
                super().__init__(**kwargs)
                started.append(self)
                os.kill(self._process.pid, signal.SIGTERM)

        monkeypatch.setattr(pdf_session, "ChildProcess", _ProcessAskedToStop)

        async def ask_to_stop(_encoded: object) -> None:  # ruff: ignore[unused-async]
            os.kill(started[0]._process.pid, signal.SIGTERM)  # ruff: ignore[private-member-access] # pyright: ignore[reportPrivateUsage]

        page_views = await pypdfium2_renderer.render_page_views(
            pdf_input=blank_pages_pdf(page_sizes=[(20, 20)] * 2),
            dpi=72,
            limits=PDF_READING_FALLBACK,
            encode_page_view=_keep_pixels,
            store_page_view=ask_to_stop,
        )

        assert len(page_views) == 2
        assert len(started) == 1
        read_here.assert_not_called()

    async def test_what_the_interpreter_prints_as_it_starts_is_passed_over(
        self, tmp_path: Path, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch
    ):
        (tmp_path / "sitecustomize.py").write_text("print('Welcome', flush=True)", encoding="utf-8")
        monkeypatch.setattr(sys, "path", [str(tmp_path), *sys.path])
        read_here = mocker.spy(pdf_reader_program.PdfReader, "answer")

        texts = await asyncio.wait_for(pypdfium2_renderer.extract_text_from_pdf_pages(pdf_input=text_pages_pdf(page_texts=["Note"])), timeout=20)

        assert texts == ["Note"]
        read_here.assert_not_called()

    async def test_where_the_system_refuses_one_more_thread_the_pdf_is_read_here(self, monkeypatch: pytest.MonkeyPatch):
        processes = record_processes(monkeypatch=monkeypatch)

        class _RefusedThread(threading.Thread):
            @override
            def start(self) -> None:
                msg = "can't start new thread"
                raise RuntimeError(msg)

        monkeypatch.setattr(pdf_session.threading, "Thread", _RefusedThread)
        session = pdf_session.PdfSession()
        try:
            nb_pages = session.open(pdf_input=blank_pages_pdf(page_sizes=[(20, 20)] * 2))
        finally:
            session.close()

        assert nb_pages == 2
        [process] = processes
        # Closed only by `end`, once the process is stopped: `wait_for_exit` would stop one left behind, and hide it.
        assert process.from_child.closed
        # And stopped, rather than waited for until it finished.
        assert process.wait_for_exit() != 0

    async def test_an_answer_this_process_has_no_room_for_says_that_memory_ran_out(self, monkeypatch: pytest.MonkeyPatch):
        def read_all_but_text(*, stream: IO[bytes]) -> Frame:
            frame = read_frame(stream=stream)
            if "nb_characters" in frame.header:
                raise MemoryError
            return frame

        monkeypatch.setattr(pdf_session, "read_frame", read_all_but_text)

        with pytest.raises(ProcessOutOfMemoryError):
            await pypdfium2_renderer.extract_text_from_pdf_pages(pdf_input=text_pages_pdf(page_texts=["Note"]))

    async def test_no_room_for_the_first_words_of_the_process_says_that_memory_ran_out(self, monkeypatch: pytest.MonkeyPatch):
        def have_no_room(*, stream: IO[bytes]) -> None:  # ruff: ignore[unused-function-argument]
            raise MemoryError

        monkeypatch.setattr(pdf_session, "skip_to_start", have_no_room)

        with pytest.raises(ProcessOutOfMemoryError):
            await pypdfium2_renderer.count_pdf_pages(pdf_input=blank_pages_pdf(page_sizes=[(20, 20)]))

    @needs_signals
    async def test_a_process_paused_as_it_answers_gives_its_whole_answer(self, monkeypatch: pytest.MonkeyPatch):
        """A write that a pause interrupts returns early, having written a part."""
        monkeypatch.setenv("PYTHONUNBUFFERED", "1")
        process = ChildProcess(program=Path(pdf_reader_program.__file__), place=ProcessPlace.PDF_READING_PROCESS)
        try:
            skip_to_start(stream=process.from_child)
            read_frame(stream=process.from_child)
            write_frame(Frame(header={"call": "open"}, body=blank_pages_pdf(page_sizes=[(1000, 1000)])), stream=process.to_child)
            read_frame(stream=process.from_child)
            write_frame(Frame(header={"call": "draw_page", "page_index": 0, "scale": 1}), stream=process.to_child)
            # By then the pipe is full, and the process waits for it to be read.
            await asyncio.sleep(0.3)
            process_id = process._process.pid  # ruff: ignore[private-member-access] # pyright: ignore[reportPrivateUsage]
            os.kill(process_id, signal.SIGSTOP)
            os.kill(process_id, signal.SIGCONT)
            answer_read = asyncio.create_task(asyncio.to_thread(read_frame, stream=process.from_child))
            done, _ = await asyncio.wait({answer_read}, timeout=20)
            process.stop()
            answer = await answer_read
        finally:
            process.end()

        assert done
        assert len(answer.body) == 4 * 1000 * 1000

    @pytest.mark.skipif(sys.platform != "linux", reason="Only Linux tells the memory a process has held")
    async def test_the_pixels_of_one_page_are_gone_before_the_next_is_drawn(self, monkeypatch: pytest.MonkeyPatch):
        processes = record_processes(monkeypatch=monkeypatch)
        bitmap_bytes = 4 * 2000 * 2000
        most_held: list[int] = []

        async def note_most_held(_encoded: object) -> None:  # ruff: ignore[unused-async]
            process_id = processes[0]._process.pid  # ruff: ignore[private-member-access] # pyright: ignore[reportPrivateUsage]
            status = Path(f"/proc/{process_id}/status").read_text(encoding="ascii")
            most_held.append(int(status.partition("VmHWM:")[2].split()[0]) * 1024)

        def encode_nothing(_page_view: Image.Image) -> None:
            return None

        await pypdfium2_renderer.render_page_views(
            pdf_input=blank_pages_pdf(page_sizes=[(2000, 2000)] * 3),
            dpi=72,
            limits=PDF_READING_FALLBACK,
            encode_page_view=encode_nothing,
            store_page_view=note_most_held,
        )

        assert most_held[-1] - most_held[0] < bitmap_bytes / 2

    @pytest.mark.skipif(sys.platform != "linux", reason="Only Linux tells the memory a process holds")
    async def test_the_process_gives_back_the_memory_of_a_page_once_it_is_done_with_it(self, monkeypatch: pytest.MonkeyPatch):
        processes = record_processes(monkeypatch=monkeypatch)
        session = pdf_session.PdfSession()
        held: list[int] = []

        def note_held() -> None:
            process_id = processes[0]._process.pid  # ruff: ignore[private-member-access] # pyright: ignore[reportPrivateUsage]
            status = Path(f"/proc/{process_id}/status").read_text(encoding="ascii")
            held.append(int(status.partition("VmRSS:")[2].split()[0]) * 1024)

        try:
            # Many strings, since PDFium reads each up to a length.
            session.open(pdf_input=text_pages_pdf(page_texts=[") Tj (".join(["word " * 5000] * 20)]))
            note_held()
            session.ask("load_text", answer_type=LoadedText, page_index=0)
            note_held()
            session.ask("take_text", answer_type=EmptyAnswer)
            # Given back once the answer is written, before the next request is read.
            session.ask("page_sizes", answer_type=PageSizes)
            note_held()
        finally:
            session.close()

        opened, loaded, left = held
        assert loaded - opened > 10 * _MEGABYTE
        # A tenth, since the page's memory freed but kept by the process is well below half of what it took.
        assert left - opened < (loaded - opened) / 10

    async def test_nothing_here_keeps_the_pixels_of_a_page_its_reader_is_done_with(self):
        session = PdfSession()
        session.open(pdf_input=blank_pages_pdf(page_sizes=[(2000, 2000)]))
        tracemalloc.start()
        try:
            session.ask("draw_page", answer_type=DrawnPage, page_index=0, scale=1)
            # The thread that read the answer lets go of it just after handing it over.
            await asyncio.sleep(0.2)
            held, most_held = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
            session.close()

        bitmap_bytes = 4 * 2000 * 2000
        assert most_held > bitmap_bytes
        assert held < bitmap_bytes / 2

    async def test_the_characters_of_a_page_are_stated_while_its_text_is_taken(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        read_pdfs_with(_program(directory=tmp_path, code=_READY + "answer(nb_characters=10)\nasked()\ntime.sleep(60)"), monkeypatch=monkeypatch)

        with recording_work_policy(limits={WorkPlace.PDF_TEXT: 0}, limited_measure=WorkMeasure.SECONDS) as policy, pytest.raises(WorkRefusedError):
            await pypdfium2_renderer.extract_text_from_pdf_pages(pdf_input=blank_pages_pdf(page_sizes=[(20, 20)]))

        assert policy.amounts_at(place=WorkPlace.PDF_TEXT, measure=WorkMeasure.CHARACTERS) == [0, 10, 10]

    @pytest.mark.parametrize("place", [WorkPlace.PDF_TEXT, WorkPlace.EXTRACTED_IMAGES])
    async def test_the_work_policy_is_asked_each_second_a_page_takes(self, place: WorkPlace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        processes = record_processes(monkeypatch=monkeypatch)
        read_pdfs_with(_program(directory=tmp_path, code=_READY + "time.sleep(60)"), monkeypatch=monkeypatch)
        pdf = blank_pages_pdf(page_sizes=[(20, 20)])
        reading: Awaitable[object] = (
            pypdfium2_renderer.extract_text_from_pdf_pages(pdf_input=pdf)
            if place == WorkPlace.PDF_TEXT
            else pypdfium2_renderer.extract_embedded_images_from_pdf(pdf_input=pdf, limits=PDF_READING_FALLBACK, max_nb_images=None)
        )

        with recording_work_policy(limits={place: 0}, limited_measure=WorkMeasure.SECONDS) as policy, pytest.raises(WorkRefusedError):
            await reading

        assert policy.amounts_at(place=place, measure=WorkMeasure.SECONDS) == [0, 1]
        [process] = processes
        assert isinstance(process, ChildProcess)
        assert process.wait_for_exit() != 0
