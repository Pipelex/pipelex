"""What a test watches of the PDFs read: the calls made to a document's reader, and the processes started to read them."""

import threading
from pathlib import Path
from typing import Any

import pytest
from pytest_mock import MockerFixture, MockType

from pipelex.system.child_process import ChildProcess
from pipelex.tools.pdf import pdf_session
from pipelex.tools.pdf.pdf_session import PdfSession


class ReaderCalls:
    """The calls made to the readers of the documents read since it was created, whichever process they run in."""

    def __init__(self, *, mocker: MockerFixture) -> None:
        self._ask: MockType = mocker.spy(PdfSession, "ask")
        self._close: MockType = mocker.spy(PdfSession, "close")

    def count(self, call: str) -> int:
        return sum(1 for made in self._ask.call_args_list if made.args[1] == call)

    @property
    def nb_closed(self) -> int:
        """How many documents were closed."""
        return self._close.call_count


def record_processes(*, monkeypatch: pytest.MonkeyPatch, first_started: threading.Event | None = None) -> list[ChildProcess]:
    """The processes started to read a PDF from now on, in the order they start, `first_started` being set at the first."""
    processes: list[ChildProcess] = []

    class _RecordedProcess(ChildProcess):
        def __init__(self, **kwargs: Any) -> None:
            super().__init__(**kwargs)
            processes.append(self)
            if first_started is not None:
                first_started.set()

    monkeypatch.setattr(pdf_session, "ChildProcess", _RecordedProcess)
    return processes


def read_pdfs_with(program: Path, *, monkeypatch: pytest.MonkeyPatch) -> None:
    """Have `program` read the PDFs, in the process started for each, in place of the one Pipelex ships."""
    monkeypatch.setattr(pdf_session, "_PROGRAM", program)


def read_pdfs_here(*, monkeypatch: pytest.MonkeyPatch) -> None:
    """Have the PDFs read in this process, as where no other can be started."""

    def _cannot_start(*, program: Path) -> bool:  # ruff: ignore[unused-function-argument]
        return False

    monkeypatch.setattr(pdf_session, "can_start_child_process", _cannot_start)
