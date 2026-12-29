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
by every value that names it, so it counts once, and a value that parses the text into a tree of its own, as a `JSON`
value does, counts the text's bytes again for its tree (`count_parsed_url_text`). What those texts and trees hold in
memory is added to what the run holds, which the work policy is asked about (`pipelex.system.run_memory_tally`).

In a dry run on mock inputs, a validation's or a run's, each loader answers the stand-in in scope,
unless the URL is one the caller gave, or a data URL, which carries its own text (`pipelex.system.read_stand_ins`).
An address that a value reads as JSON gives the JSON stand-in to every value reading it in the same call.

Loading performs IO, so it runs only where IO is allowed: input intake, a content-generation leaf, a PipeFunc, a
direct run. Workflow code never calls it.
"""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from functools import partial
from typing import NamedTuple

from pipelex.base_exceptions import PipelexUnexpectedError
from pipelex.config import fetch_max_bytes, run_url_text_max_bytes
from pipelex.system.read_stand_ins import get_read_stand_ins_for
from pipelex.system.run_memory_tally import ask_to_hold, scoped_run_memory_tally
from pipelex.system.telemetry.workflow_execution import get_workflow_execution
from pipelex.system.work_policy import is_work_policy_askable
from pipelex.tools.misc.async_utils import gather_bounded
from pipelex.tools.misc.exceptions import RemoteFileSizeBound, RemoteFileTooLargeError
from pipelex.tools.storage.storage_provider_abstract import StorageProviderAbstract
from pipelex.tools.uri.exceptions import UriContentTooLargeError, UriTextNotUtf8Error, UriTextRunBudgetError, UriTextTooLargeError
from pipelex.tools.uri.json_text_values import ask_to_parse_json, count_json_tree_parts
from pipelex.tools.uri.resolved_uri import ResolvedBase64DataUrl
from pipelex.tools.uri.uri_bytes import MAX_CONCURRENT_URI_READS, load_bytes_from_any_uri
from pipelex.tools.uri.uri_read_scope import UriReference, authorize_uri_read
from pipelex.tools.uri.uri_resolver import resolve_uri
from pipelex.tools.uri.url_text_budget import RunUrlTextTally, get_scoped_run_url_text_tally, scoped_run_url_text_budget


async def load_text_from_any_uri(
    uri: str,
    *,
    read_scope: str | None,
    position: str,
    storage_provider: StorageProviderAbstract | None = None,
    input_name: str | None = None,
    is_json: bool = False,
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
        is_json: Whether the caller parses the text as JSON, which decides the stand-in a dry run on mock inputs gives it.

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
        is_json=is_json,
        tally=get_scoped_run_url_text_tally(),
    )


class TextUnderLimit(NamedTuple):
    """The text a read under the caller's own limit loaded, or `None` for one past it, with its size in bytes: at least that much, past it."""

    text: str | None
    size: int


