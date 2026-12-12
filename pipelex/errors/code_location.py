"""Where in the code a failure was raised, as the operator's diagnostics carry it: ``diagnostics.raised_at``.

A code location names a frame by the module it ran in, the function and the line, and by nothing else: never a value,
an argument, a local or the frame's source line, which can all hold a run's data, and never a file's path, which names
the machine's directories. The founder ruled on 2026-12-09 that a code location is safe to show the build assistant.

The location is read where the exception's traceback still exists, when the problem is built, and travels with the
problem as plain members, so a problem packed on a worker and recovered across a transport boundary keeps it.
"""

import re
import sys
from collections.abc import Iterable
from pathlib import Path
from types import FrameType, TracebackType
from typing import Any, NamedTuple, cast

from pydantic import BaseModel, ConfigDict, ValidationError

#: The top-level packages of the runtime's own code: ``pipelex`` and its sibling distributions, ``pipelex_*``.
_RUNTIME_PACKAGE = "pipelex"
_RUNTIME_SIBLING_PREFIX = "pipelex_"

#: What a module or a function name a far process wrote may hold to be kept: word characters, dots, dashes and the
#: angle brackets of a name such as ``<module>``, up to a bound; no space, quote, slash or other text that could carry
#: anything but a name.
_CODE_NAME_PATTERN = re.compile(r"[\w.<>-]{1,256}")

#: The label of a frame whose file is named by no path and no plain name: generated code whose pseudo-file name holds
#: a separator, which can be a path, or code compiled with an empty file name.
_UNNAMED_CODE = "<generated>"

#: What stands for a module or a function name a far process wrote that is no plain name, such as the
#: ``top-level template code`` Jinja gives a template's frames: the location keeps its line and its other name.
_UNREADABLE_NAME = "<unreadable>"

#: The separators of a file's path, on any system the file's code was compiled on.
_PATH_SEPARATORS = re.compile(r"[/\\]")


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

    @property
    def label(self) -> str:
        """The location as ``module:line in function``, the line left out when the interpreter knew none."""
        where = self.module if self.line is None else f"{self.module}:{self.line}"
        return f"{where} in {self.function}"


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


class _FrameReading(NamedTuple):
    """One frame of a traceback as a code location, and whether its code is the runtime's own."""

    location: CodeLocation
    is_runtime: bool


def _module_names_its_file(*, module: str, filename: str) -> bool:
    """Whether a module's dotted name is the tail of the path of the file its code came from.

    An imported module's name is its file's path below the directory it was imported from, ``asyncio.events`` for
    ``…/asyncio/events.py`` and ``pipelex.tools`` for ``…/pipelex/tools/__init__.py``, so the name says nothing of where
    the machine keeps it. A module loaded from a file under a name of the loader's choosing, as a method's Python file
    is under a name spelled from its absolute path, or a script run as ``__main__``, has a name that is no such tail.
    Code with a pseudo-file name, ``<string>`` for the methods a dataclass generates or ``<frozen …>``, runs in its
    module's globals, so its name is checked against the file of that module, and is kept with no check only for a
    module that has no file at all.
    """
    if filename.startswith("<"):
        module_object = sys.modules.get(module)
        if module_object is None:
            return False
        module_file = getattr(module_object, "__file__", None)
        if module_file is None:
            return True
        if not isinstance(module_file, str):
            return False
        filename = module_file
    path = Path(filename)
    if not path.name:
        return False
    parts = [*path.parent.parts, path.stem]
    if parts[-1] == "__init__":
        parts.pop()
    names = module.split(".")
    return parts[-len(names) :] == names


def _file_label(*, filename: str) -> str:
    """A frame's file named without its directories: its base name, a pseudo-file name such as ``<string>`` as it is."""
    if filename.startswith("<"):
        return _UNNAMED_CODE if _PATH_SEPARATORS.search(filename) else filename
    base_name = _PATH_SEPARATORS.split(filename)[-1]
    # A base name of dots alone, `.` or `..`, names a directory and no file.
    return base_name if base_name.strip(".") else _UNNAMED_CODE


