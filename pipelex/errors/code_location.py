"""Where in the code a failure was raised, as the operator's diagnostics carry it: ``diagnostics.raised_at``.

A code location names a frame by the module it ran in, the function and the line, and by nothing else: never a value,
an argument, a local or the frame's source line, which can all hold a run's data, and never a file's path, which names
the machine's directories. The founder ruled on 2026-12-09 that a code location is safe to show the build assistant.

The location is read where the exception's traceback still exists, when the problem is built, and travels with the
problem as plain members, so a problem packed on a worker and recovered across a transport boundary keeps it.
"""

import re
from collections.abc import Iterable
from pathlib import Path
from types import FrameType, TracebackType

from pydantic import BaseModel, ConfigDict

#: The top-level packages of the runtime's own code: ``pipelex`` and its sibling distributions, ``pipelex_*``.
_RUNTIME_PACKAGE = "pipelex"
_RUNTIME_SIBLING_PREFIX = "pipelex_"

#: What a module or a function name a far process wrote may hold to be kept: word characters, dots, dashes and the
#: angle brackets of a name such as ``<module>``, up to a bound; no space, quote, slash or other text that could carry
#: anything but a name.
_CODE_NAME_PATTERN = re.compile(r"[\w.<>-]{1,256}")


class CodeLocation(BaseModel):
    """One frame of a traceback, by its module, its function and its line.

    Attributes:
        module: The dotted name of the module the frame ran in, such as ``pipelex.tools.jinja2.jinja2_rendering``, or
            the base name of its file when no module holds the code, such as code compiled from a string.
        function: The name of the function the frame ran, such as ``render_jinja2_async``, or ``<module>``.
        line: The line the frame was at when the exception passed through it; absent when the interpreter knows none.
    """

    model_config = ConfigDict(frozen=True, extra="allow")

    module: str
    function: str
    line: int | None = None


class RaiseSite(BaseModel):
    """Where a failure was raised: the innermost frame of its traceback, and the innermost frame in the runtime's own code.

    Attributes:
        innermost: The frame the first exception of the failure's cause chain was raised from, which can be in the
            standard library or a third-party package, such as ``asyncio.events``.
        runtime: The innermost frame in the runtime's own code, the ``pipelex`` package or a ``pipelex_*`` one, which
            called into that code; absent when it is ``innermost`` itself, or when no frame of the traceback is the
            runtime's.
    """

    model_config = ConfigDict(frozen=True, extra="allow")

    innermost: CodeLocation
    runtime: CodeLocation | None = None


def _module_names_its_file(*, module: str, filename: str) -> bool:
    """Whether a module's dotted name is the tail of the path of the file its code came from, or the file is no path.

    An imported module's name is its file's path below the directory it was imported from, ``asyncio.events`` for
    ``…/asyncio/events.py`` and ``pipelex.tools`` for ``…/pipelex/tools/__init__.py``, so the name says nothing of where
    the machine keeps it. A module loaded from a file under a name of the loader's choosing, as a method's Python file
    is under a name spelled from its absolute path, or a script run as ``__main__``, has a name that is no such tail.
    Code of no file, ``<frozen importlib._bootstrap>`` or ``<string>``, has no path to give away.
    """
    if filename.startswith("<"):
        return True
    parts = list(Path(filename).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    names = module.split(".")
    return parts[-len(names) :] == names


def frame_location(*, frame: FrameType, line: int) -> CodeLocation:
    """The code location of a frame at ``line``: its module, else its file's base name, its function and the line.

    The module is the one the frame's code ran in, read from the frame's globals, when its name is the tail of its
    file's path, so the name is the module-relative path and never names the machine's directories; a frame of code no
    module holds, or of a module named another way, such as a method's Python file whose name is spelled from its
    absolute path, is named by its file's base name.
    """
    code = frame.f_code
    module = frame.f_globals.get("__name__")
    where: str
    if isinstance(module, str) and _module_names_its_file(module=module, filename=code.co_filename):
        where = module
    else:
        where = Path(code.co_filename).name
    return CodeLocation(module=where, function=code.co_name, line=line if line >= 0 else None)


def traceback_locations(*, traceback: TracebackType | None) -> list[CodeLocation]:
    """Each frame of a traceback as a code location, outermost first."""
    locations: list[CodeLocation] = []
    node = traceback
    while node is not None:
        locations.append(frame_location(frame=node.tb_frame, line=node.tb_lineno))
        node = node.tb_next
    return locations


def is_runtime_module(*, module: str) -> bool:
    """Whether a module is the runtime's own code: the ``pipelex`` package or a ``pipelex_*`` distribution's."""
    top_level = module.split(".", 1)[0]
    return top_level == _RUNTIME_PACKAGE or top_level.startswith(_RUNTIME_SIBLING_PREFIX)


def find_raise_site(*, chain: Iterable[BaseException]) -> RaiseSite | None:
    """Where a failure was raised, from the exceptions of its cause chain, outermost first; ``None`` when none has a traceback.

    Each exception's traceback runs from where it was caught down to where it was raised, and the cause of one was
    caught where that one was raised, so the chain's tracebacks, read one after the other, are the path down to the
    fault: its last frame is where the first exception, a foreign one behind a stand-in included, was raised, and the
    last of its frames in the runtime's own code is the runtime's call into the code that raised it.

    Args:
        chain: The failure and the exceptions along its cause chain, the failure first, as ``iter_cause_chain`` gives them.

    Returns:
        The raise site, or ``None`` when no exception of the chain was ever raised.
    """
    locations: list[CodeLocation] = []
    for node in chain:
        locations += traceback_locations(traceback=node.__traceback__)
    if not locations:
        return None
    innermost = locations[-1]
    runtime = next((location for location in reversed(locations) if is_runtime_module(module=location.module)), None)
    if runtime is innermost:
        runtime = None
    return RaiseSite(innermost=innermost, runtime=runtime)


def _is_code_location_shaped(*, location: CodeLocation) -> bool:
    """Whether a location a far process wrote names a module and a function by names alone, at a line no less than 0."""
    names_hold_only_names = bool(_CODE_NAME_PATTERN.fullmatch(location.module) and _CODE_NAME_PATTERN.fullmatch(location.function))
    return names_hold_only_names and (location.line is None or location.line >= 0)


def reported_raise_site(*, written: RaiseSite | None) -> RaiseSite | None:
    """The raise site a report a far process wrote names, kept only as far as it names code by names and lines.

    A sandboxed function's report is a file the function can write itself, so a location is kept only when its module
    and its function are names, as :data:`_CODE_NAME_PATTERN` reads them, and its line a line, and nothing else of it
    is kept: a location written another way could carry a run's data. An innermost frame written another way drops the
    whole raise site; a runtime frame written another way drops that frame alone.

    Args:
        written: The raise site the report holds.

    Returns:
        The raise site kept, or ``None`` when the report holds none worth keeping.
    """
    if written is None or not _is_code_location_shaped(location=written.innermost):
        return None
    innermost = CodeLocation(module=written.innermost.module, function=written.innermost.function, line=written.innermost.line)
    runtime: CodeLocation | None = None
    if written.runtime is not None and _is_code_location_shaped(location=written.runtime):
        runtime = CodeLocation(module=written.runtime.module, function=written.runtime.function, line=written.runtime.line)
    return RaiseSite(innermost=innermost, runtime=runtime)