async def load_text_under_limit(
    *,
    uri: str,
    read_scope: str | None,
    position: str,
    max_bytes: int,
    storage_provider: StorageProviderAbstract | None = None,
    input_name: str | None = None,
    is_json: bool = False,
) -> TextUnderLimit:
    """Load the UTF-8 text a URL points at, for a caller holding its texts to a limit of its own, which it words itself.

    The read stops at `max_bytes`, or at the read cap when that is lower. It neither shares nor counts against the run's
    budget of URL text, since the caller holds what it loads to its own. ``is_json`` says whether the caller parses the
    text as JSON, which decides the stand-in a dry run on mock inputs gives it.

    Returns:
        The text with its size, or no text when it is past `max_bytes`.

    Raises:
        UriReadRefusedError: The URL is a storage key outside the read scope, or a local path, on a scoped run.
        StorageNotConfiguredError: The URL is a storage URI and no storage provider is given.
        UriTextTooLargeError: The text is past `[runtime.network] max_fetch_bytes`.
        RemoteFileTooLargeError: The http(s) URL serves more than that cap.
        UriTextNotUtf8Error: The bytes are not UTF-8.
    """
    authorize_uri_read(uri=uri, read_scope=read_scope, position=position, input_name=input_name)
    stand_in = get_stand_in_text(uri=uri, is_json=is_json)
    if stand_in is not None:
        size = len(stand_in.encode("utf-8"))
        return TextUnderLimit(text=stand_in if size <= max_bytes else None, size=size)
    read_cap = fetch_max_bytes()
    limit = min(max_bytes, read_cap)
    try:
        raw_bytes = await load_bytes_from_any_uri(uri, storage_provider=storage_provider, max_bytes=limit, input_name=input_name)
    except (UriContentTooLargeError, RemoteFileTooLargeError) as exc:
        known_size = _decoded_size_of(exc=exc)
        if limit >= read_cap or (known_size is not None and known_size > read_cap):
            refusal = _read_cap_refusal(exc=exc, position=position, input_name=input_name, max_bytes=read_cap)
            if refusal is exc:
                raise
            raise refusal from exc
        return TextUnderLimit(text=None, size=max(known_size or 0, limit + 1))
    return TextUnderLimit(text=_decoded_text(raw_bytes=raw_bytes, position=position, input_name=input_name), size=len(raw_bytes))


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
    run's scope, the call counts against a budget of its own. A text that values will parse as JSON is asked about here,
    before it is answered (`UriReference.json_tree_count`).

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
        WorkRefusedError: The work policy refuses the parsing of the JSON texts.
    """
    for uri_reference in uri_references:
        authorize_uri_read(uri=uri_reference.uri, read_scope=read_scope, position=uri_reference.position, input_name=uri_reference.input_name)
    with scoped_run_url_text_budget() as tally, scoped_run_memory_tally():
        load_factories: list[Callable[[], Awaitable[str]]] = [
            partial(
                _load_counted_text,
                uri=uri_reference.uri,
                position=uri_reference.position,
                storage_provider=storage_provider,
                input_name=uri_reference.input_name,
                is_json=uri_reference.json_tree_count > 0,
                tally=tally,
            )
            for uri_reference in uri_references
        ]
        texts = await gather_bounded(load_factories, max_concurrency=MAX_CONCURRENT_URI_READS)
        for uri_reference, text in zip(uri_references, texts, strict=True):
            await ask_to_parse_json(text=text, tree_count=uri_reference.json_tree_count, tally=tally)
        return texts


async def count_parsed_url_text(*, text: str, position: str, input_name: str | None) -> None:
    """Count a value about to parse a URL's text into a tree of its own against the run's budget of URL text.

    The run keeps one text per URL, which its read counted once, while each value parsing it, such as each `JSON` value
    naming the URL, keeps a tree of its own: each counts the text's bytes again, before it parses. Outside a run's scope
    no byte is counted, as a text read there is not. The work policy is then asked whether the run may hold the tree.

    Raises:
        UriTextRunBudgetError: The value would take the run's URL text past `[runtime.network] max_run_url_text_bytes`.
        WorkRefusedError: The work policy refuses what the run would hold in all.
    """
    tally = get_scoped_run_url_text_tally()
    if tally is not None:
        await _count_parsed_bytes(text=text, position=position, input_name=input_name, tally=tally)
    if is_work_policy_askable():
        # Workflow code, which starts no thread, counts in place, as it parses in place.
        is_in_workflow = get_workflow_execution() is not None
        nb_parts = count_json_tree_parts(text=text) if is_in_workflow else await asyncio.to_thread(count_json_tree_parts, text=text)
        ask_to_hold(values=nb_parts, characters=len(text))


async def _count_parsed_bytes(*, text: str, position: str, input_name: str | None, tally: RunUrlTextTally) -> None:
    # A compact ASCII string is its own UTF-8, so only a text holding other characters is encoded to be measured.
    nb_bytes = len(text) if text.isascii() else len(text.encode("utf-8"))
    budget = run_url_text_max_bytes()
    limit = await tally.reserve(cap=nb_bytes, budget=budget)
    is_within_budget = limit >= nb_bytes
    loaded_before = tally.loaded
    tally.settle(reserved=limit, loaded=nb_bytes if is_within_budget else 0)
    if not is_within_budget:
        msg = (
            f"Could not read {position}: parsing its text would take what this run holds of texts read from URLs past the "
            f"{budget} bytes a run reads in all, {loaded_before} bytes being held already."
        )
        raise UriTextRunBudgetError(msg, limit=budget, size=loaded_before + nb_bytes, input_name=input_name)


def get_stand_in_text(*, uri: str, is_json: bool) -> str | None:
    """The text a dry run on mock inputs gives in place of the one at the URL, or `None` when the URL is to be read.

    Raises:
        DataUrlError: The URL is a `data:` URL this runtime does not read.
    """
    read_stand_ins = get_read_stand_ins_for(address=uri)
    if read_stand_ins is None or isinstance(resolve_uri(uri), ResolvedBase64DataUrl):
        return None
    return read_stand_ins.json_text if is_json else read_stand_ins.text


async def _load_counted_text(
    *,
    uri: str,
    position: str,
    storage_provider: StorageProviderAbstract | None,
    input_name: str | None,
    is_json: bool,
    tally: RunUrlTextTally | None,
) -> str:
    """Load an authorized URL's text under the read cap and, with a tally, once for the run and within what it has left.

    A read the run's tally shares answers every caller with its outcome, and each caller words a refusal itself, naming
    its own position and input.

    Raises:
        UriTextTooLargeError: The text is past the read cap, by its size before the read or once read.
        UriTextRunBudgetError: The text would take the run past its budget of URL text.
        RemoteFileTooLargeError: The http(s) URL serves more than the read cap.
        UriTextNotUtf8Error: The bytes are not UTF-8.
    """
    stand_in = get_stand_in_text(uri=uri, is_json=is_json)
    if stand_in is not None:
        return stand_in
    read_cap = fetch_max_bytes()
    if tally is None:
        raw_bytes = await _load_capped_bytes(uri=uri, position=position, storage_provider=storage_provider, input_name=input_name, max_bytes=read_cap)
        return _decoded_text(raw_bytes=raw_bytes, position=position, input_name=input_name)
    shared_read = await tally.read_once(
        uri=uri,
        read=partial(_read_text_within_budget, uri=uri, storage_provider=storage_provider, input_name=input_name, tally=tally, read_cap=read_cap),
    )
    if shared_read.text is not None:
        return shared_read.text
    if shared_read.not_utf8 is not None:
        raise _not_utf8_refusal(exc=shared_read.not_utf8, position=position, input_name=input_name) from shared_read.not_utf8
    if shared_read.too_large is None:
        msg = f"The shared read of {position} ended with neither a text nor a refusal."
        raise PipelexUnexpectedError(msg)
    if shared_read.past_read_cap:
        refusal = _read_cap_refusal(exc=shared_read.too_large, position=position, input_name=input_name, max_bytes=read_cap)
        if refusal is shared_read.too_large:
            raise refusal
        raise refusal from shared_read.too_large
    msg = (
        f"Could not read {position}: the texts this run reads from URLs would pass the {shared_read.budget} bytes a run "
        f"reads in all, {shared_read.loaded_before} bytes being read already."
    )
    raise UriTextRunBudgetError(
        msg, limit=shared_read.budget, size=shared_read.loaded_before + shared_read.refused_size, input_name=input_name
    ) from shared_read.too_large


@dataclass(frozen=True)
class _SharedTextRead:
    """The outcome of one read the run's tally shares: the text, or what refused it, for each caller to word its refusal."""

    text: str | None = None
    not_utf8: UnicodeDecodeError | None = None
    too_large: UriContentTooLargeError | RemoteFileTooLargeError | None = None
    past_read_cap: bool = False
    budget: int = 0
    loaded_before: int = 0
    refused_size: int = 0


