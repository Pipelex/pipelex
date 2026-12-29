"""Load the value a `Text`, `Markdown`, `Html` or `JSON` content keeps in storage.

The content classes perform no IO (`pipelex.core.stuffs.stored_value_content`), so the read lives here, imported only
by code allowed to perform IO: input intake, a content-generation leaf, a PipeFunc, a direct run. Workflow code never
loads. The read goes through `load_text_from_any_uri`, which checks the run's read scope first, so a key outside it is
refused with the `UriReadRefusedError` an image read raises, before any byte is read.

`load_stored_values` loads every value a tree of contents holds, as `find_unloaded_stored_values`
(`pipelex.core.stuffs.stored_value_walker`) found them: what a content-generation leaf does before it renders a prompt.
The reads overlap, at most `MAX_CONCURRENT_URI_READS` at a time, so a list of many stored pages does not open as many
reads at once; values naming one URL share one read, and the texts count against the run's budget of URL text.

A caller may hold the values it loads to a budget of its own, in bytes of text and in JSON values
(`StoredValuesBudget`), as a host does for the memory it hands to a sandbox. The bytes are bounded as they are read, the
JSON values are counted in a text before it is parsed, and the parsing then runs in a thread.

A stored value that cannot be read as one of its kind is a URL a caller or a method pointed at the wrong file, so each
refusal is an input's (`input.file_unreadable`, `input.too_large`), naming the stuff whose value it is.
"""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from functools import partial
from typing import Annotated

from pydantic import Field
from pydantic.dataclasses import dataclass

from pipelex.config import fetch_max_bytes
from pipelex.core.stuffs.exceptions import StoredValuesBudgetError, StoredValueUnreadableError
from pipelex.core.stuffs.json_content import JSONContent
from pipelex.core.stuffs.stored_value_content import StoredValueContent
from pipelex.core.stuffs.stored_value_walker import StoredValueAtPath
from pipelex.system.run_memory_tally import scoped_run_memory_tally
from pipelex.tools.misc.async_utils import gather_bounded
from pipelex.tools.storage.storage_provider_abstract import PIPELEX_STORAGE_SCHEME, StorageProviderAbstract
from pipelex.tools.uri.json_text_values import ask_to_parse_json, count_json_values
from pipelex.tools.uri.uri_bytes import MAX_CONCURRENT_URI_READS
from pipelex.tools.uri.uri_text import count_parsed_url_text, load_text_from_any_uri, load_text_under_limit
from pipelex.tools.uri.url_text_budget import RunUrlTextTally, get_scoped_run_url_text_tally, scoped_run_url_text_budget


@dataclass(frozen=True, kw_only=True)
class StoredValuesBudget:
    """The most the stored values one call loads may hold together, each value counted, those naming one URL included.

    Attributes:
        max_bytes: The bytes of their texts, as stored.
        max_json_values: The values of the `JSON` ones: each object, list, string, number, boolean and null counts as
            one, and an object's keys do not count.
    """

    max_bytes: Annotated[int, Field(ge=0)]
    max_json_values: Annotated[int, Field(ge=0)]


class _BudgetTally:
    """What one call has loaded against its budget."""

    def __init__(self) -> None:
        self.text_bytes = RunUrlTextTally()
        self.json_values = 0


