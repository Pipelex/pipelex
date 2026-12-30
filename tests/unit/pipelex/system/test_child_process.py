"""A process started for one piece of work: what it receives, the memory it may hold, and what its end says."""

import json
import os
import subprocess  # ruff: ignore[suspicious-subprocess-import] - it runs this interpreter on a file of the test
import sys
import time
from pathlib import Path

import pytest

from pipelex.errors.problem import ProblemView
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.system import child_launcher, child_process
from pipelex.system.caller_identity import CallerIdentity, scoped_caller_identity
from pipelex.system.child_process import ChildProcess, can_start_child_process
from pipelex.system.exceptions import ProcessOutOfMemoryError, WorkRefusedError
from pipelex.system.process_memory import ProcessPlace, process_memory_cap
from tests.helpers.process_memory import MEMORY_REFUSAL, process_memory_capped

_MEGABYTE = 1024 * 1024
_HOLD_MEMORY = "import time\nheld = bytearray(b'x' * (200 * 1024 * 1024))\nprint('held', flush=True)\ntime.sleep(0.1)\n"
needs_linux = pytest.mark.skipif(sys.platform != "linux", reason="Only Linux tells a process the memory it holds")


def _program(*, directory: Path, code: str) -> Path:
    path = directory / "program.py"
    path.write_text(code, encoding="utf-8")
    return path


def _output_of(process: ChildProcess) -> bytes:  # kw-only: ignore
    try:
        output = process.from_child.read()
        process.raise_if_out_of_memory()
        return output
    finally:
        process.end()