async def _read_text_within_budget(
    *,
    uri: str,
    storage_provider: StorageProviderAbstract | None,
    input_name: str | None,
    tally: RunUrlTextTally,
    read_cap: int,
) -> _SharedTextRead:
    """Read a URL's text under the smaller of the read cap and what the run has left, reserved before the read and counted after.

    Raises:
        WorkRefusedError: The work policy refuses what the run would hold in all.
    """
    budget = run_url_text_max_bytes()
    limit = await tally.reserve(cap=read_cap, budget=budget)
    loaded_size = 0
    try:
        try:
            raw_bytes = await load_bytes_from_any_uri(uri, storage_provider=storage_provider, max_bytes=limit, input_name=input_name)
        except (UriContentTooLargeError, RemoteFileTooLargeError) as exc:
            known_size = _decoded_size_of(exc=exc)
            past_read_cap = limit >= read_cap or (known_size is not None and known_size > read_cap)
            return _SharedTextRead(
                too_large=exc, past_read_cap=past_read_cap, budget=budget, loaded_before=tally.loaded, refused_size=known_size or limit + 1
            )
        try:
            text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            return _SharedTextRead(not_utf8=exc)
        ask_to_hold(values=1, characters=len(text))
        loaded_size = len(raw_bytes)
    finally:
        tally.settle(reserved=limit, loaded=loaded_size)
    return _SharedTextRead(text=text)


def _decoded_size_of(*, exc: UriContentTooLargeError | RemoteFileTooLargeError) -> int | None:
    """The size a refusal knows the text to be, when it knows it: a stored object's, or a remote body's decoded size."""
    if isinstance(exc, UriContentTooLargeError):
        return exc.size
    if exc.bound == RemoteFileSizeBound.DECODED:
        return exc.size
    return None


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
        raise _not_utf8_refusal(exc=exc, position=position, input_name=input_name) from exc


def _not_utf8_refusal(*, exc: UnicodeDecodeError, position: str, input_name: str | None) -> UriTextNotUtf8Error:
    """The refusal of stored bytes that are not UTF-8."""
    msg = f"Could not read {position} as a text: its stored bytes are not UTF-8 ({exc.reason} at byte {exc.start})."
    return UriTextNotUtf8Error(msg, input_name=input_name)
