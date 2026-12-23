"""The Pipelex platform's storage: what it sends, the address it answers, and how each failure reads."""

import asyncio
import logging
import traceback
from typing import Any

import httpx
import pytest
from mthds.protocol.problem.registry import CoreCode
from pipelex_sdk.client import PipelexAPIClient
from pytest_mock import MockerFixture

from pipelex.errors.problem import ProblemView
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.tools.storage import pipelex_api_storage_provider
from pipelex.tools.storage.exceptions import (
    StorageFileNotFoundError,
    StorageInvalidUriError,
    StorageKeyedWriteUnsupportedError,
    StoragePipelexApiError,
)
from pipelex.tools.storage.pipelex_api_storage_provider import PipelexApiStorageProvider, file_name_of_key
from tests.unit.pipelex.tools.storage.fake_pipelex_platform import (
    API_KEY,
    ORG_SCOPE,
    SIGNATURE,
    FakePipelexPlatform,
    make_api_client,
    problem_answer,
    sha256_of,
)

DATA = b"some text"
KEY = "run/scope/generated/report.txt"
GRANTED_URI = f"pipelex-storage://{ORG_SCOPE}/assets/{sha256_of(data=DATA)}.txt"


@pytest.fixture
def platform(mocker: MockerFixture) -> FakePipelexPlatform:
    fake_platform = FakePipelexPlatform()

    async def _handle(_transport: httpx.AsyncHTTPTransport, request: httpx.Request) -> httpx.Response:
        return await fake_platform.handle(request)

    mocker.patch.object(httpx.AsyncHTTPTransport, "handle_async_request", autospec=True, side_effect=_handle)
    mocker.patch.object(pipelex_api_storage_provider, "RETRY_DELAYS_SECONDS", (0.0, 0.0))
    mocker.patch.object(pipelex_api_storage_provider, "SETTLE_DELAYS_SECONDS", (0.0, 0.0, 0.0))
    return fake_platform


@pytest.fixture
def provider() -> PipelexApiStorageProvider:
    return PipelexApiStorageProvider(make_api_client=make_api_client, workspace_id=None)


def _assert_holds_no_secret(*, exc: BaseException) -> None:
    printed = "".join(traceback.format_exception(exc)) + repr(exc)
    assert API_KEY not in printed
    assert SIGNATURE not in printed