class TestChildProcess:
    def test_it_receives_the_packages_of_this_process_and_none_of_its_secrets(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("OPENAI_API_KEY", "a-secret")
        monkeypatch.setenv("LC_ALL", "C.UTF-8")
        # Imports pass over an entry that is no text.
        monkeypatch.setattr(sys, "path", [tmp_path, str(tmp_path / "packages"), *sys.path])
        program = _program(directory=tmp_path, code="import json, os, sys\nprint(json.dumps([dict(os.environ), sys.path]))")

        environment, search_path = json.loads(_output_of(ChildProcess(program=program, place=ProcessPlace.PDF_READING_PROCESS)))

        assert "OPENAI_API_KEY" not in environment
        assert environment["LC_ALL"] == "C.UTF-8"
        assert str(tmp_path / "packages") in search_path

    def test_the_working_directory_is_searched_last(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        working_directory = tmp_path / "work"
        working_directory.mkdir()
        (working_directory / "decimal.py").write_text("raise RuntimeError('the wrong module')", encoding="utf-8")
        (working_directory / "module_of_the_work.py").write_text("", encoding="utf-8")
        monkeypatch.chdir(working_directory)
        monkeypatch.setattr(sys, "path", [str(working_directory), *sys.path])
        program = _program(directory=tmp_path, code="import decimal, module_of_the_work\nprint('ran')")

        assert _output_of(ChildProcess(program=program, place=ProcessPlace.PDF_READING_PROCESS)).strip() == b"ran"

    def test_an_absent_module_reads_as_not_installed(self, tmp_path: Path):
        program = _program(directory=tmp_path, code="try:\n    import colorsys\nexcept ImportError:\n    print('absent')")

        output = _output_of(ChildProcess(program=program, place=ProcessPlace.PDF_READING_PROCESS, absent_modules=["colorsys"]))

        assert output.strip() == b"absent"

    @pytest.mark.skipif(sys.platform == "win32", reason="Windows does not tell a process that its parent is gone")
    def test_it_ends_after_the_program_that_started_it_whatever_it_is_doing(self, tmp_path: Path):
        beats = tmp_path / "beats"
        program = _program(directory=tmp_path, code=f"import time\nwhile True:\n    open({str(beats)!r}, 'a').write('.')\n    time.sleep(0.02)\n")
        parent = tmp_path / "parent.py"
        parent.write_text(
            "import os, time\n"
            "from pathlib import Path\n"
            "from pipelex.system.child_process import ChildProcess\n"
            "from pipelex.system.process_memory import ProcessPlace\n"
            f"process = ChildProcess(program=Path({str(program)!r}), place=ProcessPlace.PDF_READING_PROCESS)\n"
            f"while not Path({str(beats)!r}).exists():\n    time.sleep(0.02)\n"
            "os._exit(0)\n",
            encoding="utf-8",
        )
        subprocess.run([sys.executable, str(parent)], check=True, timeout=60)  # ruff: ignore[subprocess-without-shell-equals-true]

        deadline = time.monotonic() + 20
        nb_beats = -1
        while (nb_beats_now := beats.stat().st_size) != nb_beats and time.monotonic() < deadline:
            nb_beats = nb_beats_now
            time.sleep(0.5)

        assert nb_beats_now == nb_beats

    @needs_linux
    def test_linux_stops_it_first_when_memory_runs_out(self, tmp_path: Path):
        program = _program(directory=tmp_path, code="print(open('/proc/self/oom_score_adj').read())")

        assert _output_of(ChildProcess(program=program, place=ProcessPlace.PDF_READING_PROCESS)).strip() == b"1000"

    @needs_linux
    def test_past_its_cap_it_ends_with_the_refusal_of_the_plugin(self, tmp_path: Path):
        program = _program(directory=tmp_path, code=_HOLD_MEMORY)

        with process_memory_capped(max_bytes=100 * _MEGABYTE) as requests, pytest.raises(WorkRefusedError) as exc_info:
            _output_of(ChildProcess(program=program, place=ProcessPlace.DOCUMENT_PRINT_PROCESS))

        assert [request.place for request in requests] == [ProcessPlace.DOCUMENT_PRINT_PROCESS]
        problem = exc_info.value.to_problem(view=ProblemView.CALLER).to_wire()
        assert problem["code"] == PipelexErrorCode.DEPLOYMENT_WORK_REFUSED
        assert problem.get("params") == {"place": "document_print_process", "reason": MEMORY_REFUSAL.reason, "advice": MEMORY_REFUSAL.advice}

    def test_within_its_cap_or_without_one_it_does_its_work(self, tmp_path: Path):
        program = _program(directory=tmp_path, code=_HOLD_MEMORY)

        with process_memory_capped(max_bytes=600 * _MEGABYTE):
            capped = ChildProcess(program=program, place=ProcessPlace.PDF_READING_PROCESS)
        free = ChildProcess(program=program, place=ProcessPlace.PDF_READING_PROCESS)

        assert [_output_of(process).strip() for process in (capped, free)] == [b"held", b"held"]

    def test_a_system_that_tells_nothing_of_memory_runs_it_without_a_cap(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """As macOS and Windows do, which have none of the files Linux describes a process with."""
        launcher = tmp_path / "launcher.py"
        launcher.write_text(Path(child_launcher.__file__).read_text(encoding="utf-8").replace("/proc/self/", "/no-such-directory/"), encoding="utf-8")
        monkeypatch.setattr(child_process.child_launcher, "__file__", str(launcher))
        program = _program(directory=tmp_path, code=_HOLD_MEMORY)

        with process_memory_capped(max_bytes=_MEGABYTE):
            process = ChildProcess(program=program, place=ProcessPlace.PDF_READING_PROCESS)

        assert _output_of(process).strip() == b"held"

    @needs_linux
    def test_with_a_cap_it_does_not_go_on_once_its_memory_cannot_be_told(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        memory_file = tmp_path / "statm"
        memory_file.write_text("1 1", encoding="ascii")
        launcher = tmp_path / "launcher.py"
        launcher.write_text(Path(child_launcher.__file__).read_text(encoding="utf-8").replace("/proc/self/statm", str(memory_file)), encoding="utf-8")
        monkeypatch.setattr(child_process.child_launcher, "__file__", str(launcher))
        program = _program(directory=tmp_path, code=f"import os, time\nos.unlink({str(memory_file)!r})\ntime.sleep(20)\nprint('went on')")

        with process_memory_capped(max_bytes=_MEGABYTE):
            process = ChildProcess(program=program, place=ProcessPlace.PDF_READING_PROCESS)

        assert _output_of(process) == b""

    @pytest.mark.skipif(sys.platform == "win32", reason="Windows has no signals")
    def test_stopped_by_the_system_it_says_that_memory_ran_out(self, tmp_path: Path):
        program = _program(directory=tmp_path, code="import os, signal\nos.kill(os.getpid(), signal.SIGKILL)")

        with pytest.raises(ProcessOutOfMemoryError) as exc_info:
            _output_of(ChildProcess(program=program, place=ProcessPlace.PDF_READING_PROCESS))

        problem = exc_info.value.to_problem(view=ProblemView.CALLER).to_wire()
        assert problem["code"] == PipelexErrorCode.DEPLOYMENT_WORK_OUT_OF_MEMORY
        assert problem.get("params") == {"place": "pdf_reading_process"}

    def test_stopped_here_or_ended_by_itself_it_says_nothing_of_memory(self, tmp_path: Path):
        waiting = ChildProcess(program=_program(directory=tmp_path, code="input()"), place=ProcessPlace.PDF_READING_PROCESS)
        waiting.stop()
        waiting.raise_if_out_of_memory()
        waiting.end()
        ended = ChildProcess(program=_program(directory=tmp_path, code="raise SystemExit(3)"), place=ProcessPlace.PDF_READING_PROCESS)

        assert _output_of(ended) == b""

    def test_the_cap_is_asked_for_the_ambient_caller(self):
        caller = CallerIdentity(user_id="someone")

        with process_memory_capped(max_bytes=_MEGABYTE) as requests, scoped_caller_identity(caller_identity=caller):
            cap = process_memory_cap(place=ProcessPlace.PDF_READING_PROCESS)

        assert cap is not None
        assert cap.max_bytes == _MEGABYTE
        assert [request.caller_identity for request in requests] == [caller]
        assert process_memory_cap(place=ProcessPlace.PDF_READING_PROCESS) is None

    def test_a_program_that_embeds_python_starts_no_process(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        program = _program(directory=tmp_path, code="")
        assert can_start_child_process(program=program)
        assert not can_start_child_process(program=tmp_path / "absent.py")

        monkeypatch.setattr(sys, "frozen", True, raising=False)
        assert not can_start_child_process(program=program)
        monkeypatch.delattr(sys, "frozen")

        for executable in ("", os.path.join(os.sep, "usr", "bin", "web-server")):
            monkeypatch.setattr(sys, "executable", executable)
            assert not can_start_child_process(program=program)
