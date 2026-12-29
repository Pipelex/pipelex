"""The Pipelex platform's storage, reached through its API with an ordinary Pipelex API key.

A runtime running outside the hosted plane keeps its files in the key's organization this way. Each write asks the
platform for an upload grant and sends the bytes straight to the platform's store; each read asks it for a link and
reads the bytes from it. The API key, the grants and the links are secrets: no message, log line or repr of this module
holds one.
"""

import asyncio
import hashlib
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from types import TracebackType
from typing import ClassVar, NamedTuple, TypeVar

import httpx
from mthds.protocol.problem.registry import CoreCode
from pipelex_sdk.client import PipelexAPIClient
from pipelex_sdk.errors import (
    ApiResponseError,
    ApiUnreachableError,
    InputPreparationError,
    RejectedAssetError,
    RejectedAssetReason,
    UploadTransportError,
    UploadTransportReason,
)
from pipelex_sdk.product_models import FileLinked, FileLinkRefused, FileLinkTarget, UploadGrant, UploadGrantInput
from pipelex_sdk.upload_grant import upload_with_grant
from typing_extensions import override

from pipelex import log
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.tools.log.signed_url_log_filter import hide_signed_urls_in_httpx_logs
from pipelex.tools.misc.filetype_utils import (
    UNKNOWN_FILE_TYPE,
    base_mime_type,
    is_unknown_media_type,
    mime_type_of_file_name,
    mime_type_to_extension,
)
from pipelex.tools.storage.exceptions import (
    StorageFileNotFoundError,
    StorageInvalidUriError,
    StorageKeyedWriteUnsupportedError,
    StoragePipelexApiError,
)
from pipelex.tools.storage.loop_clients import LoopClients
from pipelex.tools.storage.storage_provider_abstract import CappedStoredData, StorageKind, StorageProviderAbstract, StoredData

_OutcomeT = TypeVar("_OutcomeT")

# The pauses before each new attempt of an operation that failed in a way that may pass.
RETRY_DELAYS_SECONDS: tuple[float, ...] = (0.5, 2.0)
# The longest pause taken because the platform asked for it; past it, the operation fails and its caller may retry.
MAX_RETRY_AFTER_SECONDS = 30.0
# The pauses between the looks at a file just sent, until the platform has recorded its bytes and links it.
SETTLE_DELAYS_SECONDS: tuple[float, ...] = (0.25, 0.5, 1.0, 2.0, 4.0, 8.0, 8.0)
# A grant lives minutes, so one that expired before the bytes arrived is replaced once.
MAX_GRANTS_PER_UPLOAD = 2
# The longest address the platform's links route takes.
MAX_URI_CHARS = 512
# How long a link's exchange may stall, connecting or between two pieces of the body.
_LINK_TIMEOUT_SECONDS = 60.0
# The platform takes a name of 512 characters; a key's last segment is cut well below.
_MAX_FILE_NAME_STEM_CHARS = 200


class _Clients(NamedTuple):
    """What one event loop talks through: the API client, which sends the key, and the links' own, which never does."""

    api: PipelexAPIClient
    links: httpx.AsyncClient


class _OpenedClients(AbstractAsyncContextManager[_Clients]):
    """Opens the clients of an event loop and closes them.

    A class rather than an `asynccontextmanager`, which is an asynchronous generator: a loop shutting down closes every
    such generator at once, so it would be closed while `LoopClient`'s closer is closing it, and the closing would fail.
    """

    def __init__(self, *, make_api_client: Callable[[], PipelexAPIClient]) -> None:
        self._make_api_client = make_api_client
        self._opened = AsyncExitStack()

    @override
    async def __aenter__(self) -> _Clients:
        api_client = await self._opened.enter_async_context(self._make_api_client())
        # A link is signed for its own host, so a redirect is never followed.
        link_client = await self._opened.enter_async_context(httpx.AsyncClient(timeout=_LINK_TIMEOUT_SECONDS, follow_redirects=False))
        return _Clients(api=api_client, links=link_client)

    @override
    async def __aexit__(self, exc_type: type[BaseException] | None, exc_value: BaseException | None, traceback: TracebackType | None) -> None:
        await self._opened.aclose()


