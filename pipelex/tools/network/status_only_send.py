"""Send a call whose answer matters only by its status, and never read the answer's body.

A webhook delivery needs nothing from its receiver but the status: a ``2xx`` acknowledges the event, anything else is
a failed attempt. httpx reads and decodes a response's whole body before returning it unless the request is streamed,
so a receiver's reply, however large or however compressed, would be held in the sender's memory for no use. The call
is therefore sent streamed, asks for no content coding (``Accept-Encoding: identity``), and its response is closed
before any of its body is read: what the receiver sends after its status line and headers is never read at all.
"""

from collections.abc import Mapping
from typing import Any

import httpx

STATUS_ONLY_ACCEPT_ENCODING = "identity"
"""The ``Accept-Encoding`` a status-only call sends: its answer's body is never read, so no coding is asked for."""


async def post_reading_status_only(
    *,
    client: httpx.AsyncClient,
    url: str,
    headers: Mapping[str, str],
    content: bytes | None = None,
    json_body: Any = None,
    timeout: float | None = None,  # ruff: ignore[async-function-with-timeout] — httpx's own per-phase timeout, forwarded to the request
) -> httpx.Response:
    """POST ``content`` to ``url`` and return the response with its body unread and closed.

    The returned response carries the status and headers, so ``is_success``, ``status_code`` and ``raise_for_status``
    work on it; its body was never read, so reading it raises. A redirect is returned as its status, never followed, and
    every failure to send is httpx's, raised as httpx raises it.

    Args:
        client: The client to send through, whose transport applies.
        url: Where to send the call.
        headers: The call's headers; ``Accept-Encoding`` is set to ``identity`` whatever they say.
        content: The body of the call, as bytes.
        json_body: The body of the call as a value httpx writes as JSON, in place of ``content``.
        timeout: Seconds allowed for each phase of the call, or ``None`` for the client's own.

    Returns:
        The response, closed, its body unread.
    """
    request_headers = httpx.Headers(headers)
    request_headers["accept-encoding"] = STATUS_ONLY_ACCEPT_ENCODING
    request = client.build_request(
        "POST",
        url,
        content=content,
        json=json_body,
        headers=request_headers,
        timeout=timeout if timeout is not None else httpx.USE_CLIENT_DEFAULT,
    )
    # A redirect is answered as a status too, never followed: httpx following it would read the hop's body whole.
    response = await client.send(request, stream=True, follow_redirects=False)
    # Closing a streamed response unread leaves whatever the receiver sent after its headers in the socket, which the
    # connection is closed with: none of it is read, decoded or held.
    await response.aclose()
    return response
