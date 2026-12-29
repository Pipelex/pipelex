"""The most bytes a host lets the download of a given URL take.

A host that sets memory aside for a step's files before it runs the step knows, for each http(s) URL, how much it set
aside, which can be far less than `[runtime.network] max_fetch_bytes`. It puts those numbers in force around the step
with `bounding_fetched_bytes`, and every fetch the runtime makes
(`pipelex.tools.misc.file_fetch_utils`) reads the one of its URL as it works out its limit. A body past it is refused as
soon as it passes, with an error of its own, `RemoteFilePastHostBoundError`, so that the host tells a file larger than it
had set aside from one larger than the runtime fetches.

A bound rides a context variable: a task started inside the block, and a call run in a copy of its context, such as
`asyncio.to_thread` makes, are held to it, and another process does not see it. With no bound in force, nothing changes.
"""

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar

_MAX_BYTES_BY_URL: ContextVar[Mapping[str, int] | None] = ContextVar("fetched_max_bytes_by_url", default=None)


@contextmanager
def bounding_fetched_bytes(*, max_bytes_by_url: Mapping[str, int]) -> Generator[None]:
    """Hold every fetch the block makes to the most bytes `max_bytes_by_url` gives its URL.

    A URL is named as the value carries it, whatever address its redirects end at, and the bytes are those of the body
    once decoded. A bound can only lower what a fetch reads: one above the limit the fetch has anyway changes nothing,
    and where a block encloses this one, the smaller of the two bounds of a URL applies. A URL with no bound is fetched
    as it would be without this.

    Args:
        max_bytes_by_url: The most bytes to read from each URL, 0 or more.

    Raises:
        ValueError: A bound is negative.
    """
    if any(max_bytes < 0 for max_bytes in max_bytes_by_url.values()):
        msg = "The most bytes a host lets the download of a URL take cannot be negative."
        raise ValueError(msg)
    joined = dict(_MAX_BYTES_BY_URL.get() or {})
    for url, max_bytes in max_bytes_by_url.items():
        joined[url] = min(max_bytes, joined.get(url, max_bytes))
    token = _MAX_BYTES_BY_URL.set(joined)
    try:
        yield
    finally:
        _MAX_BYTES_BY_URL.reset(token)


def fetched_bytes_bound(*, url: str) -> int | None:
    """The most bytes a fetch made now may read from `url`, as the value carries it, or `None` when no host bounds it."""
    return (_MAX_BYTES_BY_URL.get() or {}).get(url)