class _LinkedRead(NamedTuple):
    """What a read through a link found: the bytes read, whether they were cut at the reader's limit, and the size of the whole file."""

    data: bytes
    is_cut: bool
    # None when the store did not say it.
    size: int | None
    media_type: str


class PipelexApiStorageProvider(StorageProviderAbstract):
    """Storage provider keeping files in a Pipelex organization, through the platform's API.

    The platform chooses each file's address, by its bytes, so `chooses_addresses` is set: `store` returns that address,
    the key it is handed gives only the file's name, and nothing is created or found at a key. It also types a file by
    its name's extension and keeps none of the metadata handed with it.

    An API key acts in one workspace of its organization, so the files go in that one and only its files are read.
    """

    storage_kind: ClassVar[StorageKind] = "pipelex_api"
    chooses_addresses: ClassVar[bool] = True

    def __init__(self, *, make_api_client: Callable[[], PipelexAPIClient]) -> None:
        """Initialize the provider; nothing is sent before its first operation.

        Args:
            make_api_client: Makes an API client, not yet started, holding the API key and the base URL.
        """
        self._make_api_client = make_api_client
        self._loop_clients: LoopClients[_Clients] = LoopClients(open_client=self._open_clients)
        hide_signed_urls_in_httpx_logs()

    def _open_clients(self) -> AbstractAsyncContextManager[_Clients]:
        """The context that opens an event loop's clients on entry and closes them on exit."""
        return _OpenedClients(make_api_client=self._make_api_client)

    @override
    def teardown(self) -> None:
        """Close the clients of every loop still running, or still open, on that loop. Any later operation opens new ones."""
        self._loop_clients.close_soon()

    # ---- Writes ----

    @override
    async def _store(self, data: bytes, *, key: str, content_type: str | None, checksum_sha256_hex: str | None) -> None:
        # `store` goes through `_store_returning_uri`: a write whose address nobody learns would lose the file.
        msg = f"Nothing can be stored at the key '{key}': the Pipelex platform chooses the address of each file it stores."
        raise StorageKeyedWriteUnsupportedError(msg)

    @override
    async def _store_returning_uri(
        self,
        *,
        data: bytes,
        key: str,
        content_type: str | None,
        checksum_sha256_hex: str | None,
        metadata: Mapping[str, str] | None,
    ) -> str:
        """Upload the bytes under the name the key ends in, and answer the address the platform gave them.

        The address is answered once the platform serves the file at it, so any process may read it at once. The platform
        normally names a file by its bytes, and storing them again finds the file already held. For a key whose owner may
        only run methods, it names each upload afresh instead, so storing again makes another file: that is why, once
        the bytes are sent, every new attempt here is of the wait alone. A call that fails after sending them leaves a
        file whose address nobody has, and calling again for such a key stores a second one.

        Raises:
            StoragePipelexApiError: The platform or its store refused the file, or could not be reached.
        """
        sha256_hex = checksum_sha256_hex or await asyncio.to_thread(lambda: hashlib.sha256(data).hexdigest())
        grant_input = UploadGrantInput(
            filename=file_name_of_key(key=key, content_type=content_type),
            size=len(data),
            sha256=sha256_hex,
            content_type=base_mime_type(mime_type=content_type) if content_type else None,
        )
        grant = await self._upload(data=data, grant_input=grant_input)
        if not grant.stored:
            await self._wait_until_served(uri=grant.uri, grant_input=grant_input)
        return grant.uri

    async def _upload(self, *, data: bytes, grant_input: UploadGrantInput) -> UploadGrant:
        """Have the platform's store hold the bytes, and answer the grant naming their address.

        A grant the store no longer takes, expired before the bytes arrived, is replaced once.
        """
        for _ in range(MAX_GRANTS_PER_UPLOAD):
            grant = await self._with_retries(operation=lambda: self._request_grant(grant_input=grant_input))
            if grant.stored or await self._send(grant=grant, data=data, label=grant_input.filename):
                return grant
        msg = "The Pipelex platform's store took none of the upload grants of a file, each expired or used before the file was stored."
        raise StoragePipelexApiError(msg)

    async def _send(self, *, grant: UploadGrant, data: bytes, label: str) -> bool:
        """Send the bytes with a grant, again with the same one when a sending failed in a way that may pass.

        A sending that got no answer may have stored the file all the same. The grant only creates, so sending again
        with it settles the question: the store refuses it as used when the file is there, and since nobody else holds
        the grant, that file is this one. A new grant would instead store a second file for a key whose uploads are
        named afresh, which can still happen when the grant expires between the two sendings.

        Returns:
            Whether the store holds the bytes at the grant's address; False when it no longer takes the grant.
        """
        is_earlier_outcome_unknown = False
        for delay in (*RETRY_DELAYS_SECONDS, None):
            try:
                await upload_with_grant(grant, data, label=label)
            except InputPreparationError as exc:
                if isinstance(exc, RejectedAssetError):
                    if exc.reason == RejectedAssetReason.GRANT_USED:
                        return is_earlier_outcome_unknown
                    if exc.reason == RejectedAssetReason.GRANT_EXPIRED:
                        return False
                failure = _error_of_upload(exc=exc)
                if delay is None or not failure.is_transient:
                    raise failure from exc
                is_earlier_outcome_unknown = True
                await asyncio.sleep(delay)
            else:
                return True
        return False

    async def _request_grant(self, *, grant_input: UploadGrantInput) -> UploadGrant:
        clients = await self._loop_clients.client()
        try:
            return await clients.api.request_upload_grant(grant_input)
        except ApiResponseError as exc:
            raise self._error_of_answer(exc=exc, action=f"store a file of {grant_input.size} bytes") from exc
        except ApiUnreachableError as exc:
            raise _error_of_unreachable_api(exc=exc) from exc

    async def _wait_until_served(self, *, uri: str, grant_input: UploadGrantInput) -> None:
        """Wait until the platform links a file just sent, which it does once it has recorded the bytes.

        Asking for a grant of the same bytes again has it look for them at once, but only when it named the file by
        them: for a key whose uploads are named afresh, a new grant would be another file's. That request only hastens
        the look, so one that fails in a way that may pass leaves the file to be waited for as it would be without it.

        Raises:
            StoragePipelexApiError: The platform refused to answer, or did not serve the file in time.
        """
        if grant_input.sha256 is not None and grant_input.sha256 in uri:
            try:
                settled_grant = await self._with_retries(operation=lambda: self._request_grant(grant_input=grant_input))
            except StoragePipelexApiError as exc:
                if not exc.is_transient:
                    raise
            else:
                if settled_grant.stored:
                    return
        last_failure: StoragePipelexApiError | None = None
        for delay in (*SETTLE_DELAYS_SECONDS, None):
            pause = delay
            try:
                await self._link(uri=uri)
            except StorageFileNotFoundError:
                last_failure = None
            except StoragePipelexApiError as exc:
                # The file is stored, so an outage of the links route is waited out as the file's own delay is.
                if not exc.is_transient or (exc.retry_after or 0.0) > MAX_RETRY_AFTER_SECONDS:
                    raise
                last_failure = exc
                pause = max(delay, exc.retry_after or 0.0) if delay is not None else None
            else:
                return
            if pause is not None:
                await asyncio.sleep(pause)
        msg = f"The Pipelex platform took a file and did not serve it in time at '{uri}'."
        raise StoragePipelexApiError(msg) from last_failure

    # ---- Reads ----

    @override
    async def _load_with_metadata(self, key: str) -> StoredData:
        """Load a file whole, with the media type the platform records for it.

        Raises:
            StorageFileNotFoundError: No file the key's owner may read is stored at the address.
            StorageInvalidUriError: The address is malformed, or another organization's.
            StoragePipelexApiError: The platform or its store refused the read, or could not be reached.
        """
        read = await self._read(key=key)
        return StoredData(data=read.data, mime_type=read.media_type)

    @override
    async def _load_head(self, key: str, *, nb_bytes: int) -> bytes:
        stored_head = await self._load_head_with_metadata(key, nb_bytes=nb_bytes)
        return stored_head.data

    @override
    async def _load_head_with_metadata(self, key: str, *, nb_bytes: int) -> StoredData:
        """Load the first bytes of a file with a ranged request, instead of the whole file, with its media type."""
        read = await self._read(key=key, range_end=max(nb_bytes, 1) - 1, max_bytes=nb_bytes)
        return StoredData(data=read.data, mime_type=None if is_unknown_media_type(media_type=read.media_type) else read.media_type)

    @override
    async def _load_size(self, key: str) -> int:
        """The size of a file, read off the answer to a request for its first byte: a link signs a `GET` and no `HEAD`."""
        read = await self._read(key=key, range_end=0, max_bytes=1)
        if read.size is None:
            msg = f"The Pipelex platform's store did not say the size of the file at '{key}'."
            raise StoragePipelexApiError(msg)
        return read.size

    @override
    async def load_with_metadata_capped(self, uri: str, *, max_bytes: int) -> CappedStoredData:
        """Load a file unless it is past ``max_bytes``, with one link and one request: a larger one is refused by its size, unread."""
        read = await self._read(key=self._key_to_read(uri=uri), max_bytes=max_bytes)
        if read.is_cut:
            is_size_exact = read.size is not None
            return CappedStoredData(stored=None, size=max_bytes + 1 if read.size is None else read.size, is_size_exact=is_size_exact)
        return CappedStoredData(stored=StoredData(data=read.data, mime_type=read.media_type), size=len(read.data))

    @override
    async def public_url(self, uri: str) -> str | None:
        """None: the platform's links expire within minutes and let whoever holds one read the file, so none is put in a run's values."""
        return None

    async def _read(self, *, key: str, range_end: int | None = None, max_bytes: int | None = None) -> _LinkedRead:
        """Read a file through a fresh link, each attempt with its own, since a link expires.

        Args:
            key: The file's address, without the scheme.
            range_end: The offset of the last byte to ask the store for, or None to ask for the whole file.
            max_bytes: The most bytes to keep, or None for no limit. A whole file declared larger is not read at all.
        """
        uri = self._add_scheme(key)
        return await self._with_retries(operation=lambda: self._read_once(uri=uri, range_end=range_end, max_bytes=max_bytes))

    async def _read_once(self, *, uri: str, range_end: int | None, max_bytes: int | None) -> _LinkedRead:
        linked = await self._link(uri=uri)
        clients = await self._loop_clients.client()
        # Nothing is compressed on the way, so the length the store declares is the file's.
        headers = {"Accept-Encoding": "identity"}
        if range_end is not None:
            headers["Range"] = f"bytes=0-{range_end}"
        try:
            async with clients.links.stream("GET", linked.url, headers=headers) as response:
                match response.status_code:
                    case 200 | 206:
                        return await _read_body(response=response, media_type=linked.media_type, is_ranged=range_end is not None, max_bytes=max_bytes)
                    case 416 if range_end is not None:
                        # No range lies within an empty file.
                        return _LinkedRead(data=b"", is_cut=False, size=0, media_type=linked.media_type)
                    case 404:
                        raise self._not_found(uri=uri)
                    case _ as status:
                        # A 403 is a link that expired before it was used; the next attempt gets a new one.
                        is_transient = status in {403, 408, 429} or (status >= 500 and status != 501)
                        msg = f"The Pipelex platform's store answered {status} to the read of '{uri}'."
                        raise StoragePipelexApiError(msg, is_transient=is_transient)
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            failure_name = type(exc).__name__
        # Raised outside the handler, so the error holds nothing of httpx's own, whose request carries the link.
        msg = f"The Pipelex platform's store could not be read for '{uri}' ({failure_name})."
        raise StoragePipelexApiError(msg, is_transient=True)

    async def _link(self, *, uri: str) -> FileLinked:
        """A fresh link to the file at an address, the refusal of one read as the storage error it is.

        The route answers a refused file as an item of a success, so the item's code is what is read.
        """
        if len(uri) > MAX_URI_CHARS or not uri.isprintable():
            msg = f"The storage address '{uri[:MAX_URI_CHARS]!r}' is not one the Pipelex platform gives."
            raise StorageInvalidUriError(msg)
        clients = await self._loop_clients.client()
        try:
            links = await clients.api.link_files([FileLinkTarget(uri=uri)])
        except ApiResponseError as exc:
            if exc.status == 422:
                msg = f"The Pipelex platform does not read '{uri}' as a storage address."
                raise StorageInvalidUriError(msg) from exc
            raise self._error_of_answer(exc=exc, action="read a file") from exc
        except ApiUnreachableError as exc:
            raise _error_of_unreachable_api(exc=exc) from exc
        match links.items[0]:
            case FileLinked() as linked:
                return linked
            case FileLinkRefused() as refused:
                match refused.error.code:
                    case CoreCode.REQUEST_INVALID:
                        raise self._not_found(uri=uri)
                    case PipelexErrorCode.STORAGE_URI_INVALID:
                        msg = f"The Pipelex platform does not read '{uri}' as a storage address."
                        raise StorageInvalidUriError(msg)
                    case PipelexErrorCode.ORG_MISMATCH:
                        msg = f"The file at '{uri}' belongs to another organization than the Pipelex API key's."
                        raise StorageInvalidUriError(msg)
                    case _ as code:
                        msg = f"The Pipelex platform refused to link the file at '{uri}' ({code})."
                        raise StoragePipelexApiError(msg).with_error_code(CoreCode.RUNTIME_UNEXPECTED)

    def _not_found(self, *, uri: str) -> StorageFileNotFoundError:
        msg = f"The Pipelex platform holds no file the API key may read at '{uri}'."
        return StorageFileNotFoundError(msg).with_params(scheme=self.storage_kind)

    # ---- Failures ----

    async def _with_retries(self, *, operation: Callable[[], Awaitable[_OutcomeT]]) -> _OutcomeT:
        """Run an operation, again after a pause when it failed in a way that may pass, a bounded number of times."""
        for delay in RETRY_DELAYS_SECONDS:
            try:
                return await operation()
            except StoragePipelexApiError as exc:
                pause = max(delay, exc.retry_after or 0.0)
                if not exc.is_transient or pause > MAX_RETRY_AFTER_SECONDS:
                    raise
                log.debug("An exchange with the Pipelex platform's storage failed and is tried again", fields={"delay_seconds": pause})
            await asyncio.sleep(pause)
        return await operation()

    def _error_of_answer(self, *, exc: ApiResponseError, action: str) -> StoragePipelexApiError:
        """The storage error of an answer by which the API refused a request, or failed it, naming its code and its request id."""
        problem = exc.problem
        described = f"The Pipelex API answered {exc.status} ({problem.code}) to a request to {action}"
        if exc.request_id:
            described = f"{described}, request {exc.request_id}"
        match exc.status:
            case 401 | 403:
                msg = f"{described}. Check that PIPELEX_API_KEY holds a valid key whose owner may do this."
                return StoragePipelexApiError(msg).with_error_code(PipelexErrorCode.CONFIG_CREDENTIAL_REFUSED)
            case 404 if problem.code == PipelexErrorCode.ORG_NOT_FOUND:
                # No request names a workspace, so the one not found is the key's own: leaving a workspace revokes no key.
                msg = (
                    f"{described}. The workspace the key in PIPELEX_API_KEY acts in is gone, or the key's owner is no longer in it. "
                    "Use a key of a workspace its owner is in."
                )
                return StoragePipelexApiError(msg).with_error_code(PipelexErrorCode.CONFIG_CREDENTIAL_REFUSED)
            case 404:
                msg = f"{described}. Check that PIPELEX_BASE_URL is the origin of the hosted Pipelex API."
                return StoragePipelexApiError(msg).with_error_code(PipelexErrorCode.CONFIG_INVALID)
            case 413:
                limit = problem.params.as_wire().get("limit") if problem.params is not None else None
                plan_limit = f", which is {limit} bytes" if isinstance(limit, int) else ""
                msg = f"{described}. The file is past the size the organization's plan allows{plan_limit}."
                return StoragePipelexApiError(msg).with_error_code(PipelexErrorCode.STORAGE_UPLOAD_REFUSED).with_params(status=exc.status)
            case _:
                failure = StoragePipelexApiError(f"{described}.", is_transient=problem.is_retryable, retry_after=problem.retry_after)
                if 400 <= exc.status < 500 and not problem.is_retryable:
                    return failure.with_error_code(CoreCode.RUNTIME_UNEXPECTED)
                return failure


