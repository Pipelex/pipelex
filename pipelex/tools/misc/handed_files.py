"""The files a host has already fetched, which the steps it runs read in place of fetching them again.

A host may read a file before it runs the step the file is for, to count its cells or its pages. It hands what it read
over with `handing_files`, around the step, and every fetch the runtime makes of that URL
(`pipelex.tools.misc.file_fetch_utils`) is answered with those bytes, with no request: the step reads the very file the
host read, also when the URL answers a new one to each request.

A handed file rides a context variable: a task started inside the block, and a call run in a copy of its context, such
as `asyncio.to_thread` makes, are given it, and another process is not. Its bytes are never copied, and they stay in
memory until the block ends. With nothing handed over, nothing changes.
"""

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import NamedTuple


class HandedFile(NamedTuple):
    """A file as a fetch of its URL gives it: its bytes, once decoded, and the bare media type its server declared, if any."""

    raw_bytes: bytes
    media_type: str | None = None


_FILES_BY_URL: ContextVar[Mapping[str, HandedFile] | None] = ContextVar("handed_files_by_url", default=None)


@contextmanager
def handing_files(*, files_by_url: Mapping[str, HandedFile]) -> Generator[None]:
    """Answer every fetch the block makes of a URL of `files_by_url` with the file given for it, with no request.

    The file is held to what a download is held to: the limit of the fetch, and the file formats of the slots the URL
    fills. A bound the host set for the URL (`pipelex.tools.misc.fetched_byte_bounds`) is on a download, so it does not
    apply. Where a block encloses this one, this one's file of a URL is the one read.

    Args:
        files_by_url: The file of each URL, an http(s) one, named by the address fetched. That is the URL as the value
            carries it, except where a step fetches another address for it, such as the export of a Google Docs link,
            which is then fetched as usual.
    """
    token = _FILES_BY_URL.set({**(_FILES_BY_URL.get() or {}), **files_by_url})
    try:
        yield
    finally:
        _FILES_BY_URL.reset(token)


def handed_file(*, url: str) -> HandedFile | None:
    """The file a host handed over for `url`, or `None` when it is to be fetched."""
    return (_FILES_BY_URL.get() or {}).get(url)
