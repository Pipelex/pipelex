"""Load the text behind a URL a value carries, under the run's read scope.

A `Text`, `Markdown`, `Html` or `JSON` content holds its value inline or a URL to it in storage (see
`pipelex.core.stuffs.stored_value_content`). This is the read of such a URL, beside the loaders of bytes
(`uri_bytes`): the read scope is checked first, exactly as for an image a prompt reads, so a stored key another run
owns is refused with the same `UriReadRefusedError` before any byte is read, and the bytes are then decoded as UTF-8,
the encoding every stored text is written in.

A text is read whole, so it is bounded by `[runtime.network] max_fetch_bytes`, the most bytes any read of a URL takes,
as a template input a `PipeDocGen` step reads is: a stored object is sized before it is read, a data URL by the length
of its text, and an http(s) URL's body as the fetch streams it.

The texts one run loads are bounded together too, by `[runtime.network] max_run_url_text_bytes`
(`pipelex.tools.uri.url_text_budget`): a read inside a run's scope is capped by what the run has left as well, and a
text that would pass it is refused as too large. Inside that scope each URL is read once for the run and its text shared
by every value that names it, so it counts once.

Loading performs IO, so it runs only where IO is allowed: input intake, a content-generation leaf, a PipeFunc, a
direct run. Workflow code never calls it.
"""

from collections.abc import Awaitable, Callable, Sequence
from functools import partial

from pipelex.config import fetch_max_bytes, run_url_text_max_bytes
from pipelex.tools.misc.async_utils import gather_bounded
from pipelex.tools.misc.exceptions import RemoteFileTooLargeError
from pipelex.tools.storage.storage_provider_abstract import StorageProviderAbstract
from pipelex.tools.uri.exceptions import UriContentTooLargeError, UriTextNotUtf8Error, UriTextRunBudgetError, UriTextTooLargeError
from pipelex.tools.uri.uri_bytes import MAX_CONCURRENT_URI_READS, load_bytes_from_any_uri
from pipelex.tools.uri.uri_read_scope import UriReference, authorize_uri_read
from pipelex.tools.uri.url_text_budget import RunUrlTextTally, get_scoped_run_url_text_tally, scoped_run_url_text_budget


async def load_text_from_any_uri(
    uri: str,
    *,
    read_scope: str | None,
    position: str,
    storage_provider: StorageProviderAbstract | None = None,
    input_name: str | None = None,
) -> str:
    """Load the UTF-8 text a URL points at, refusing a URL the run's read scope does not allow, or past the read cap.

    Inside a run's scope (`scoped_run_url_text_budget`), the text counts against the run's budget of URL text as well.

    Args:
        uri: A storage URI, an HTTP(S) URL or a base64 data URL.
        read_scope: The run's read scope, ``None`` for an unscoped run, which reads everything.
        position: Where the URL sits, in the caller's words ("the text input 'pages'"), which a refusal names in place
            of the URL itself.
        storage_provider: The storage provider that resolves a storage URI, required for one.
        input_name: The input whose value the URL is, when the reader knows it, which a refusal of the text names.

    Returns:
        The decoded text.

    Raises:
        UriReadRefusedError: The URL is a storage key outside the read scope, or a local path, on a scoped run.
        StorageNotConfiguredError: The URL is a storage URI and no storage provider is given.
        UriTextTooLargeError: The stored object, the local file or the data URL is past `[runtime.network] max_fetch_bytes`, refused unread.
        UriTextRunBudgetError: The text would take the run's URL text past `[runtime.network] max_run_url_text_bytes`.
        RemoteFileTooLargeError: The http(s) URL serves more than that cap.
        UriTextNotUtf8Error: The bytes are not UTF-8.
    """
    authorize_uri_read(uri=uri, read_scope=read_scope, position=position, input_name=input_name)
    return await _load_counted_text(
        uri=uri,
        position=position,
        storage_provider=storage_provider,
        input_name=input_name,
        tally=get_scoped_run_url_text_tally(),
    )


async def load_texts_from_any_uris(
    *,
    uri_references: Sequence[UriReference],
    read_scope: str | None,
    storage_provider: StorageProviderAbstract | None = None,
) -> list[str]:
    """Load the text behind each reference, each URL read once for the run, all of them within the run's budget of URL text.

    Every reference is authorized before anything is read, so a refusal names the reference it is about. The run's
    tally reads each URL once and shares its text, so references naming one URL share one read and count once
    (`pipelex.tools.uri.url_text_budget`). The reads overlap, at most `MAX_CONCURRENT_URI_READS` at a time. Outside any
    run's scope, the call counts against a budget of its own.

    Args:
        uri_references: The URLs to read, with where each sits.
        read_scope: The run's read scope, ``None`` for an unscoped run.
        storage_provider: The storage provider that resolves a storage URI, required for one.

    Returns:
        The text of each reference, in their order.

    Raises:
        UriReadRefusedError: A URL is outside the run's read scope, or a local path, on a scoped run.
        StorageNotConfiguredError: A URL is a storage URI and no storage provider is given.
        UriTextTooLargeError: A text is past `[runtime.network] max_fetch_bytes`.
        UriTextRunBudgetError: The texts would take the run's URL text past `[runtime.network] max_run_url_text_bytes`.
        RemoteFileTooLargeError: An http(s) URL serves more than the read cap.
        UriTextNotUtf8Error: The bytes of a text are not UTF-8.
    """
    for uri_reference in uri_references:
        authorize_uri_read(uri=uri_reference.uri, read_scope=read_scope, position=uri_reference.position, input_name=uri_reference.input_name)
    with scoped_run_url_text_budget() as tally:
        load_factories: list[Callable[[], Awaitable[str]]] = [
            partial(
                _load_counted_text,
                uri=uri_reference.uri,
                position=uri_reference.position,
                storage_provider=storage_provider,
                input_name=uri_reference.input_name,
                tally=tally,
            )
            for uri_reference in uri_references
        ]
        return await gather_bounded(load_factories, max_concurrency=MAX_CONCURRENT_URI_READS)