def file_name_of_key(*, key: str, content_type: str | None) -> str:
    """The name a file is listed under on the platform: the key's last segment, given an extension when it says no type.

    The platform types a file by its name's extension, and reads the declared type only for a name with none. A name
    whose extension the runtime's table does not know, such as `scan.v2`, would lose the declared type, so that type's
    own extension is added to it.
    """
    name = key.rpartition("/")[2] or "file"
    stem, dot, extension = name.rpartition(".")
    if not dot:
        stem, extension = name, ""
    if mime_type_of_file_name(file_name=name) is None and content_type is not None and not is_unknown_media_type(media_type=content_type):
        declared_extension = mime_type_to_extension(content_type)
        if declared_extension != UNKNOWN_FILE_TYPE:
            stem, dot, extension = name, ".", declared_extension
    return f"{stem[:_MAX_FILE_NAME_STEM_CHARS]}{dot}{extension}"


async def _read_body(*, response: httpx.Response, media_type: str, is_ranged: bool, max_bytes: int | None) -> _LinkedRead:
    """Read a link's answer up to `max_bytes`, not at all when it answers a whole file declared larger."""
    size = _declared_size(response=response)
    if not is_ranged and max_bytes is not None and size is not None and size > max_bytes:
        return _LinkedRead(data=b"", is_cut=True, size=size, media_type=media_type)
    received = bytearray()
    async for chunk in response.aiter_bytes():
        received += chunk
        if max_bytes is not None and len(received) > max_bytes:
            return _LinkedRead(data=bytes(received[:max_bytes]), is_cut=True, size=size, media_type=media_type)
    return _LinkedRead(data=bytes(received), is_cut=False, size=size, media_type=media_type)


