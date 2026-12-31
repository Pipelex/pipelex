"""A process started for one piece of work, which runs one Python file and is gone when the work ends.

Work whose memory nothing tells beforehand, such as reading a PDF, runs in such a process, so that it cannot take down the one
that asked for it. The process runs the interpreter and the installed packages of the one that starts it, on these terms:

- It holds at most the memory a plugin allows for its work, if one does (``pipelex.system.process_memory``), and ends itself
  past it, which :meth:`ChildProcess.raise_if_out_of_memory` turns into the plugin's refusal.
- On Linux it is the first process stopped when the machine or the container runs out of memory, whether it has a cap or not.
- It receives the part of the environment an interpreter needs, and none of the secrets the environment may hold.

macOS and Windows tell a process neither how much memory it holds nor in which order processes are stopped, at least not
through Python's standard library: there it runs without a cap, and ends as any process does.
"""

import contextlib
import json
import os
import signal
import subprocess  # ruff: ignore[suspicious-subprocess-import] - it runs this interpreter on a file of the package
import sys
import threading
from collections.abc import Generator, Sequence
from pathlib import Path
from typing import IO

from pipelex.system import child_launcher
from pipelex.system.child_launcher import MEMORY_CAP_EXIT_CODE, REQUESTS_TO_STOP
from pipelex.system.exceptions import ProcessOutOfMemoryError, WorkRefusedError
from pipelex.system.process_memory import ProcessPlace, process_memory_cap

# The environment variables an interpreter and the libraries it loads may need to start as they do here.
_KEPT_VARIABLES = frozenset(
    {"HOME", "LANG", "PATH", "SYSTEMDRIVE", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR", "USERPROFILE", "VIRTUAL_ENV", "WINDIR", "__PYVENV_LAUNCHER__"}
)
_KEPT_VARIABLE_PREFIXES = ("DYLD_", "LC_", "LD_", "PYTHON")
# How long a process whose pipe closed is given to end, before it is stopped.
_EXIT_GRACE_SECONDS = 5.0


def can_start_child_process(*, program: Path) -> bool:
    """Whether this process has an interpreter to run `program` with, and the program as a file.

    An application frozen into one executable has no interpreter, a program that embeds Python names itself as one, and a
    package read from an archive has no files.
    """
    interpreter_name = os.path.basename(sys.executable or "").lower()
    has_interpreter = ("python" in interpreter_name or "pypy" in interpreter_name) and not getattr(sys, "frozen", False)
    return has_interpreter and program.is_file() and Path(child_launcher.__file__).is_file()


def _child_environment() -> dict[str, str]:
    environment = {name: value for name, value in os.environ.items() if name.upper() in _KEPT_VARIABLES or name.startswith(_KEPT_VARIABLE_PREFIXES)}
    # The same packages as here, however this process came to find them, and in the same order but for the working directory,
    # searched last: a file that happens to be there cannot stand for a module of the standard library or of a package.
    working_directory: str | None = None
    with contextlib.suppress(OSError):
        working_directory = os.getcwd()
    # Imports pass over an entry that is no text, such as a `Path`.
    search_path = [entry for entry in sys.path if isinstance(entry, str)]  # pyright: ignore[reportUnnecessaryIsInstance]
    entries = [entry for entry in search_path if entry and entry != working_directory]
    if working_directory is not None and len(entries) < len(search_path):
        entries.append(working_directory)
    environment["PYTHONPATH"] = os.pathsep.join(entries)
    return environment


@contextlib.contextmanager
def _requests_to_stop_held_back() -> Generator[None, None, None]:
    """Hold the requests to stop back from this thread for the block, and for good from a process started in it.

    Without this they would end a process that is still starting, before it can pass over them.
    """
    if sys.platform == "win32":
        yield
        return
    received = signal.pthread_sigmask(signal.SIG_BLOCK, REQUESTS_TO_STOP)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, received)


class ChildProcess:
    """A process running one Python file, which it is spoken to through its standard input and output.

    Attributes:
        place: The work the process is started for.
        to_child: What it reads.
        from_child: What it writes.
    """

    def __init__(self, *, program: Path, place: ProcessPlace, absent_modules: Sequence[str] = ()) -> None:
        """Start the process, with the cap the installed plugin gives for the ambient caller.

        Args:
            program: The Python file to run. It starts fast when it imports nothing of Pipelex.
            place: The work the process is started for.
            absent_modules: Modules the program does without, which importing then refuses, such as a heavy optional one.

        Raises:
            OSError: The system could not start it.
        """
        self.place = place
        self._cap = process_memory_cap(place=place)
        settings = {
            "program": str(program),
            "max_memory_bytes": self._cap.max_bytes if self._cap is not None else None,
            "absent_modules": list(absent_modules),
        }
        with _requests_to_stop_held_back():
            self._process = subprocess.Popen(  # ruff: ignore[subprocess-without-shell-equals-true]
                [sys.executable, "-P", child_launcher.__file__, json.dumps(settings)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=_child_environment(),
                # A console window would open for it on Windows. The flag exists there alone.
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        if self._process.stdin is None or self._process.stdout is None:
            msg = "The process was started without its pipes."
            raise RuntimeError(msg)
        self.to_child: IO[bytes] = self._process.stdin
        self.from_child: IO[bytes] = self._process.stdout
        self._stopped_here = threading.Event()

    @property
    def has_cap(self) -> bool:
        return self._cap is not None

    def stop(self) -> None:
        """Stop the process at once, whatever it is doing, from any thread."""
        if self._process.poll() is None:
            self._stopped_here.set()
            self._process.kill()

    def end(self) -> None:
        """Stop the process if it still runs, and let go of its pipes."""
        self.stop()
        self._process.wait()
        self.from_child.close()
        # What it ended before reading is still held for it, and closing writes it to a pipe nobody reads.
        with contextlib.suppress(OSError):
            self.to_child.close()

    def wait_for_exit(self) -> int:
        """The exit code of a process whose output has ended, which is stopped if it does not end by itself."""
        try:
            return self._process.wait(timeout=_EXIT_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            self.stop()
            return self._process.wait()

    def raise_if_out_of_memory(self) -> None:
        """Say why a process whose output has ended is gone, when memory is why.

        Raises:
            WorkRefusedError: It passed its cap: the plugin's refusal.
            ProcessOutOfMemoryError: The system stopped it, as it does when the machine or the container runs out of memory.
        """
        exit_code = self.wait_for_exit()
        if self._cap is not None and exit_code == MEMORY_CAP_EXIT_CODE:
            refusal = self._cap.refusal
            limit = f"the {self._cap.max_bytes} bytes of memory it may hold"
            msg = f"The work of '{self.place}' needed more than {limit}: {refusal.reason} {refusal.advice}"
            raise WorkRefusedError(msg, place=self.place, reason=refusal.reason, advice=refusal.advice)
        # Windows has no signals, and gives a process it stopped an exit code of its own.
        if sys.platform != "win32" and exit_code == -signal.SIGKILL and not self._stopped_here.is_set():
            msg = f"The process doing the work of '{self.place}' was stopped by the system, which most often means that memory ran out."
            raise ProcessOutOfMemoryError(msg, place=self.place)
