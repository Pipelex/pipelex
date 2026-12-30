"""One PDF being read, in a process of its own: the side that asks.

PDFium loads a page whole, and tells beforehand neither the memory nor the time it will take. So each PDF is read in a process
started for it (``pipelex.system.child_process``), which ends with the reading: a document the machine cannot hold, or one
PDFium cannot survive, ends that process and not this one, and a reading that is given up is stopped at once.

Where no process can be started, because this one is a frozen application or the system refuses, the PDF is read here as
Pipelex did before, PDFium being called by one thread at a time. A reading that has a memory cap is never done here.
"""

import contextlib
import io
import os
import queue
import shutil
import tempfile
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any, TypeVar

import pypdfium2 as pdfium
from pydantic import BaseModel, ConfigDict
from typing_extensions import override

from pipelex import log
from pipelex.base_exceptions import PipelexUnexpectedError
from pipelex.system.child_process import ChildProcess, can_start_child_process
from pipelex.system.exceptions import ProcessOutOfMemoryError
from pipelex.system.process_memory import ProcessPlace, process_memory_cap
from pipelex.tools.pdf import pdf_reader_program
from pipelex.tools.pdf.exceptions import PdfReadingStoppedError
from pipelex.tools.pdf.pdf_reader_program import Frame, PdfReader, read_frame, skip_to_start, write_frame

PdfInput = str | Path | bytes

_PROGRAM = Path(pdf_reader_program.__file__)
# pypdfium2 imports numpy when it is installed, for a conversion the program never makes, and that is most of its own start.
_ABSENT_MODULES = ("numpy",)
# How often a reading that waits for an answer asks whether it may go on waiting.
_SECONDS_BETWEEN_QUESTIONS = 1.0


class PdfAnswer(BaseModel):
    """The header of an answer. Subclasses say what each call returns."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class OpenedPdf(PdfAnswer):
    nb_pages: int


class PageSizes(PdfAnswer):
    """The size of each page in points, up to the first whose size cannot be read, for the reason in `unreadable`."""

    page_sizes: list[tuple[float, float]]
    unreadable: str | None


class DrawnPage(PdfAnswer):
    width: int
    height: int


class LoadedText(PdfAnswer):
    nb_characters: int


class LoadedImages(PdfAnswer):
    is_over: bool


class FoundImage(PdfAnswer):
    """An image a page shows: its pixels, its place as left, bottom, right and top, and the filters over its data."""

    width: int
    height: int
    position: tuple[float, float, float, float]
    filters: list[str]


class NextImage(PdfAnswer):
    """The next image of a page, if one was found among the `nb_objects` gone through, and whether the page has no more objects."""

    nb_objects: int
    image: FoundImage | None
    is_over: bool


class Jpeg2000Pixels(PdfAnswer):
    pixels: int | None


class EmptyAnswer(PdfAnswer):
    """The header of an answer made of its bytes alone."""


PdfAnswerT = TypeVar("PdfAnswerT", bound=PdfAnswer)


class _ReaderLink(ABC):
    """What a PDF's reader is spoken to through. Its calls block, and are made from one thread at a time, but for `stop`."""

    @abstractmethod
    def wait_until_ready(self) -> None:
        """Wait until the reader can open a document."""

    @abstractmethod
    def answer(self, request: Frame, *, while_waiting: Callable[[], None] | None) -> Frame: ...

    @abstractmethod
    def stop(self) -> None:
        """Stop what the reader is doing, from any thread, where that can be done."""

    @abstractmethod
    def close(self) -> None: ...


