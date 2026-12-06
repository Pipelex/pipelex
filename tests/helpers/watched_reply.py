"""A receiver's reply whose body records whether anyone read it, for the senders that read only a reply's status."""

import gzip
from collections.abc import AsyncIterator

import httpx
from typing_extensions import override


def twice_gzipped(*, data: bytes) -> bytes:
    """``data`` compressed twice over, as a reply declaring ``Content-Encoding: gzip, gzip`` carries it."""
    return gzip.compress(gzip.compress(data))


class WatchedReplyBody(httpx.AsyncByteStream):
    """A reply body that serves its bytes and records whether a reader asked for any of them."""

    def __init__(self, *, raw: bytes) -> None:
        self._raw = raw
        self.was_read = False
        self.was_closed = False

    @override
    async def __aiter__(self) -> AsyncIterator[bytes]:
        self.was_read = True
        yield self._raw

    @override
    async def aclose(self) -> None:
        self.was_closed = True


def compressed_reply(*, status_code: int, body: WatchedReplyBody) -> httpx.Response:
    """A reply declaring a stacked gzip coding over ``body``, the shape a status-only sender must never decode."""
    return httpx.Response(status_code, headers={"content-encoding": "gzip, gzip"}, stream=body)