class TestPipelexApiStorageWrites:
    @pytest.mark.asyncio
    async def test_a_file_is_sent_once_and_read_back_at_the_address_the_platform_chose(
        self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider
    ) -> None:
        uri = await provider.store(data=DATA, key=KEY, content_type="text/plain; charset=utf-8", metadata={"origin": "test"})

        assert uri == GRANTED_URI
        assert platform.grants[0] == {
            "filename": "report.txt",
            "size": len(DATA),
            "sha256": sha256_of(data=DATA),
            "content_type": "text/plain",
        }
        assert platform.count(kind="put") == 1
        stored = await provider.load_with_metadata(uri)
        assert (stored.data, stored.mime_type) == (DATA, "text/plain")

    @pytest.mark.asyncio
    async def test_the_key_goes_to_the_api_alone(self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider) -> None:
        uri = await provider.store(data=DATA, key=KEY)
        await provider.load(uri)

        for request in platform.requests:
            is_to_api = request.url.host == "api.pipelex.test"
            assert (request.headers.get("Authorization") == f"Bearer {API_KEY}") is is_to_api
            assert "pipelex-cli" not in request.headers.get("User-Agent", "")

    @pytest.mark.asyncio
    async def test_bytes_already_held_are_not_sent_again(self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider) -> None:
        first_uri = await provider.store(data=DATA, key=KEY)
        second_uri = await provider.store(data=DATA, key=KEY)

        assert first_uri == second_uri
        assert platform.count(kind="put") == 1

    @pytest.mark.parametrize(
        "failures",
        [
            pytest.param([problem_answer(status=503, code="runtime.unavailable", retry="yes") for _ in range(3)], id="unavailable-throughout"),
            pytest.param([problem_answer(status=429, code="request.rate_limited", retry="yes", retry_after=3600)], id="asked-to-wait-long"),
        ],
    )
    @pytest.mark.asyncio
    async def test_a_file_sent_is_served_though_asking_for_it_to_be_looked_at_fails(
        self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider, mocker: MockerFixture, failures: list[httpx.Response]
    ) -> None:
        platform.settles_after_links = 2
        self._fail_grants_once_sent(platform=platform, mocker=mocker, failures=failures)

        assert await provider.store(data=DATA, key=KEY) == GRANTED_URI
        assert platform.count(kind="put") == 1
        assert platform.queued["grant"] == []

    @pytest.mark.asyncio
    async def test_a_key_refused_once_the_file_is_sent_is_an_error(
        self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider, mocker: MockerFixture
    ) -> None:
        self._fail_grants_once_sent(platform=platform, mocker=mocker, failures=[problem_answer(status=401, code="auth.invalid")])

        with pytest.raises(StoragePipelexApiError) as exc_info:
            await provider.store(data=DATA, key=KEY)
        assert exc_info.value.resolve_error_code() == PipelexErrorCode.CONFIG_CREDENTIAL_REFUSED
        assert platform.count(kind="links") == 0

    @staticmethod
    def _fail_grants_once_sent(*, platform: FakePipelexPlatform, mocker: MockerFixture, failures: list[httpx.Response]) -> None:
        """Have the platform fail the grants asked for after the file is sent, and none before."""
        original_handle = platform.handle

        async def _handle(request: httpx.Request) -> httpx.Response:
            answer = await original_handle(request)
            if request.method == "PUT":
                platform.queued["grant"].extend(failures)
            return answer

        mocker.patch.object(platform, "handle", side_effect=_handle)

    @pytest.mark.asyncio
    async def test_an_upload_named_afresh_is_waited_for_and_never_granted_twice(
        self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider
    ) -> None:
        """A key that may only run methods gets a new address at each grant, so asking again would make another file."""
        platform.names_uploads_afresh = True
        platform.settles_after_links = 3

        uri = await provider.store(data=DATA, key=KEY)

        assert platform.count(kind="grant") == 1
        assert await provider.load(uri) == DATA

    @pytest.mark.asyncio
    async def test_a_file_the_platform_never_serves_fails_rather_than_answering_its_address(
        self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider
    ) -> None:
        platform.names_uploads_afresh = True
        with pytest.raises(StoragePipelexApiError, match="did not serve it in time") as exc_info:
            await provider.store(data=DATA, key=KEY)
        assert exc_info.value.resolve_error_code() == PipelexErrorCode.STORAGE_UNAVAILABLE

    @pytest.mark.parametrize(
        ("kind", "answer"),
        [
            pytest.param("grant", problem_answer(status=503, code="runtime.unavailable", retry="yes"), id="api-unavailable"),
            pytest.param("grant", problem_answer(status=429, code="request.rate_limited", retry="yes", retry_after=0.01), id="rate-limited"),
            pytest.param("grant", httpx.ConnectError("refused"), id="api-unreachable"),
            pytest.param("put", httpx.Response(503), id="store-unavailable"),
            pytest.param("put", httpx.ReadError("reset"), id="store-unreachable"),
            pytest.param(
                "put",
                httpx.Response(403, content=b"<Error><Code>AccessDenied</Code><Message>Request has expired</Message></Error>"),
                id="grant-expired",
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_a_failure_that_may_pass_is_tried_again(
        self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider, kind: str, answer: httpx.Response | Exception
    ) -> None:
        platform.queued[kind].append(answer)
        uri = await provider.store(data=DATA, key=KEY)
        assert await provider.load(uri) == DATA

    @pytest.mark.parametrize("nb_failures", [1, 3])
    @pytest.mark.asyncio
    async def test_an_upload_named_afresh_is_not_sent_again_when_its_link_fails(
        self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider, nb_failures: int
    ) -> None:
        platform.names_uploads_afresh = True
        platform.settles_after_links = 1
        platform.queued["links"] = [problem_answer(status=503, code="runtime.unavailable", retry="yes") for _ in range(nb_failures)]

        uri = await provider.store(data=DATA, key=KEY)

        assert (platform.count(kind="grant"), platform.count(kind="put")) == (1, 1)
        assert [f"pipelex-storage://{key}" for key in platform.objects] == [uri]

    @pytest.mark.asyncio
    async def test_a_lasting_links_failure_is_raised_without_storing_again(
        self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider
    ) -> None:
        platform.names_uploads_afresh = True
        platform.queued["links"] = [problem_answer(status=503, code="runtime.unavailable", retry="yes") for _ in range(20)]
        with pytest.raises(StoragePipelexApiError):
            await provider.store(data=DATA, key=KEY)
        assert len(platform.objects) == 1

    @pytest.mark.asyncio
    async def test_an_upload_named_afresh_whose_answer_was_lost_is_settled_with_its_own_grant(
        self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider
    ) -> None:
        """The store took the bytes and its answer never came: the grant sent again is refused as used, so the file is there."""
        platform.names_uploads_afresh = True
        platform.settles_after_links = 1
        platform.nb_lost_put_answers = 1

        uri = await provider.store(data=DATA, key=KEY)

        assert (platform.count(kind="grant"), platform.count(kind="put")) == (1, 2)
        assert [f"pipelex-storage://{key}" for key in platform.objects] == [uri]

    @pytest.mark.asyncio
    async def test_a_grant_expired_again_and_again_fails(self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider) -> None:
        expired = b"<Error><Code>AccessDenied</Code><Message>Request has expired</Message></Error>"
        platform.queued["put"] = [httpx.Response(403, content=expired) for _ in range(5)]
        with pytest.raises(StoragePipelexApiError, match="expired"):
            await provider.store(data=DATA, key=KEY)
        assert platform.count(kind="grant") == 2

    @pytest.mark.asyncio
    async def test_an_object_that_exists_already_is_the_file(self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider) -> None:
        """A `412` says another writer put the same bytes there first, under a name made of their hash."""
        platform.loses_race_with = DATA

        assert await provider.store(data=DATA, key=KEY) == GRANTED_URI

    @pytest.mark.asyncio
    async def test_retries_are_bounded(self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider) -> None:
        platform.queued["grant"] = [problem_answer(status=503, code="runtime.unavailable", retry="yes") for _ in range(10)]
        with pytest.raises(StoragePipelexApiError):
            await provider.store(data=DATA, key=KEY)
        assert platform.count(kind="grant") == 3

    @pytest.mark.asyncio
    async def test_a_long_wait_the_platform_asks_for_is_left_to_the_caller(
        self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider
    ) -> None:
        platform.queued["grant"].append(problem_answer(status=429, code="request.rate_limited", retry="yes", retry_after=3600))
        with pytest.raises(StoragePipelexApiError) as exc_info:
            await provider.store(data=DATA, key=KEY)
        assert platform.count(kind="grant") == 1
        serialized = exc_info.value.to_problem(view=ProblemView.CALLER).to_wire()
        assert (serialized["code"], serialized["retry_after"]) == (PipelexErrorCode.STORAGE_UNAVAILABLE, 3600)

    @pytest.mark.parametrize(
        ("status", "code", "params", "expected_code", "expected_text"),
        [
            pytest.param(401, "auth.invalid", None, PipelexErrorCode.CONFIG_CREDENTIAL_REFUSED, "PIPELEX_API_KEY", id="key-refused"),
            pytest.param(403, "auth.forbidden", None, PipelexErrorCode.CONFIG_CREDENTIAL_REFUSED, "PIPELEX_API_KEY", id="key-may-not"),
            pytest.param(404, "request.not_found", None, PipelexErrorCode.CONFIG_INVALID, "PIPELEX_BASE_URL", id="no-such-route"),
            pytest.param(
                413, "request.too_large", {"limit": 1000, "size": 2000}, PipelexErrorCode.STORAGE_UPLOAD_REFUSED, "1000 bytes", id="past-the-plan"
            ),
            pytest.param(422, "request.invalid", None, CoreCode.RUNTIME_UNEXPECTED, "request.invalid", id="request-called-wrong"),
        ],
    )
    @pytest.mark.asyncio
    async def test_a_refusal_says_what_to_change_and_is_not_tried_again(
        self,
        platform: FakePipelexPlatform,
        provider: PipelexApiStorageProvider,
        status: int,
        code: str,
        params: dict[str, Any] | None,
        expected_code: str,
        expected_text: str,
    ) -> None:
        platform.queued["grant"].append(problem_answer(status=status, code=code, params=params))
        with pytest.raises(StoragePipelexApiError, match=expected_text) as exc_info:
            await provider.store(data=DATA, key=KEY)
        assert exc_info.value.resolve_error_code() == expected_code
        assert platform.count(kind="grant") == 1
        _assert_holds_no_secret(exc=exc_info.value)

    @pytest.mark.asyncio
    async def test_a_workspace_the_key_is_not_in_names_the_setting(self, platform: FakePipelexPlatform) -> None:
        provider = PipelexApiStorageProvider(make_api_client=make_api_client, workspace_id="ws_other")
        platform.queued["grant"].append(problem_answer(status=404, code="pipelex.org.not_found"))
        with pytest.raises(StoragePipelexApiError, match="workspace_id") as exc_info:
            await provider.store(data=DATA, key=KEY)
        assert exc_info.value.resolve_error_code() == PipelexErrorCode.CONFIG_INVALID

    @pytest.mark.asyncio
    async def test_a_file_the_store_refuses_is_not_tried_again(self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider) -> None:
        platform.queued["put"].append(httpx.Response(400, content=b"<Error><Code>BadDigest</Code></Error>"))
        with pytest.raises(StoragePipelexApiError) as exc_info:
            await provider.store(data=DATA, key=KEY)
        assert exc_info.value.resolve_error_code() == PipelexErrorCode.STORAGE_UPLOAD_REFUSED
        assert platform.count(kind="put") == 1
        _assert_holds_no_secret(exc=exc_info.value)

    @pytest.mark.asyncio
    async def test_nothing_is_created_at_a_key(self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider) -> None:
        with pytest.raises(StorageKeyedWriteUnsupportedError):
            await provider.store_if_absent(data=DATA, key=KEY)
        assert platform.requests == []

    @pytest.mark.parametrize(
        ("key", "content_type", "expected_name"),
        [
            pytest.param("a/b/report.pdf", "application/pdf", "report.pdf", id="extension-known"),
            pytest.param("a/b/report", "application/pdf", "report.pdf", id="no-extension"),
            pytest.param("a/b/note", "text/plain; charset=utf-8", "note.txt", id="type-with-parameters"),
            pytest.param("a/b/scan.v2", "image/png", "scan.v2.png", id="extension-of-no-type"),
            pytest.param("a/b/blob", None, "blob", id="nothing-known"),
            pytest.param("a/b/blob", "application/octet-stream", "blob", id="type-saying-nothing"),
            pytest.param("a/b/" + "x" * 600 + ".pdf", None, "x" * 200 + ".pdf", id="long-name"),
        ],
    )
    def test_a_file_name_says_the_type_its_writer_declared(self, key: str, content_type: str | None, expected_name: str) -> None:
        assert file_name_of_key(key=key, content_type=content_type) == expected_name


class TestPipelexApiStorageReads:
    @pytest.mark.asyncio
    async def test_a_head_and_a_size_ask_for_a_range(self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider) -> None:
        uri = platform.hold(name="a.txt", data=DATA)

        head = await provider.load_head_with_metadata(uri, nb_bytes=4)
        assert (head.data, head.mime_type) == (DATA[:4], "text/plain")
        assert await provider.load_head(uri, nb_bytes=100) == DATA
        assert await provider.load_size(uri) == len(DATA)
        asked_ranges = [request.headers["Range"] for request in platform.requests if request.method == "GET"]
        assert asked_ranges == ["bytes=0-3", "bytes=0-99", "bytes=0-0"]

    @pytest.mark.asyncio
    async def test_an_empty_file_reads_as_empty(self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider) -> None:
        uri = platform.hold(name="a.txt", data=b"")
        assert await provider.load(uri) == b""
        assert await provider.load_head(uri, nb_bytes=4) == b""
        assert await provider.load_size(uri) == 0

    @pytest.mark.asyncio
    async def test_a_head_is_cut_when_the_store_answers_the_whole_file(
        self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider
    ) -> None:
        uri = platform.hold(name="a.txt", data=DATA)
        platform.on_get = lambda _request: httpx.Response(200, content=DATA)
        assert await provider.load_head(uri, nb_bytes=4) == DATA[:4]
        assert await provider.load_size(uri) == len(DATA)

    @pytest.mark.asyncio
    async def test_a_capped_read_takes_one_request(self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider) -> None:
        uri = platform.hold(name="a.txt", data=DATA)

        within = await provider.load_with_metadata_capped(uri, max_bytes=len(DATA))
        past = await provider.load_with_metadata_capped(uri, max_bytes=len(DATA) - 1)

        assert within.stored is not None
        assert within.stored.data == DATA
        assert (past.stored, past.size, past.is_size_exact) == (None, len(DATA), True)
        assert platform.count(kind="get") == 2

    @pytest.mark.asyncio
    async def test_a_capped_read_of_an_undeclared_length_stops_at_the_limit(
        self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider
    ) -> None:
        async def _chunks():
            for chunk in (DATA, DATA):
                await asyncio.sleep(0)
                yield chunk

        uri = platform.hold(name="a.txt", data=DATA)
        platform.on_get = lambda _request: httpx.Response(200, content=_chunks())
        capped = await provider.load_with_metadata_capped(uri, max_bytes=4)
        assert (capped.stored, capped.size, capped.is_size_exact) == (None, 5, False)

    @pytest.mark.asyncio
    async def test_an_unknown_file_is_not_found(self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider) -> None:
        platform.hold(name="another.txt", data=DATA)
        with pytest.raises(StorageFileNotFoundError):
            await provider.load(f"pipelex-storage://{ORG_SCOPE}/assets/missing.txt")
        with pytest.raises(StorageFileNotFoundError):
            await provider.load_size(f"pipelex-storage://{ORG_SCOPE}/assets/missing.txt")

    @pytest.mark.asyncio
    async def test_a_file_whose_upload_has_not_settled_is_not_found(self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider) -> None:
        uri = platform.hold(name="a.txt", data=DATA)
        platform.settled.clear()
        with pytest.raises(StorageFileNotFoundError):
            await provider.load(uri)
        assert platform.count(kind="get") == 0

    @pytest.mark.asyncio
    async def test_an_object_gone_from_the_store_is_not_found(self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider) -> None:
        uri = platform.hold(name="a.txt", data=DATA)
        platform.objects.clear()
        with pytest.raises(StorageFileNotFoundError):
            await provider.load(uri)

    @pytest.mark.asyncio
    async def test_another_organizations_or_a_malformed_address_is_an_invalid_uri(
        self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider
    ) -> None:
        with pytest.raises(StorageInvalidUriError, match="another organization"):
            await provider.load("pipelex-storage://org_b/ws/assets/a.txt")
        uri = f"pipelex-storage://{ORG_SCOPE}/no good"
        platform.queued["links"].append(platform.refused_link(uri=uri, code="pipelex.storage.uri_invalid"))
        with pytest.raises(StorageInvalidUriError):
            await provider.load(uri)
        nb_requests = len(platform.requests)
        with pytest.raises(StorageInvalidUriError):
            await provider.load("pipelex-storage://" + "a" * 600)
        assert len(platform.requests) == nb_requests

    @pytest.mark.parametrize(
        "answer",
        [
            pytest.param(httpx.Response(403), id="link-expired"),
            pytest.param(httpx.Response(503), id="store-unavailable"),
            pytest.param(httpx.ReadTimeout("slow"), id="store-timed-out"),
        ],
    )
    @pytest.mark.asyncio
    async def test_a_read_that_may_pass_is_tried_again_with_a_new_link(
        self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider, answer: httpx.Response | Exception
    ) -> None:
        uri = platform.hold(name="a.txt", data=DATA)
        platform.queued["get"].append(answer)
        assert await provider.load(uri) == DATA
        assert platform.count(kind="links") == 2

    @pytest.mark.asyncio
    async def test_a_failed_read_names_no_link(self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider) -> None:
        uri = platform.hold(name="a.txt", data=DATA)
        platform.queued["get"] = [httpx.ConnectError(f"cannot reach ?X-Amz-Signature={SIGNATURE}") for _ in range(3)]
        with pytest.raises(StoragePipelexApiError) as exc_info:
            await provider.load(uri)
        assert exc_info.value.__cause__ is None
        _assert_holds_no_secret(exc=exc_info.value)

    @pytest.mark.asyncio
    async def test_no_public_link_is_given(self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider) -> None:
        assert await provider.public_url(platform.hold(name="a.txt", data=DATA)) is None

    @pytest.mark.asyncio
    async def test_httpx_logs_no_signature(
        self, platform: FakePipelexPlatform, provider: PipelexApiStorageProvider, caplog: pytest.LogCaptureFixture, mocker: MockerFixture
    ) -> None:
        mocker.patch.object(logging.getLogger("httpx"), "propagate", True)
        with caplog.at_level(logging.INFO, logger="httpx"):
            uri = await provider.store(data=DATA, key=KEY)
            await provider.load(uri)
        assert platform.count(kind="get") == 1
        assert "store.pipelex.test" in caplog.text
        assert SIGNATURE not in caplog.text
        assert API_KEY not in caplog.text


class TestPipelexApiStorageClients:
    def test_each_loop_opens_its_own_clients_and_closes_them(self, platform: FakePipelexPlatform, mocker: MockerFixture) -> None:
        made_clients: list[PipelexAPIClient] = []
        loop_problems: list[dict[str, Any]] = []

        def _make_client() -> PipelexAPIClient:
            made_clients.append(make_api_client())
            return made_clients[-1]

        closed_transports: list[httpx.AsyncHTTPTransport] = []

        async def _close_slowly(transport: httpx.AsyncHTTPTransport, *_exc_info: object) -> None:
            # A real connection takes its time to close, during which the loop goes on closing everything else.
            await asyncio.sleep(0.01)
            closed_transports.append(transport)

        mocker.patch.object(httpx.AsyncHTTPTransport, "aclose", autospec=True, side_effect=_close_slowly)
        mocker.patch.object(httpx.AsyncHTTPTransport, "__aexit__", autospec=True, side_effect=_close_slowly)
        make_client = mocker.Mock(side_effect=_make_client)
        provider = PipelexApiStorageProvider(make_api_client=make_client, workspace_id=None)
        uri = platform.hold(name="a.txt", data=DATA)

        async def _read_twice() -> None:
            # A loop reports here a generator it could not close as it shuts down.
            asyncio.get_running_loop().set_exception_handler(lambda _loop, context: loop_problems.append(context))
            assert await asyncio.gather(provider.load(uri), provider.load(uri)) == [DATA, DATA]

        asyncio.run(_read_twice())
        asyncio.run(_read_twice())

        assert make_client.call_count == 2
        assert loop_problems == []
        # The API's client and the links' own, for each loop.
        assert len(closed_transports) == 4
        assert [client.client for client in made_clients] == [None, None]

    @pytest.mark.asyncio
    async def test_a_provider_works_again_after_its_teardown(self, platform: FakePipelexPlatform, mocker: MockerFixture) -> None:
        make_client = mocker.Mock(side_effect=make_api_client)
        provider = PipelexApiStorageProvider(make_api_client=make_client, workspace_id=None)
        uri = platform.hold(name="a.txt", data=DATA)
        await provider.load(uri)
        provider.teardown()
        await asyncio.sleep(0.01)
        assert await provider.load(uri) == DATA
        assert make_client.call_count == 2

    def test_its_repr_holds_no_key(self, provider: PipelexApiStorageProvider) -> None:
        assert API_KEY not in repr(provider)
        assert API_KEY not in repr(vars(provider))