async def _load_counted_text(
    *,
    uri: str,
    position: str,
    storage_provider: StorageProviderAbstract | None,
    input_name: str | None,
    tally: RunUrlTextTally | None,
) -> str:
    """Load an authorized URL's text under the read cap and, with a tally, once for the run and within what it has left.

    Raises:
        UriTextTooLargeError: The text is past the read cap, by its size before the read or once read.
        UriTextRunBudgetError: The text would take the run past its budget of URL text.
        RemoteFileTooLargeError: The http(s) URL serves more than the read cap.
        UriTextNotUtf8Error: The bytes are not UTF-8.
    """
    read_cap = fetch_max_bytes()
    if tally is None:
        raw_bytes = await _load_capped_bytes(uri=uri, position=position, storage_provider=storage_provider, input_name=input_name, max_bytes=read_cap)
        return _decoded_text(raw_bytes=raw_bytes, position=position, input_name=input_name)
    return await tally.read_once(
        uri=uri,
        read=partial(
            _load_text_within_budget,
            uri=uri,
            position=position,
            storage_provider=storage_provider,
            input_name=input_name,
            tally=tally,
            read_cap=read_cap,
        ),
    )


async def _load_text_within_budget(
    *,
    uri: str,
    position: str,
    storage_provider: StorageProviderAbstract | None,
    input_name: str | None,
    tally: RunUrlTextTally,
    read_cap: int,
) -> str:
    """Read a URL's text under the smaller of the read cap and what the run has left, then count it against the run.

    Raises:
        UriTextTooLargeError: The text is past the read cap, by its size before the read or once read.
        UriTextRunBudgetError: The text would take the run past its budget of URL text.
        RemoteFileTooLargeError: The http(s) URL serves more than the read cap.
        UriTextNotUtf8Error: The bytes are not UTF-8.
    """
    budget = run_url_text_max_bytes()
    limit = tally.limit(cap=read_cap, budget=budget)
    try:
        raw_bytes = await load_bytes_from_any_uri(uri, storage_provider=storage_provider, max_bytes=limit, input_name=input_name)
    except (UriContentTooLargeError, RemoteFileTooLargeError) as exc:
        known_size = exc.size if isinstance(exc, UriContentTooLargeError) else None
        if limit >= read_cap or (known_size is not None and known_size > read_cap):
            # The read cap, not the run's budget, is what the text passed.
            raise _read_cap_refusal(exc=exc, position=position, input_name=input_name, max_bytes=read_cap) from exc
        raise _run_budget_refusal(position=position, input_name=input_name, budget=budget, tally=tally, size=known_size or limit + 1) from exc
    text = _decoded_text(raw_bytes=raw_bytes, position=position, input_name=input_name)
    if not tally.count(size=len(raw_bytes), budget=budget):
        # Reads running at once loaded what this one was read within.
        raise _run_budget_refusal(position=position, input_name=input_name, budget=budget, tally=tally, size=len(raw_bytes))
    return text


def _run_budget_refusal(*, position: str, input_name: str | None, budget: int, tally: RunUrlTextTally, size: int) -> UriTextRunBudgetError:
    """The refusal of a text of at least ``size`` bytes that would take the run's URL text past ``budget``."""
    msg = (
        f"Could not read {position}: the texts this run reads from URLs would pass the {budget} bytes a run reads "
        f"in all, {tally.loaded} bytes being read already."
    )
    return UriTextRunBudgetError(msg, limit=budget, size=tally.loaded + size, input_name=input_name)


async def _load_capped_bytes(
    *, uri: str, position: str, storage_provider: StorageProviderAbstract | None, input_name: str | None, max_bytes: int
) -> bytes:
    """The bytes behind an authorized URL, under the read cap.

    Raises:
        UriTextTooLargeError: The stored object, the local file or the data URL is past the cap.
        RemoteFileTooLargeError: The http(s) URL serves more than the cap.
    """
    try:
        return await load_bytes_from_any_uri(uri, storage_provider=storage_provider, max_bytes=max_bytes, input_name=input_name)
    except UriContentTooLargeError as exc:
        raise _read_cap_refusal(exc=exc, position=position, input_name=input_name, max_bytes=max_bytes) from exc


def _read_cap_refusal(
    *, exc: UriContentTooLargeError | RemoteFileTooLargeError, position: str, input_name: str | None, max_bytes: int
) -> UriTextTooLargeError | RemoteFileTooLargeError:
    """The refusal of a text past the read cap: the fetch's own for an http(s) URL, a text's for any other."""
    if isinstance(exc, RemoteFileTooLargeError):
        return exc
    msg = f"Could not read {position}: it is {exc.size} bytes, past the {max_bytes} bytes a text is read up to."
    return UriTextTooLargeError(msg, limit=max_bytes, size=exc.size, input_name=input_name)


def _decoded_text(*, raw_bytes: bytes, position: str, input_name: str | None) -> str:
    """The text of stored bytes, which every stored text is written in UTF-8.

    Raises:
        UriTextNotUtf8Error: The bytes are not UTF-8.
    """
    try:
        return raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        msg = f"Could not read {position} as a text: its stored bytes are not UTF-8 ({exc.reason} at byte {exc.start})."
        raise UriTextNotUtf8Error(msg, input_name=input_name) from exc
