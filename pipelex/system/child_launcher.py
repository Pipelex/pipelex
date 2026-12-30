"""What a process started by ``pipelex.system.child_process`` runs first: it prepares the process, then runs the program.

It is run as a file, never imported by the child as a module of Pipelex, whose package takes longer to import than most of
these processes take to do their work. So it imports nothing but the standard library, and neither may a program it runs import
Pipelex if it is to start fast.

Its one argument is a JSON object: `program`, the path of the Python file to run; `max_memory_bytes`, the most memory the
process may hold, or null; and `absent_modules`, the modules the program does without, which importing refuses.
"""

import contextlib
import json
import os
import runpy
import signal
import sys
import threading
import time
from pathlib import Path

# How the process ends when it passes its cap. No Python program ends so by itself, nor does one stopped by a signal.
MEMORY_CAP_EXIT_CODE = 117
# How often the process looks at the memory it holds: often enough that it ends within a few megabytes of its cap.
_SECONDS_BETWEEN_LOOKS = 0.005
# Of the processes of a machine or a container out of memory, Linux stops the one with the highest score, which grows with the
# memory held. This is the most a process may add to its own.
_FIRST_TO_BE_STOPPED = "1000"
# What asks a program to stop, from its terminal or from the system.
REQUESTS_TO_STOP = (signal.SIGINT, signal.SIGTERM)
# How often the process looks whether the program that started it is still there.
_SECONDS_BETWEEN_LOOKS_AT_THE_PARENT = 1.0
_LINUX_MEMORY_FILE = "/proc/self/statm"


def _held_memory_bytes() -> int:
    # The second field counts the pages the process holds in memory.
    return int(Path(_LINUX_MEMORY_FILE).read_bytes().split()[1]) * os.sysconf("SC_PAGE_SIZE")


def can_hold_a_cap() -> bool:
    """Whether a process can look at the memory it holds on this system, which Linux alone tells it."""
    try:
        return _held_memory_bytes() > 0
    except (OSError, ValueError, IndexError):
        return False


def _be_stopped_first() -> None:
    """Have Linux stop this process, rather than the one that started it, when memory runs out; any other system is left as it is."""
    with contextlib.suppress(OSError):
        Path("/proc/self/oom_score_adj").write_text(_FIRST_TO_BE_STOPPED, encoding="ascii")


def _end_past(*, max_memory_bytes: int) -> None:
    """Watch the memory this process holds, and end the process at once when it passes the cap.

    The process ends itself rather than have the system refuse it memory: a library whose allocation is refused may leave out
    what it was for, such as an image of a page, and go on as if nothing had happened.
    """
    try:
        while _held_memory_bytes() <= max_memory_bytes:
            time.sleep(_SECONDS_BETWEEN_LOOKS)
    except Exception:  # ruff: ignore[blind-except] - whatever keeps it from looking, the process may not go on unwatched
        os._exit(1)
    os._exit(MEMORY_CAP_EXIT_CODE)


def _end_after(*, parent_id: int) -> None:
    """End the process once the one that started it is gone, whatever it is doing. On Windows the parent never changes."""
    while os.getppid() == parent_id:
        time.sleep(_SECONDS_BETWEEN_LOOKS_AT_THE_PARENT)
    os._exit(1)


def main() -> None:
    settings = json.loads(sys.argv[1])
    # Asked to stop together with the program that started it, as when a service is, this process leaves it to that program to
    # finish its work or not: it ends when that program stops it or is gone.
    for request_to_stop in REQUESTS_TO_STOP:
        signal.signal(request_to_stop, signal.SIG_IGN)
    threading.Thread(target=_end_after, kwargs={"parent_id": os.getppid()}, daemon=True).start()
    _be_stopped_first()
    max_memory_bytes: int | None = settings["max_memory_bytes"]
    if max_memory_bytes is not None and can_hold_a_cap():
        threading.Thread(target=_end_past, kwargs={"max_memory_bytes": max_memory_bytes}, daemon=True).start()
    for module_name in settings["absent_modules"]:
        # What `import` reads as a module that is not installed.
        sys.modules[module_name] = None  # type: ignore[assignment] # pyright: ignore[reportArgumentType]
    runpy.run_path(settings["program"], run_name="__main__")


if __name__ == "__main__":
    main()