def _frame_reading(*, frame: FrameType, line: int | None) -> _FrameReading:
    """A frame at ``line`` as a code location, and whether its code is the runtime's own.

    The module is the one the frame's code ran in, read from the frame's globals, when its name is the tail of its
    file's path (:func:`_module_names_its_file`), so the name is the module-relative path and never names the machine's
    directories; any other frame, such as one of a method's Python file whose module name is spelled from its absolute
    path, is named by its file's base name, and is never the runtime's, whatever that name reads. The interpreter gives
    no line for an instruction it has none for, and the location then has none.
    """
    code = frame.f_code
    module = frame.f_globals.get("__name__")
    verified = module if isinstance(module, str) and _module_names_its_file(module=module, filename=code.co_filename) else None
    location = CodeLocation(
        module=verified or _file_label(filename=code.co_filename),
        function=code.co_name,
        line=line if line is not None and line >= 0 else None,
    )
    return _FrameReading(location=location, is_runtime=verified is not None and _is_runtime_code(module=verified))


def _is_runtime_code(*, module: str) -> bool:
    """Whether a loaded module, its name checked against its file, is the runtime's own code.

    The runtime's ``pipelex_*`` distributions are packages, so a top-level ``pipelex_*`` module that is no package, such
    as a method's ``pipelex_helpers.py`` imported by its name, is the method's code and not the runtime's.
    """
    if not is_runtime_module(module=module):
        return False
    top_level = module.split(".", 1)[0]
    return top_level == _RUNTIME_PACKAGE or hasattr(sys.modules.get(top_level), "__path__")


def _traceback_readings(*, traceback: TracebackType | None) -> list[_FrameReading]:
    """Each frame of a traceback read as a code location, outermost first."""
    readings: list[_FrameReading] = []
    node = traceback
    while node is not None:
        # `tb_lineno` is `None` for an instruction with no line, whatever its stub says.
        line: int | None = node.tb_lineno
        readings.append(_frame_reading(frame=node.tb_frame, line=line))
        node = node.tb_next
    return readings


def traceback_locations(*, traceback: TracebackType | None) -> list[CodeLocation]:
    """Each frame of a traceback as a code location, outermost first."""
    return [reading.location for reading in _traceback_readings(traceback=traceback)]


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
    readings: list[_FrameReading] = []
    for node in chain:
        readings += _traceback_readings(traceback=node.__traceback__)
    if not readings:
        return None
    innermost = readings[-1]
    runtime = next((reading for reading in reversed(readings) if reading.is_runtime), None)
    if runtime is None or runtime is innermost:
        return RaiseSite(innermost=innermost.location)
    return RaiseSite(innermost=innermost.location, runtime=runtime.location)


def _reported_name(*, written: str) -> str:
    """A module or a function name a far process wrote, as it was when it is a plain name, else :data:`_UNREADABLE_NAME`."""
    return written if _CODE_NAME_PATTERN.fullmatch(written) else _UNREADABLE_NAME


def _reported_location(*, written: Any) -> CodeLocation | None:
    """A location a far process wrote, its names kept only as plain names, at a line no less than 0.

    A module or a function written as anything but a plain name is kept as :data:`_UNREADABLE_NAME`, so the location
    keeps its line and its other name; a location that is no module, function and line at all is not kept.
    """
    try:
        location = CodeLocation.model_validate(written)
    except ValidationError:
        return None
    if location.line is not None and location.line < 0:
        return None
    return CodeLocation(
        module=_reported_name(written=location.module),
        function=_reported_name(written=location.function),
        line=location.line,
    )


def reported_raise_site(*, written: Any) -> RaiseSite | None:
    """The raise site a report a far process wrote names, kept only as far as it names code by names and lines.

    A sandboxed function's report is a file the function can write itself, so the raise site is read from the report
    as it was written, before the problem around it is validated, and a location is kept only when its module and its
    function are names, as :data:`_CODE_NAME_PATTERN` reads them, and its line a line; nothing else of it is kept, since
    a location written another way could carry a run's data. A name that is no plain name, such as the
    ``top-level template code`` of a Jinja template's frame, is kept as :data:`_UNREADABLE_NAME`; an innermost frame
    that is no location at all drops the whole raise site, a runtime frame that is none drops that frame alone, and
    neither makes the report around it unread.

    Args:
        written: The ``raised_at`` member the report holds, as it was written.

    Returns:
        The raise site kept, or ``None`` when the report holds none worth keeping.
    """
    if not isinstance(written, dict):
        return None
    members = cast("dict[str, Any]", written)
    innermost = _reported_location(written=members.get("innermost"))
    if innermost is None:
        return None
    runtime_written = members.get("runtime")
    runtime = _reported_location(written=runtime_written) if runtime_written is not None else None
    return RaiseSite(innermost=innermost, runtime=runtime)
