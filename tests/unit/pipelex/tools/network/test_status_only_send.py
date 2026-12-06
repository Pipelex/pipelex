import httpx
import pytest

from pipelex.tools.network.status_only_send import post_reading_status_only
from tests.helpers.watched_reply import WatchedReplyBody, compressed_reply, twice_gzipped


@pytest.mark.asyncio(loop_scope="class")
class TestStatusOnlySend:
    async def test_the_reply_body_is_closed_unread_and_the_status_kept(self) -> None:
        """A compressed reply is neither read nor decoded: the response keeps its status, and its body is closed."""
        reply_body = WatchedReplyBody(raw=twice_gzipped(data=b"a" * 4096))
        sent: list[httpx.Request] = []

        def receiver(request: httpx.Request) -> httpx.Response:
            sent.append(request)
            return compressed_reply(status_code=202, body=reply_body)

        async with httpx.AsyncClient(transport=httpx.MockTransport(receiver)) as client:
            response = await post_reading_status_only(client=client, url="https://receiver.example.com/hook", content=b"{}", headers={})

        assert response.status_code == 202
        assert response.is_success
        assert reply_body.was_read is False
        assert reply_body.was_closed is True
        (request,) = sent
        assert request.headers["accept-encoding"] == "identity"
        assert request.content == b"{}"

    async def test_no_content_coding_is_asked_for_whatever_the_headers_say(self) -> None:
        sent: list[httpx.Request] = []

        def receiver(request: httpx.Request) -> httpx.Response:
            sent.append(request)
            return httpx.Response(204)

        async with httpx.AsyncClient(transport=httpx.MockTransport(receiver)) as client:
            await post_reading_status_only(
                client=client,
                url="https://receiver.example.com/hook",
                json_body={"state": "completed"},
                headers={"Accept-Encoding": "gzip", "X-Signature": "abc"},
            )

        (request,) = sent
        assert request.headers.get_list("accept-encoding") == ["identity"]
        assert request.headers["x-signature"] == "abc"
        assert request.headers["content-type"] == "application/json"
        assert request.content == b'{"state":"completed"}'

    async def test_a_redirect_is_answered_as_its_status_and_not_followed(self) -> None:
        sent: list[httpx.Request] = []

        def receiver(request: httpx.Request) -> httpx.Response:
            sent.append(request)
            return httpx.Response(307, headers={"location": "https://elsewhere.example.com/"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(receiver), follow_redirects=True) as client:
            response = await post_reading_status_only(client=client, url="https://receiver.example.com/hook", content=b"{}", headers={})

        assert response.status_code == 307
        assert [request.url.host for request in sent] == ["receiver.example.com"]