def _declared_size(*, response: httpx.Response) -> int | None:
    """The size of the whole file as the store declares it: the total of a range's `Content-Range`, else the `Content-Length`."""
    declared = (
        response.headers.get("Content-Range", "").rpartition("/")[2] if response.status_code == 206 else response.headers.get("Content-Length", "")
    )
    return int(declared) if declared.isascii() and declared.isdigit() else None


def _error_of_unreachable_api(*, exc: ApiUnreachableError) -> StoragePipelexApiError:
    msg = f"The Pipelex API could not be reached at {exc.api_url} ({exc.network_code})."
    return StoragePipelexApiError(msg, is_transient=True)


def _error_of_upload(*, exc: InputPreparationError) -> StoragePipelexApiError:
    """The storage error of an upload the platform's store refused or failed, which the SDK words without the grant."""
    match exc:
        case RejectedAssetError():
            msg = f"The Pipelex platform's store refused a file ({exc.status}, {exc.reason})."
            return StoragePipelexApiError(msg).with_error_code(PipelexErrorCode.STORAGE_UPLOAD_REFUSED).with_params(status=exc.status)
        case UploadTransportError():
            is_lasting = exc.status == 501 or exc.reason in {UploadTransportReason.INVALID_GRANT_URL, UploadTransportReason.REDIRECTED}
            msg = f"A file could not be sent to the Pipelex platform's store ({exc.reason})."
            return StoragePipelexApiError(msg, is_transient=not is_lasting)
        case _:
            return StoragePipelexApiError("A file could not be sent to the Pipelex platform's store.").with_error_code(CoreCode.RUNTIME_UNEXPECTED)
