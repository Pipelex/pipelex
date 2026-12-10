"""The checks a fetch runs on what it fetched, before it hands the bytes back to whatever parses them.

A file given by an http(s) address is read when a step fetches it, which is when the standard has it judged against the
file formats of the slots it fills (spec: mthds-format.md, "File Formats", the first read): the `Content-Type` the
response answers with, else what its first bytes identify. Every fetch the runtime makes goes through
`pipelex.tools.misc.file_fetch_utils.fetch_file_and_content_type_from_url_httpx`, which runs the checks in force once the
body is read and before it returns it, so the table reader, an extractor, a converter or a prompt inlining a file all
refuse the same response the same way. An address handed to a model provider unread is never fetched here, so it is
never checked.

A pipe running live puts its check in force for the duration of its run (`checking_fetched_files`), so a fetch below it
is judged against its slots and against those of every pipe enclosing it, down to the run's entry pipe. The checks ride a
context variable, which a task started inside the block inherits; a fetch in another process, such as a host runtime's
activity, does not see them.
"""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar

FetchedFileCheck = Callable[[str, bytes, str | None], None]
"""A check of a fetched file: given the URL as requested, the body's first bytes and the response's bare media type, it
raises when the file is in none of the formats a slot receiving it takes, and returns otherwise."""

_FETCHED_FILE_CHECKS: ContextVar[tuple[FetchedFileCheck, ...]] = ContextVar("fetched_file_checks", default=())


@contextmanager
def checking_fetched_files(*, check: FetchedFileCheck | None) -> Generator[None]:
    """Put `check` in force, beside the checks already in force, for every fetch the block makes; `None` adds nothing."""
    if check is None:
        yield
        return
    token = _FETCHED_FILE_CHECKS.set((*_FETCHED_FILE_CHECKS.get(), check))
    try:
        yield
    finally:
        _FETCHED_FILE_CHECKS.reset(token)


def run_fetched_file_checks(*, url: str, head: bytes, media_type: str | None) -> None:
    """Run every check in force on a fetched file, the outermost pipe's first.

    Raises:
        Exception: What a check raises for a file in none of a receiving slot's formats.
    """
    for check in _FETCHED_FILE_CHECKS.get():
        check(url, head, media_type)