class _HeldPdf:
    """A PDF where its readers find it, the same for each: at its own path, or in a temporary file, read as it is needed.

    The temporary file is written for a PDF held in memory, and for one whose path has come to name another file, or none,
    since it was first opened.
    """

    def __init__(self, *, pdf_input: PdfInput) -> None:
        self._pdf_input = pdf_input
        self._path: Path | None = None
        self._first_opened: IO[bytes] | None = None
        self._written_path: Path | None = None
        self._was_opened = False

    def opening_request(self) -> Frame:
        """What asks a reader to open the PDF.

        Raises:
            FileNotFoundError: The path names no file.
        """
        if self._written_path is None:
            source: IO[bytes]
            if isinstance(self._pdf_input, bytes):
                source = io.BytesIO(self._pdf_input)
            else:
                path = self._own_path(pdf_input=self._pdf_input)
                if self._first_opened is None or self._is_first_opened(path=path):
                    return Frame(header={"call": "open", "path": str(path)})
                source = self._first_opened
            try:
                self._written_path = self._write(source=source)
            except OSError:
                # No directory to write to, or no room in it: the bytes themselves are handed over.
                source.seek(0)
                return Frame(header={"call": "open"}, body=source.read())
        return Frame(header={"call": "open", "path": str(self._written_path)})

    def _own_path(self, *, pdf_input: str | Path) -> Path:
        if self._path is None:
            path = Path(pdf_input).expanduser().resolve()
            if not path.is_file():
                raise FileNotFoundError(pdf_input)
            self._path = path
            # A file that cannot be opened is left to the reader, which says so.
            with contextlib.suppress(OSError):
                self._first_opened = path.open("rb")
        return self._path

    def _is_first_opened(self, *, path: Path) -> bool:
        try:
            return self._first_opened is not None and os.path.samestat(path.stat(), os.fstat(self._first_opened.fileno()))
        except OSError:
            return False

    @staticmethod
    def _write(*, source: IO[bytes]) -> Path:
        descriptor, name = tempfile.mkstemp(prefix="pipelex-", suffix=".pdf")
        path = Path(name)
        try:
            with os.fdopen(descriptor, "wb") as pdf_file:
                source.seek(0)
                shutil.copyfileobj(source, pdf_file)
        except OSError:
            path.unlink(missing_ok=True)
            raise
        return path

    def note_opened(self) -> None:
        """Remove the file written for the first reader, which has it open. One written for a later reader is kept for the next."""
        if not self._was_opened:
            self._was_opened = True
            self._remove_written()

    def forget(self) -> None:
        self._remove_written()
        if self._first_opened is not None:
            self._first_opened.close()

    def _remove_written(self) -> None:
        # Windows keeps a file that is open.
        if self._written_path is not None:
            with contextlib.suppress(OSError):
                self._written_path.unlink(missing_ok=True)
                self._written_path = None


class _ProcessNotStartedError(Exception):
    """The process could not run its program, for a reason that is not the document's."""


