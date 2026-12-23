"""Keeps the signature of a presigned URL out of the request lines httpx logs."""

import logging
from collections.abc import Mapping

from typing_extensions import override

# What a presigned URL's query holds, whichever store signed it: `X-Amz-Signature`, `X-Goog-Signature`.
_SIGNATURE_MARK = "signature="


class SignedUrlLogFilter(logging.Filter):
    """Drops the query of every presigned URL a log record holds, since whoever reads that query can use the URL.

    httpx logs each request it sends at INFO with its whole URL. Pipelex sets that logger to WARNING by default, which a
    host's own logging settings may change.
    """

    @override
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, Mapping):
            record.args = {name: _without_signature(value=value) for name, value in record.args.items()}
        elif record.args:
            record.args = tuple(_without_signature(value=value) for value in record.args)
        return True


def _without_signature(*, value: object) -> object:
    """`value`, or, when it reads as a presigned URL, that URL without its query."""
    if isinstance(value, (int, float)):
        return value
    text = str(value)
    address, mark, query = text.partition("?")
    if not mark or _SIGNATURE_MARK not in query.lower():
        return value
    return f"{address}?…"


def hide_signed_urls_in_httpx_logs() -> None:
    """Install the filter on httpx's logger, once however often it is called."""
    httpx_logger = logging.getLogger("httpx")
    if not any(isinstance(log_filter, SignedUrlLogFilter) for log_filter in httpx_logger.filters):
        httpx_logger.addFilter(SignedUrlLogFilter())