async def load_stored_value(
    content: StoredValueContent,
    *,
    read_scope: str | None,
    position: str,
    storage_provider: StorageProviderAbstract | None = None,
    input_name: str | None = None,
) -> None:
    """Load a content's stored value once, under the run's read scope, and keep it on the content.

    The content's fields are left unchanged, so a dump of it is still its reference. A content holding its value
    inline, or already loaded, reads nothing. Once loaded, the value reads synchronously (`require_text`,
    `require_inner_html`, `require_json_obj`, every `rendered_*` method).

    Args:
        content: The content whose value to load.
        read_scope: The run's read scope, ``None`` for an unscoped run.
        position: Where the value sits, in the caller's words ("the text input 'pages'"), which a refusal names.
        storage_provider: The storage provider that resolves a storage URI, required for one.
        input_name: The stuff whose value it is, when the caller knows it, which a refusal names as its input.

    Raises:
        UriReadRefusedError: The URL is outside the run's read scope, or a local path, on a scoped run.
        StorageNotConfiguredError: The URL is a storage URI and no storage provider is given.
        UriTextTooLargeError: The stored value is past `[runtime.network] max_fetch_bytes`.
        UriTextRunBudgetError: The value would take the run's URL text past `[runtime.network] max_run_url_text_bytes`,
            a `JSON` value's parsed tree counted as its text's bytes again.
        WorkRefusedError: The work policy refuses the parsing of a `JSON` value.
        UriTextNotUtf8Error: The stored bytes are not UTF-8.
        StoredValueUnreadableError: The stored text is not a value of the content's kind.
    """
    if content.url is None or content.is_loaded:
        return
    text = await load_text_from_any_uri(
        content.url,
        read_scope=read_scope,
        position=position,
        storage_provider=storage_provider,
        input_name=input_name,
        is_json=isinstance(content, JSONContent),
    )
    if isinstance(content, JSONContent):
        await count_parsed_url_text(text=text, position=position, input_name=input_name)
        await ask_to_parse_json(text=text, tree_count=1, tally=get_scoped_run_url_text_tally())
    try:
        if isinstance(content, JSONContent):
            await asyncio.to_thread(content.accept_loaded_text, text=text)
        else:
            content.accept_loaded_text(text=text)
    except StoredValueUnreadableError as exc:
        exc.with_input(input_name=input_name)
        raise


async def load_stored_values(
    *,
    stored_values: Sequence[StoredValueAtPath],
    read_scope: str | None,
    storage_provider: StorageProviderAbstract | None = None,
    budget: StoredValuesBudget | None = None,
) -> None:
    """Load each of the stored values found in a tree of contents, a bounded number at a time, each refusal naming its path.

    Values naming one URL share one read, the texts count against the run's budget of URL text
    (`pipelex.tools.uri.url_text_budget`), and each value keeps its text as soon as it is read, even when another
    value's read fails.

    With a `budget`, the values are held to it instead of the run's budget of URL text: each read stops at what the budget
    has left, the JSON values of a text are counted before it is parsed, and a text is parsed in a thread.

    Args:
        stored_values: The values to load, as `find_unloaded_stored_values` lists them.
        read_scope: The run's read scope, ``None`` for an unscoped run.
        storage_provider: The storage provider that resolves a storage URI, required for one.
        budget: The most the values may hold together, ``None`` to hold them to the run's budget of URL text alone.

    Raises:
        UriReadRefusedError: A URL is outside the run's read scope, or a local path, on a scoped run.
        StorageNotConfiguredError: A URL is a storage URI and no storage provider is given.
        UriTextTooLargeError: A stored value is past `[runtime.network] max_fetch_bytes`.
        UriTextRunBudgetError: The values would take the run's URL text past `[runtime.network] max_run_url_text_bytes`.
        StoredValuesBudgetError: The values hold more together than `budget`.
        UriTextNotUtf8Error: The stored bytes of a value are not UTF-8.
        StoredValueUnreadableError: The stored text of a value is not a value of its content's kind.
    """
    if not stored_values:
        return
    if budget is not None:
        await _load_stored_values_within_budget(stored_values=stored_values, read_scope=read_scope, storage_provider=storage_provider, budget=budget)
        return
    # One scope for the call, so its values count on one tally, the run's when there is one, and naming one URL share one
    # read. Each value keeps its text as soon as it is read, whether or not another read of the call fails.
    with scoped_run_url_text_budget(), scoped_run_memory_tally():
        load_factories: list[Callable[[], Awaitable[None]]] = [
            partial(
                load_stored_value,
                stored_value.content,
                read_scope=read_scope,
                position=stored_value.position,
                storage_provider=storage_provider,
                input_name=stored_value.input_name,
            )
            for stored_value in stored_values
        ]
        await gather_bounded(load_factories, max_concurrency=MAX_CONCURRENT_URI_READS)