class _ReaderInAProcess(_ReaderLink):
    """A PDF read in a process started for it."""

    def __init__(self) -> None:
        """Start the process.

        Raises:
            _ProcessNotStartedError: The system could not start it, or the thread that reads its answers.
        """
        try:
            self._process = ChildProcess(program=_PROGRAM, place=ProcessPlace.PDF_READING_PROCESS, absent_modules=_ABSENT_MODULES)
        except OSError as exc:
            msg = f"The process that reads a PDF could not be started: {exc}"
            raise _ProcessNotStartedError(msg) from exc
        # Read in a thread of its own, since not every system lets a wait on a pipe be given a time.
        self._answers: queue.SimpleQueue[Frame | None] = queue.SimpleQueue()
        self._reader_thread = threading.Thread(target=self._read_answers, name="pipelex-pdf-answers", daemon=True)
        try:
            self._reader_thread.start()
        except RuntimeError as exc:
            # The system refuses one more thread.
            self._process.end()
            msg = f"The process that reads a PDF could not be listened to: {exc}"
            raise _ProcessNotStartedError(msg) from exc

    @override
    def wait_until_ready(self) -> None:
        """Wait until the process says it runs its program.

        Raises:
            _ProcessNotStartedError: It could not run its program.
            WorkRefusedError: It needed more memory than the installed plugin allows.
            ProcessOutOfMemoryError: Memory ran out.
        """
        first = self._answers.get()
        if first is None:
            self._process.raise_if_out_of_memory()
            msg = f"The process that reads a PDF ended as it started, with exit code {self._process.wait_for_exit()}."
            raise _ProcessNotStartedError(msg)
        self._raise_failure(header=first.header)

    def _read_answers(self) -> None:
        try:
            skip_to_start(stream=self._process.from_child)
            while True:
                # Given no name, so that a page's pixels are gone once whoever asked for them is done with them.
                self._answers.put(read_frame(stream=self._process.from_child))
        except MemoryError:
            # It is this process that has no room for the answer.
            self._answers.put(Frame(header={"failure": pdf_reader_program.MEMORY_FAILURE}))
        except (EOFError, OSError, ValueError, OverflowError):
            # The process has gone, or it wrote something else than a frame, whose length then means nothing.
            pass
        self._answers.put(None)

    @override
    def answer(self, request: Frame, *, while_waiting: Callable[[], None] | None) -> Frame:
        # A process already gone takes no request, and what it left to read says so.
        with contextlib.suppress(OSError):
            write_frame(request, stream=self._process.to_child)
        answer = self._next_answer(while_waiting=while_waiting)
        if answer is None:
            self._process.raise_if_out_of_memory()
            msg = "The PDF could not be read: the process reading it ended before it was done."
            raise PdfReadingStoppedError(msg)
        self._raise_failure(header=answer.header)
        return answer

    def _next_answer(self, *, while_waiting: Callable[[], None] | None) -> Frame | None:
        while True:
            try:
                return self._answers.get(timeout=None if while_waiting is None else _SECONDS_BETWEEN_QUESTIONS)
            except queue.Empty:
                if while_waiting is not None:
                    while_waiting()

    def _raise_failure(self, *, header: dict[str, Any]) -> None:
        failure = header.get("failure")
        message = str(header.get("message"))
        match failure:
            case None:
                return
            case pdf_reader_program.PDFIUM_FAILURE:
                raise pdfium.PdfiumError(message)
            case pdf_reader_program.VALUE_FAILURE:
                raise ValueError(message)
            case pdf_reader_program.SYSTEM_FAILURE:
                raise OSError(message)
            case pdf_reader_program.MEMORY_FAILURE:
                msg = "There was not enough memory to read the PDF."
                raise ProcessOutOfMemoryError(msg, place=ProcessPlace.PDF_READING_PROCESS)
            case _:
                # Neither PDFium nor Pillow raises anything else for a document, so this is a fault of the program.
                msg = f"The process that reads a PDF failed: {message}"
                raise PipelexUnexpectedError(msg)

    @override
    def stop(self) -> None:
        self._process.stop()

    @override
    def close(self) -> None:
        self._process.stop()
        # Its output ends with it, and the thread reading it with that.
        self._reader_thread.join()
        self._process.end()


class _ReaderHere(_ReaderLink):
    """A PDF read in this process, where no other can be started."""

    # PDFium is not made to be called from several threads at once, whichever documents they read.
    _pdfium_lock = threading.Lock()

    def __init__(self) -> None:
        self._reader = PdfReader()

    @override
    def wait_until_ready(self) -> None:
        """There is nothing to wait for."""

    @override
    def answer(self, request: Frame, *, while_waiting: Callable[[], None] | None) -> Frame:
        with self._pdfium_lock:
            return self._reader.answer(request)

    @override
    def stop(self) -> None:
        """Nothing stops PDFium in this process: the call under way goes to its end."""

    @override
    def close(self) -> None:
        with self._pdfium_lock:
            self._reader.close()