async def _load_stored_values_within_budget(
    *,
    stored_values: Sequence[StoredValueAtPath],
    read_scope: str | None,
    storage_provider: StorageProviderAbstract | None,
    budget: StoredValuesBudget,
) -> None:
    """Load the stored values, those naming one URL by one read, a bounded number of reads at a time, within the budget."""
    values_by_url: dict[str, list[StoredValueAtPath]] = {}
    for stored_value in stored_values:
        if stored_value.content.url is not None and not stored_value.content.is_loaded:
            values_by_url.setdefault(stored_value.content.url, []).append(stored_value)
    tally = _BudgetTally()
    load_factories: list[Callable[[], Awaitable[None]]] = [
        partial(
            _load_url_within_budget,
            url=url,
            values=values,
            read_scope=read_scope,
            storage_provider=storage_provider,
            budget=budget,
            tally=tally,
        )
        for url, values in values_by_url.items()
    ]
    await gather_bounded(load_factories, max_concurrency=MAX_CONCURRENT_URI_READS)


async def _load_url_within_budget(
    *,
    url: str,
    values: list[StoredValueAtPath],
    read_scope: str | None,
    storage_provider: StorageProviderAbstract | None,
    budget: StoredValuesBudget,
    tally: _BudgetTally,
) -> None:
    """Read one URL for the values naming it, each of which counts its bytes and its JSON values, and keep its text on each.

    Raises:
        StoredValuesBudgetError: The values would take the call past its budget.
    """
    text = await _read_text_within_budget(
        url=url, values=values, read_scope=read_scope, storage_provider=storage_provider, budget=budget, tally=tally
    )
    json_values = [stored_value for stored_value in values if isinstance(stored_value.content, JSONContent)]
    if json_values:
        nb_json_values = await asyncio.to_thread(count_json_values, text=text, limit=budget.max_json_values)
        tally.json_values += nb_json_values * len(json_values)
        if tally.json_values > budget.max_json_values:
            msg = (
                f"Could not load {json_values[0].position}: the stored JSON of this call holds more than the "
                f"{budget.max_json_values} JSON values it may hold together."
            )
            raise StoredValuesBudgetError(
                msg, unit="values", limit=budget.max_json_values, size=tally.json_values, input_name=json_values[0].input_name
            )
    for stored_value in values:
        try:
            if isinstance(stored_value.content, JSONContent):
                await asyncio.to_thread(stored_value.content.accept_loaded_text, text=text)
            else:
                stored_value.content.accept_loaded_text(text=text)
        except StoredValueUnreadableError as exc:
            exc.with_input(input_name=stored_value.input_name)
            raise


async def _read_text_within_budget(
    *,
    url: str,
    values: list[StoredValueAtPath],
    read_scope: str | None,
    storage_provider: StorageProviderAbstract | None,
    budget: StoredValuesBudget,
    tally: _BudgetTally,
) -> str:
    """The text of one URL, its bytes counted once for each value naming it, read under what the budget has left.

    A read reserves the most it may load, so the reads in flight never pass the budget together. One reserving the whole
    read cap would leave no room for the others, so the size the reference of a stored object states is tried first, and the
    read cap only when the object turns out larger. Any other URL is asked for once, whatever size its reference states.

    Raises:
        StoredValuesBudgetError: The text would take the call past `budget.max_bytes`.
    """
    first = values[0]
    read_cap = fetch_max_bytes()
    stated_size = first.content.size if url.startswith(PIPELEX_STORAGE_SCHEME) else None
    caps = [stated_size, read_cap] if stated_size is not None and stated_size < read_cap else [read_cap]
    size = 0
    for cap in caps:
        needed = cap * len(values)
        reserved = await tally.text_bytes.reserve(cap=needed, budget=budget.max_bytes)
        loaded = 0
        try:
            read = await load_text_under_limit(
                uri=url,
                read_scope=read_scope,
                position=first.position,
                max_bytes=reserved // len(values),
                storage_provider=storage_provider,
                input_name=first.input_name,
                is_json=any(isinstance(stored_value.content, JSONContent) for stored_value in values),
            )
            size = tally.text_bytes.loaded + read.size * len(values)
            if read.text is not None:
                loaded = read.size * len(values)
                return read.text
        finally:
            tally.text_bytes.settle(reserved=reserved, loaded=loaded)
        if reserved < needed:
            # Limited by what the budget has left, not by the size stated: no larger read would fit.
            break
    msg = f"Could not load {first.position}: the stored values of this call would pass the {budget.max_bytes} bytes they may hold together."
    raise StoredValuesBudgetError(msg, unit="bytes", limit=budget.max_bytes, size=size, input_name=first.input_name)