class PdfSession:
    """One PDF open for reading, until it is closed. Its calls block, and are made from one thread at a time, but for `stop`.

    Between `leave` and the next `open` nothing reads the PDF, whose pages stay the same.
    """

    def __init__(self) -> None:
        self._reader: _ReaderLink | None = None
        self._held_pdf: _HeldPdf | None = None
        self._is_stopped = False

    def open(self, *, pdf_input: PdfInput) -> int:
        """Open the PDF, for the first time or again once it was left, and return how many pages it has.

        Raises:
            FileNotFoundError: The path names no file.
            pdfium.PdfiumError: PDFium could not open it.
            PipelexUnexpectedError: No process can be started, and the reading has a cap this process cannot hold it to.
            PdfReadingStoppedError: The document ended the process reading it, or the reading was given up.
            WorkRefusedError: The reading needed more memory than the installed plugin allows.
            ProcessOutOfMemoryError: Memory ran out.
        """
        if self._held_pdf is None:
            self._held_pdf = _HeldPdf(pdf_input=pdf_input)
        opening_request = self._held_pdf.opening_request()
        reader = self._start_reader()
        answer = reader.answer(opening_request, while_waiting=None)
        self._held_pdf.note_opened()
        return OpenedPdf.model_validate(answer.header).nb_pages

    def _start_reader(self) -> _ReaderLink:
        """A reader in a process of its own, or in this one when no other can be started and the reading has no memory cap.

        Raises:
            PdfReadingStoppedError: The reading was given up meanwhile, so nothing opens the PDF.
        """
        reason = "this one has no interpreter to start it with"
        if can_start_child_process(program=_PROGRAM):
            try:
                return self._keep(reader=_ReaderInAProcess())
            except _ProcessNotStartedError as exc:
                reason = str(exc)
                self.leave()
        if self._is_stopped:
            # A process stopped as it starts looks like one that could not start.
            msg = "The PDF was not read: its reading was given up."
            raise PdfReadingStoppedError(msg)
        if process_memory_cap(place=ProcessPlace.PDF_READING_PROCESS) is not None:
            msg = f"A PDF whose reading has a memory cap is read in a process of its own, and none could be started: {reason}"
            raise PipelexUnexpectedError(msg)
        log.debug("A PDF is read in this process, since no other could be started", fields={"reason": reason})
        return self._keep(reader=_ReaderHere())

    def _keep(self, *, reader: _ReaderLink) -> _ReaderLink:
        """Have `stop` and `close` reach the reader from now on, while it gets ready included."""
        self._reader = reader
        if self._is_stopped:
            # Given up before there was a reader to stop.
            reader.stop()
        reader.wait_until_ready()
        return reader

    def ask(
        self,
        call: str,
        *,
        answer_type: type[PdfAnswerT],
        while_waiting: Callable[[], None] | None = None,
        **arguments: Any,
    ) -> tuple[PdfAnswerT, bytes | memoryview]:
        """Have the PDF's reader do one thing, and return the header and the bytes of its answer.

        Args:
            call: What to do, one of the calls of `PdfReader`.
            answer_type: What its answer's header holds.
            while_waiting: Called about once a second until the answer comes; what it raises ends the wait, after which the
                PDF is only to be closed. A PDF read in this process never calls it.
            arguments: The arguments of the call.

        Raises:
            pdfium.PdfiumError: PDFium could not do it.
            PdfReadingStoppedError: The document ended the process reading it.
            WorkRefusedError: The reading needed more memory than the installed plugin allows.
            ProcessOutOfMemoryError: Memory ran out.
        """
        if self._reader is None:
            msg = "The PDF is asked for a page before it is open."
            raise PipelexUnexpectedError(msg)
        answer = self._reader.answer(Frame(header={"call": call, **arguments}), while_waiting=while_waiting)
        return answer_type.model_validate(answer.header), answer.body

    def stop(self) -> None:
        """Have the call under way end as soon as it can, from any thread."""
        self._is_stopped = True
        if self._reader is not None:
            self._reader.stop()

    def leave(self) -> None:
        """End what reads the PDF, which may be opened again."""
        if self._reader is not None:
            self._reader.close()
            self._reader = None

    def close(self) -> None:
        self.leave()
        if self._held_pdf is not None:
            self._held_pdf.forget()
