"""Prepare a run's file inputs: establish each one's format, and relocate it to storage when configured.

This module walks the WorkingMemory a run starts from and visits every ImageContent, DocumentContent
and AudioContent, including list items and the fields nested in structured content. It does two
things to each:

- **Identification**, always (mock inputs aside, which the caller skips): the content's `mime_type`
  is stamped with the type that describes its bytes, so every later check and operator reads the
  format instead of guessing it again. The bytes are the truth: a sniffed type replaces a declared
  one. A stored file is identified by a head read of its first bytes, a data URL and a local file by
  the bytes already in hand. An http(s) input is never fetched, and keeps the type the caller
  declared. A declared type is read as its bare `type/subtype`, its parameters dropped, and one that
  is not a single media type is refused, naming the input. An Image input whose bytes identify something other than an image is refused here,
  before it is relocated, whatever will consume it.
- **Relocation**, when the run is configured for it: a data URL, or a local file when local uploads
  are enabled, is stored and its url becomes a `pipelex-storage://` reference, and every input gets
  a `public_url` a template can render.

The `Text`, `Markdown`, `Html` and `JSON` inputs are visited too. One a caller gave as a `url` has that URL authorized
under the run's read scope, as a file input's is, and is loaded later where a step reads it. One given inline whose
value is past `[runtime.storage] inline_text_max_bytes` is stored under `{storage_scope}/assets/` when the run relocates
its inputs, and travels as its reference from then on (`pipelex.core.stuffs.stored_value_storer`).

`collect_file_inputs` then reads the stamped formats back, each with its path in the inputs
(`transcripts[2]`, `case.attachment`), for the checks that refuse a run before it starts.
"""

import asyncio
import base64
from collections.abc import Coroutine, Iterator, Mapping, Sequence
from enum import StrEnum
from pathlib import Path
from typing import Any, Final, NamedTuple, TypeAlias, TypeVar, cast

import shortuuid
from mthds.protocol.problem.registry import CoreCode
from pydantic import BaseModel, ConfigDict

from pipelex.config import fetch_max_bytes, get_config
from pipelex.core.concepts.file_format_sites import (
    FILE_LIST_ITEM_SEGMENT,
    MIME_TYPE_SEGMENT,
    UNTRACKED_LIST,
    FileFormatReceiver,
    FileFormatSite,
    FileFormatSites,
    deciding_media_type,
)
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.file_content import FILE_CONTENT_CLASSES, FileContent, file_name_of, format_file_value_path, iter_file_contents
from pipelex.core.stuffs.gap_content import GapContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.json_content import JSON_FILE_TYPE, JSONContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stored_value_content import StoredValueContent
from pipelex.core.stuffs.stored_value_storer import store_value_if_large
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.language.file_formats import media_type_is_in_formats
from pipelex.pipeline.exceptions import (
    PipelineInputContentError,
    PipelineInputFileFormatError,
    PipelineInputNotAnAudioError,
    PipelineInputNotAnImageError,
    PipelineInputUrlInvalidError,
    PipelineInputUrlMissingError,
)
from pipelex.runtime_hub import get_storage_provider
from pipelex.system.entry_file_reads import EntryFileRead, entry_file_url_digest
from pipelex.system.storage_scope import INPUT_ASSETS_LEAF
from pipelex.tools.misc.audio_file_types import canonical_audio_mime_type
from pipelex.tools.misc.exceptions import DeclaredMediaTypeError
from pipelex.tools.misc.file_utils import load_binary_async
from pipelex.tools.misc.filetype_utils import (
    FILE_HEAD_NB_BYTES,
    IMAGE_FORMAT_KEY,
    UNKNOWN_FILE_TYPE,
    declared_media_type,
    describe_file_format,
    format_key_from_mime_type,
    guess_file_type_from_bytes,
    identify_audio_mime_type,
    identify_mime_type,
    is_unknown_media_type,
    mime_type_to_extension,
    reported_media_type,
)
from pipelex.tools.misc.http_utils import validate_http_url_syntax
from pipelex.tools.storage.exceptions import StorageFileNotFoundError, StorageInvalidUriError
from pipelex.tools.storage.storage_file_name import path_safe_extension, path_safe_file_name
from pipelex.tools.storage.storage_provider_abstract import StorageProviderAbstract
from pipelex.tools.uri.data_url import ACCEPTED_DATA_URL_FORM, is_data_url, parse_base64_data_url
from pipelex.tools.uri.data_url_exceptions import DataUrlError
from pipelex.tools.uri.exceptions import STORED_TEXT_FILE_TYPE
from pipelex.tools.uri.resolved_uri import ResolvedBase64DataUrl, ResolvedHttpUrl, ResolvedLocalPath, ResolvedPipelexStorage, UriKind
from pipelex.tools.uri.uri_bytes import load_bytes_from_any_uri
from pipelex.tools.uri.uri_read_scope import authorize_uri_read
from pipelex.tools.uri.uri_resolver import resolve_uri

# Where a file sits in a run's inputs: the input's name, then field names and list indexes.
# `("transcripts", 2)` is `transcripts[2]`, `("case", "attachment")` is `case.attachment`.
FileInputPath: TypeAlias = tuple[str | int, ...]

# How many file inputs are prepared at once. A list of stored documents is identified by one head
# read each, and these overlap rather than costing a round-trip each in sequence.
MAX_CONCURRENT_FILE_IDENTIFICATIONS: Final[int] = 8

_ResultT = TypeVar("_ResultT")


class FileInputKind(StrEnum):
    """Which content class holds a file input: what the caller's input slot promises it is."""

    IMAGE = "image"
    DOCUMENT = "document"
    AUDIO = "audio"


class IdentifiedFileInput(BaseModel):
    """One file input of a run, with the format its preparation established."""

    model_config = ConfigDict(frozen=True)

    path: FileInputPath
    kind: FileInputKind
    uri_kind: UriKind
    mime_type: str | None
    file_name: str | None = None
    """The file's original name, which a step reading a table judges a CSV file by when its type names no table format."""

    @property
    def display_path(self) -> str:
        """The path as a caller reads it: `transcripts[2]`, `case.attachment`."""
        return format_file_value_path(self.path)

    @property
    def format_key(self) -> str | None:
        """The key every format check compares, `None` when the format is unknown."""
        return format_key_from_mime_type(mime_type=self.mime_type)


class _BatchedListKey(NamedTuple):
    """A list a batch iterates over, as one file sees it: the list's path, and which item each of its leading item segments is,
    `None` for one that stands for any item, as every item segment after them does.
    """

    list_path: tuple[str, ...]
    item_positions: tuple[int | None, ...]


class _BatchedListsKey(NamedTuple):
    """The lists of one path below the items the files share: their path, which items its leading item segments are, and
    whether each item segment after those tells the lists apart, or stands for any item.
    """

    list_path: tuple[str, ...]
    shared_positions: tuple[int, ...]
    is_told_apart: tuple[bool, ...]


class _PreparationContext(NamedTuple):
    """What every visited file input is prepared with, shared by the whole walk."""

    storage: StorageProviderAbstract
    storage_scope: str
    read_scope: str | None
    is_relocation_enabled: bool
    is_dry_run: bool
    semaphore: asyncio.Semaphore
    file_format_sites: Mapping[str, FileFormatSites]
    """The file-format sites of each input slot, by slot name: a file read here is checked against its site's formats."""
    file_format_receivers: Mapping[str, Sequence[FileFormatReceiver]]
    """The step slots that receive each input's value, or part of it, by input name: a file read here is checked against
    each one whose step runs with it (`_receiver_reaches_file`)."""
    entry_contents: Mapping[str, Any]
    """The value of each input as the caller gave it, by input name, which says which batched lists hold an item."""
    deciding_media_types: dict[FileInputPath, str | None]
    """The type the read of each file whose bytes were read here decided, by its path, which the run's later judgments of
    the file reuse (`pipelex.system.entry_file_reads`). Written as each file is read."""
    batched_lists_holding_items: dict[_BatchedListsKey, frozenset[tuple[int, ...]]]
    """Which of the batched lists asked about so far hold an item, by the positions that tell the lists of one path apart:
    the files of an input ask about the same lists, which are gone through once."""


# The field of a file input that holds its reference, named by an `input.invalid` refusal of a blank or malformed one.
_URL_FIELD = "url"

# The stem of an uploaded input whose name says nothing a file name can, where the storage lists it under a name.
_INPUT_ASSET_FALLBACK_STEM = "input"

# The field of a file input that declares its media type, named by the refusal of a declaration that is not one media type.
_MIME_TYPE_FIELD = "mime_type"


def _refused_file_input(*, path: FileInputPath, field_suffix: str | None = None) -> dict[str, str]:
    """How a refusal of a file input names it, by `InputShapingError`'s convention, as the error's keyword arguments.

    `input_name` is the root input, the first segment of the path, and `field` the dotted path inside it down to what
    is refused, the root included: `documents[1]` for a file a list holds, `case.attachments[0]` for one a structure
    holds, and with `field_suffix` the member at fault, such as `photo.url` for an image input's url.
    """
    field = format_file_value_path(path)
    if field_suffix is not None:
        field = f"{field}.{field_suffix}"
    return {"input_name": str(path[0]), "field": field}


class FileInputUnreadableReason(StrEnum):
    """Why a file input could not be read, the `reason` of `input.file_unreadable`."""

    # A data URL whose payload does not decode as base64.
    INVALID_BASE64 = "invalid_base64"
    # A `data:` URL that is not a base64 data URL, or whose header declares a type that is not one media type.
    INVALID_DATA_URL = "invalid_data_url"
    # A file input whose `mime_type` field is not one media type.
    INVALID_MEDIA_TYPE = "invalid_media_type"
    # A local path the runner cannot open: it does not exist, is a directory, or is not readable.
    PATH_UNREADABLE = "path_unreadable"


def _file_type_of(*, content: FileContent) -> str:
    """The kind of file an input was read as, the `file_type` of `input.file_unreadable`: an image, a document or an audio."""
    return _file_input_kind_of(content=content)


def _file_input_kind_of(*, content: FileContent) -> FileInputKind:
    """Which content class holds a file input."""
    match content:
        case ImageContent():
            return FileInputKind.IMAGE
        case DocumentContent():
            return FileInputKind.DOCUMENT
        case AudioContent():
            return FileInputKind.AUDIO


async def prepare_file_inputs(
    working_memory: WorkingMemory,
    *,
    storage_scope: str,
    read_scope: str | None,
    is_relocation_enabled: bool,
    is_dry_run: bool = False,
    file_format_sites: Mapping[str, FileFormatSites] | None = None,
    file_format_receivers: Mapping[str, Sequence[FileFormatReceiver]] | None = None,
) -> WorkingMemory:
    """Establish the format of every file input, check it against its site's file formats when read, and relocate it to
    storage when configured.

    Visits every ImageContent, DocumentContent and AudioContent in the working memory, including the items of a
    list and the fields of a structured content, recursively, and every TextContent, HtmlContent and
    JSONContent (`_prepare_stored_value_content`). The images inside a
    TextAndImagesContent are not reached, and keep their url, public_url and mime_type as given.
    File inputs are prepared concurrently, at most `MAX_CONCURRENT_FILE_IDENTIFICATIONS` at a time.
    See `_prepare_url_content` for what happens to each form of url.

    Args:
        working_memory: The working memory to prepare. Its stuffs are updated in place.
        storage_scope: The run's opaque storage prefix. Relocated bytes land under
            `{storage_scope}/assets/`, inside the run's own namespace.
        read_scope: The run's read scope. On a scoped run every url is authorized before it is
            read or linked: a local path is refused instead of being read, uploaded or kept for a
            later reader, and a storage reference outside the scope is refused instead of being
            read or signed, since a signed link is a read. The refusal names the input. ``None``
            for an unscoped run. See :mod:`pipelex.tools.uri.uri_read_scope`.
        is_relocation_enabled: Whether data URLs and local files are stored and every input gets a
            `public_url`, and whether a text, HTML or JSON input past the inline threshold is stored.
            Identification, and the authorization of a text input given as a URL, run either way.
        is_dry_run: Whether the run is a dry run, which stores no text, HTML or JSON input whatever its size.
        file_format_sites: The file-format sites of each input slot, by slot name. A file whose bytes are read here, a data
            URL, a local file or a stored one, is checked against its site's effective file formats once read, on the
            type the read decides (`deciding_media_type`). A file given by an http(s) URL is not read here, so it is not
            checked here: nothing refuses it on its declared type alone (spec: mthds-format.md, "File Formats").
        file_format_receivers: The slots of the steps certain to run that receive each input's value, or a part of it,
            and state file formats, by input name (`pipelex.pipeline.file_input_consumers.walk_file_inputs`). A file read
            here is checked against each of them too, on the same deciding type, so a file a later step's slot refuses
            fails before the run rather than at that step.

    Returns:
        The same WorkingMemory instance, its file inputs stamped with their `mime_type`. `prepare_run_file_inputs` returns
        it beside the record of what this preparation read of each file.

    Raises:
        PipelineInputUrlMissingError: An input's url is blank, a text input's included.
        PipelineInputNotAnImageError: An Image input's bytes identify something other than an image.
        PipelineInputNotAnAudioError: An Audio input's bytes identify something other than a recording.
        PipelineInputUrlInvalidError: An http(s) url does not parse as one (when relocating).
        PipelineInputContentError: A data URL is not a base64 one, declares a type that is not one
            media type, or is not valid base64, a file input's `mime_type` is not one media type, a
            local path cannot be read for an upload, or a storage reference names no stored file or
            is refused as a key.
        UriReadRefusedError: An input's url is a local path, or a storage reference outside the
            read scope, on a run with a read scope.
        PipelineInputFileFormatError: A file read here is in none of its site's file formats, or of a type still unknown
            once read.
    """
    prepared = await prepare_run_file_inputs(
        working_memory=working_memory,
        storage_scope=storage_scope,
        read_scope=read_scope,
        is_relocation_enabled=is_relocation_enabled,
        is_dry_run=is_dry_run,
        file_format_sites=file_format_sites,
        file_format_receivers=file_format_receivers,
    )
    return prepared.working_memory


class PreparedFileInputs(NamedTuple):
    """The run's inputs once prepared, and what the preparation read of each file the caller gave."""

    working_memory: WorkingMemory
    entry_file_reads: list[EntryFileRead]
    """One record per distinct file URL as the run carries it from now on, with the type its read decided, for the run's
    metadata (`RunMetadata.entry_file_reads`)."""


async def prepare_run_file_inputs(
    *,
    working_memory: WorkingMemory,
    storage_scope: str,
    read_scope: str | None,
    is_relocation_enabled: bool,
    is_dry_run: bool = False,
    file_format_sites: Mapping[str, FileFormatSites] | None = None,
    file_format_receivers: Mapping[str, Sequence[FileFormatReceiver]] | None = None,
) -> PreparedFileInputs:
    """Prepare the run's inputs as `prepare_file_inputs` does, and record what was read of each file the caller gave.

    Each file is recorded by its URL as the run carries it once prepared, a relocated file by its storage URI, with the
    type the read of its bytes decided, or as unread: an http(s) address, or a local file that could not be read. A later
    judgment of the same URL reuses that type, so the run judges a file the same way whether or not it was relocated, and
    a file a step refuses that is not recorded was produced by a step.
    """
    context = _PreparationContext(
        storage=get_storage_provider(),
        storage_scope=storage_scope,
        read_scope=read_scope,
        is_relocation_enabled=is_relocation_enabled,
        is_dry_run=is_dry_run,
        semaphore=asyncio.Semaphore(MAX_CONCURRENT_FILE_IDENTIFICATIONS),
        file_format_sites=file_format_sites or {},
        file_format_receivers=file_format_receivers or {},
        entry_contents={input_name: stuff.content for input_name, stuff in working_memory.root.items()},
        deciding_media_types={},
        batched_lists_holding_items={},
    )
    named_stuffs = list(working_memory.root.items())
    results = await _gather_cancelling(
        coroutines=[_prepare_value(value=stuff.content, path=(input_name,), context=context) for input_name, stuff in named_stuffs]
    )
    for (_input_name, stuff), (prepared_content, changed) in zip(named_stuffs, results, strict=True):
        if changed:
            stuff.content = prepared_content
    entry_file_reads: dict[str, EntryFileRead] = {}
    for path, file_content in _iter_file_contents(working_memory=working_memory):
        url_digest = entry_file_url_digest(url=file_content.url)
        if url_digest in entry_file_reads:
            # The same file given twice: the first read decides, as it would for a step receiving either.
            continue
        is_read = path in context.deciding_media_types
        entry_file_reads[url_digest] = EntryFileRead(
            url_digest=url_digest, is_read=is_read, media_type=context.deciding_media_types.get(path) if is_read else None
        )
    return PreparedFileInputs(working_memory=working_memory, entry_file_reads=list(entry_file_reads.values()))


def collect_file_inputs(working_memory: WorkingMemory) -> list[IdentifiedFileInput]:
    """Every file input of the working memory, with its path and the `mime_type` it carries.

    Pure: it reads what `prepare_file_inputs` stamped and does no IO. The walk is the same, so the
    images inside a TextAndImagesContent are not reached either.
    """
    return [
        IdentifiedFileInput(
            path=path,
            kind=_file_input_kind_of(content=content),
            uri_kind=resolve_uri(content.url).kind,
            mime_type=content.mime_type,
            file_name=content.filename,
        )
        for path, content in _iter_file_contents(working_memory=working_memory)
    ]


def _receiver_reaches_file(*, receiver: FileFormatReceiver, file_input_path: FileInputPath, context: _PreparationContext) -> bool:
    """Whether the receiver's step is certain to run with this file: it is in no batch, or every list its batches iterate
    over holds an item along the file's own path.

    Over an empty list no branch runs, so a file the branches share reaches none of them and is not judged against their
    slots; a list the setup cannot follow may be empty, so its branches are not judged either. A list nested in an outer
    batch's item is the one of the item holding the file: a file of `cases[1]` reaches a step batched over
    `cases[].files` only when `cases[1].files` holds an item, whatever the other cases hold.
    """
    for list_path in receiver.batched_lists:
        list_key = _batched_list_key(list_path=list_path, receiver=receiver, file_input_path=file_input_path)
        if list_key is None or not _batched_list_holds_an_item(list_key=list_key, context=context):
            return False
    return True


def _batched_list_key(*, list_path: tuple[str, ...], receiver: FileFormatReceiver, file_input_path: FileInputPath) -> _BatchedListKey | None:
    """Which list a batch iterates over, for the branch that receives the file at `file_input_path`; `None` when it cannot be told.

    The list's path and the receiver's consumed path share the item segments of the batches enclosing both, so where they
    agree, an item segment the consumed path holds stands for the item the file sits in, and the list is the one below
    that item, at the file's own position. Past where they part, an item segment stands for any item. Where two enclosing
    batches iterate over the same list, which of them an item segment stands for cannot be told, and the step is left to
    judge its slot when it runs.
    """
    if list_path == UNTRACKED_LIST:
        return None
    item_positions: list[int | None] = []
    for index_segment, (list_segment, consumed_segment) in enumerate(zip(list_path, receiver.consumed_path, strict=False)):
        if list_segment != consumed_segment:
            break
        if index_segment == 0 or list_segment != FILE_LIST_ITEM_SEGMENT:
            continue
        nb_batches_over_it = receiver.batched_lists.count(list_path[:index_segment])
        if nb_batches_over_it > 1:
            return None
        file_segment = file_input_path[index_segment]
        item_positions.append(file_segment if nb_batches_over_it == 1 and isinstance(file_segment, int) else None)
    return _BatchedListKey(list_path=list_path, item_positions=tuple(item_positions))


def _batched_list_holds_an_item(*, list_key: _BatchedListKey, context: _PreparationContext) -> bool:
    """Whether the list holds an item. An item segment whose position is not known stands for any item: the list holds an item
    when any of those lists does. A gap is no item: the step batched over it is skipped, or runs without it
    and then judges its slots itself.
    """
    item_positions = list_key.item_positions
    shared_positions: list[int] = []
    for position in item_positions:
        if position is None:
            break
        shared_positions.append(position)
    later_positions = item_positions[len(shared_positions) :]
    lists_key = _BatchedListsKey(
        list_path=list_key.list_path,
        shared_positions=tuple(shared_positions),
        is_told_apart=tuple(position is not None for position in later_positions),
    )
    lists_holding_items = context.batched_lists_holding_items.get(lists_key)
    if lists_holding_items is None:
        lists_holding_items = _batched_lists_holding_items(lists_key=lists_key, entry_contents=context.entry_contents)
        context.batched_lists_holding_items[lists_key] = lists_holding_items
    return tuple(position for position in later_positions if position is not None) in lists_holding_items


def _batched_lists_holding_items(*, lists_key: _BatchedListsKey, entry_contents: Mapping[str, Any]) -> frozenset[tuple[int, ...]]:
    """The lists of a path that hold an item, each by the positions that tell it apart, all found by going through them once."""
    input_name, *segments = lists_key.list_path
    root_value = entry_contents.get(input_name)
    if root_value is None:
        return frozenset()
    shared_positions = iter(lists_key.shared_positions)
    is_told_apart = iter(lists_key.is_told_apart)
    # Each value reached, with the positions that tell it apart.
    values: list[tuple[tuple[int, ...], Any]] = [((), root_value)]
    for segment in segments:
        next_values: list[tuple[tuple[int, ...], Any]] = []
        if segment == FILE_LIST_ITEM_SEGMENT:
            shared_position = next(shared_positions, None)
            is_position_told = shared_position is None and next(is_told_apart, False)
            for positions, value in values:
                items = _list_items(value=value) or []
                if shared_position is None:
                    next_values.extend(((*positions, index) if is_position_told else positions, item) for index, item in enumerate(items))
                elif shared_position < len(items):
                    next_values.append((positions, items[shared_position]))
        else:
            for positions, value in values:
                if isinstance(value, StructuredContent):
                    field_value = getattr(value, segment, None)
                    if field_value is not None:
                        next_values.append((positions, field_value))
        values = next_values
    return frozenset(positions for positions, value in values if any(not isinstance(item, GapContent) for item in _list_items(value=value) or []))


def _list_items(*, value: Any) -> list[Any] | None:
    """The items of a list value, `None` for a value that is not a list."""
    if isinstance(value, ListContent):
        return cast("list[Any]", value.items)  # pyright: ignore[reportUnknownMemberType]
    if isinstance(value, list):
        return cast("list[Any]", value)
    return None


def holds_file_inputs(working_memory: WorkingMemory) -> bool:
    """Whether the working memory holds a file input that `collect_file_inputs` would return.

    Pure, and reads nothing it stamped: it answers before `prepare_file_inputs` has run as after, since preparing a file
    input never adds or removes one, so run setup can do the work a file input calls for before anything is stored.
    """
    return next(_iter_file_contents(working_memory=working_memory), None) is not None


def _iter_file_contents(*, working_memory: WorkingMemory) -> Iterator[tuple[FileInputPath, FileContent]]:
    for input_name, stuff in working_memory.root.items():
        yield from iter_file_contents(value=stuff.content, path=(input_name,))


async def _gather_cancelling(*, coroutines: Sequence[Coroutine[Any, Any, _ResultT]]) -> list[_ResultT]:
    """Run the coroutines concurrently and return their results in order.

    On the first failure the others are cancelled and awaited before the failure propagates, as
    itself and not wrapped in a group, so a caller's error mapping sees the input error it raised.
    """
    tasks = [asyncio.ensure_future(coroutine) for coroutine in coroutines]
    try:
        return list(await asyncio.gather(*tasks))
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


async def _prepare_value(*, value: Any, path: FileInputPath, context: _PreparationContext) -> tuple[Any, bool]:
    """Recursively prepare a value, returning the prepared value and whether it changed."""
    if isinstance(value, FILE_CONTENT_CLASSES):
        prepared = await _prepare_url_content(content=value, path=path, context=context)
        return prepared, prepared is not value

    if isinstance(value, StoredValueContent):
        prepared_value = await _prepare_stored_value_content(content=value, path=path, context=context)
        return prepared_value, prepared_value is not value

    if isinstance(value, StructuredContent):
        return await _prepare_structured_content(structured_content=value, path=path, context=context)

    if isinstance(value, ListContent):
        return await _prepare_list_content(
            list_content=value,  # pyright: ignore[reportUnknownArgumentType]
            path=path,
            context=context,
        )

    # Plain lists, which might contain ImageContent, DocumentContent, AudioContent, or StructuredContent
    if isinstance(value, list):
        return await _prepare_list(
            items=value,  # pyright: ignore[reportUnknownArgumentType]
            path=path,
            context=context,
        )

    # Other types don't need preparation
    return value, False


async def _prepare_structured_content(
    *,
    structured_content: StructuredContent,
    path: FileInputPath,
    context: _PreparationContext,
) -> tuple[StructuredContent, bool]:
    """Prepare a StructuredContent by preparing all its fields."""
    fields = list(structured_content)
    results = await _gather_cancelling(
        coroutines=[_prepare_value(value=field_value, path=(*path, field_name), context=context) for field_name, field_value in fields]
    )
    updates: dict[str, Any] = {}
    for (field_name, _field_value), (prepared_value, changed) in zip(fields, results, strict=True):
        if changed:
            updates[field_name] = prepared_value

    if not updates:
        return structured_content, False

    # model_copy with update preserves all other fields
    return structured_content.model_copy(update=updates), True


async def _prepare_list_content(
    *,
    list_content: ListContent[Any],
    path: FileInputPath,
    context: _PreparationContext,
) -> tuple[ListContent[Any], bool]:
    """Prepare a ListContent by preparing all its items."""
    raw_items = list_content.items  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]
    if not raw_items:
        return list_content, False

    prepared_items, has_changes = await _prepare_list(items=raw_items, path=path, context=context)  # pyright: ignore[reportUnknownArgumentType]

    if not has_changes:
        return list_content, False

    if any(isinstance(item, GapContent) for item in prepared_items):
        # The parametrized classes below hold files alone, and a gap is none.
        return ListContent(items=prepared_items), True

    # Check the type of the first item to determine the ListContent type
    first_item = prepared_items[0]
    if isinstance(first_item, ImageContent):
        return ListContent[ImageContent](items=cast("list[ImageContent]", prepared_items)), True
    if isinstance(first_item, DocumentContent):
        return ListContent[DocumentContent](items=cast("list[DocumentContent]", prepared_items)), True
    if isinstance(first_item, AudioContent):
        return ListContent[AudioContent](items=cast("list[AudioContent]", prepared_items)), True

    # For other types (e.g., StructuredContent subclasses), use generic ListContent
    return ListContent(items=prepared_items), True


async def _prepare_list(
    *,
    items: list[Any],
    path: FileInputPath,
    context: _PreparationContext,
) -> tuple[list[Any], bool]:
    """Prepare a list by preparing all its items, each at its index."""
    results = await _gather_cancelling(
        coroutines=[_prepare_value(value=item, path=(*path, item_index), context=context) for item_index, item in enumerate(items)]
    )
    prepared_items = [prepared_item for prepared_item, _changed in results]
    has_changes = any(changed for _prepared_item, changed in results)
    return prepared_items, has_changes


async def _prepare_url_content(
    *,
    content: FileContent,
    path: FileInputPath,
    context: _PreparationContext,
) -> FileContent:
    """Identify one ImageContent, DocumentContent or AudioContent, and relocate it when configured.

    Every form comes out with its `mime_type` established, and, when relocating, with a
    `public_url` a template can render:

    - A `data:` URL is decoded and identified from its bytes. Only a base64 one is read, its header
      ending at its first comma (`pipelex.tools.uri.data_url`). When relocating, it is stored, its
      url becomes the storage reference, signed as its `public_url`.
    - A local path is identified from its bytes. When relocating with local uploads enabled, it is
      stored the same way; otherwise it is kept, and identified from a head read of the file.
    - A `pipelex-storage://` reference is identified from a head read of the stored object. When
      relocating, it is signed as its `public_url`, replacing any link it carried, which may have
      expired; a provider that cannot link one leaves the carried link.
    - An `http(s)` URL is never fetched and keeps its declared type. When relocating, its syntax is
      checked and it becomes its own `public_url` unless the input names one.

    Every type a caller declares, the data URL's header and the content's `mime_type` field, is
    reduced to its bare `type/subtype` before anything identifies, stores or links the file
    (`declared_media_type`), and a declaration that is not one media type is refused.

    Raises:
        PipelineInputUrlMissingError: If the url is blank.
        PipelineInputNotAnImageError: If the content is an ImageContent and its bytes identify
            something other than an image. It is raised before anything is relocated.
        PipelineInputUrlInvalidError: If an http(s) url does not parse as one (when relocating).
        PipelineInputContentError: If a data URL is not a base64 one, declares a type that is not
            one media type, or is not valid base64, the content's `mime_type` is not one media
            type, a local path cannot be read for an upload, or a pipelex-storage:// reference
            names no stored file or is refused by the storage provider as a key.
        UriReadRefusedError: If the url is a local path, or a storage reference outside the
            read scope, on a run with a read scope.
    """
    display_path = format_file_value_path(path)
    if not content.url.strip():
        msg = f"{type(content).__name__} input has a blank url — provide https://, data:, pipelex-storage://, or a local file path."
        raise PipelineInputUrlMissingError(msg, **_refused_file_input(path=path, field_suffix=_URL_FIELD))

    # Both declared sources are reduced before anything reads, stores or links the file, a data URL's
    # form included: such a URL is refused as what it is, whatever the run's read scope.
    given_mime_type = content.mime_type
    content = _with_declared_mime_type(content=content, path=path)
    # The type as the caller declared it, before an audio codec's name is read as its container's: under the standard a
    # declared `audio/opus` names no format, so the file-format check reads the declaration as written.
    caller_mime_type = declared_media_type(media_type=given_mime_type)
    data_url_media_type: str | None = None
    if is_data_url(uri=content.url):
        data_url_media_type = _declared_data_url_media_type(content=content, path=path)

    # Before anything reads or links the url. A signed link is a read by whoever holds it, so a
    # foreign storage reference is refused here rather than read or signed; a local path is refused
    # rather than read, uploaded, or kept for the prompt preparation to read later.
    authorize_uri_read(
        uri=content.url, read_scope=context.read_scope, position=f"the file given for input '{display_path}'", **_refused_file_input(path=path)
    )

    resolved_uri = resolve_uri(content.url)
    async with context.semaphore:
        match resolved_uri:
            case ResolvedHttpUrl():
                return _prepare_http_url(content=content, resolved_uri=resolved_uri, path=path, context=context)
            case ResolvedPipelexStorage():
                return await _prepare_storage_reference(
                    content=content, resolved_uri=resolved_uri, caller_mime_type=caller_mime_type, path=path, context=context
                )
            case ResolvedBase64DataUrl():
                return await _prepare_data_url(
                    content=content,
                    resolved_uri=resolved_uri,
                    data_url_media_type=data_url_media_type,
                    caller_mime_type=caller_mime_type,
                    path=path,
                    context=context,
                )
            case ResolvedLocalPath():
                return await _prepare_local_path(
                    content=content, resolved_uri=resolved_uri, caller_mime_type=caller_mime_type, path=path, context=context
                )


async def _prepare_stored_value_content(*, content: StoredValueContent, path: FileInputPath, context: _PreparationContext) -> StoredValueContent:
    """Prepare one `Text`, `Markdown`, `Html` or `JSON` input: authorize the URL a caller gave, or store a large inline value.

    A caller may give such a value as its `url` rather than inline. The URL is authorized here, as a file input's is,
    so a storage key outside the run's read scope, or a local path on a scoped run, is refused naming the input before
    the run starts; the value itself is loaded later, where a step reads it. An inline value past the inline threshold is
    stored under `{storage_scope}/assets/` when the run relocates its inputs, and a copy of the content becomes its
    reference, with the value kept loaded. The caller's own content is never changed: a library caller passing one
    content to several runs keeps reading its value, and each run stores it under its own scope.

    A `data:` URL is checked here too, since the run reads it later: one that is not a base64 data URL, the only form the
    runtime reads, is refused naming the input's `url`, whatever the run's read scope.

    Returns:
        The content the run reads: the caller's own when nothing was stored, else the stored copy.

    Raises:
        PipelineInputUrlMissingError: The URL the caller gave is blank.
        PipelineInputContentError: The URL is a `data:` URL that is not a base64 one.
        UriReadRefusedError: The URL is a local path, or a storage reference outside the read scope, on a run with a
            read scope.
    """
    if content.url is not None:
        if not content.url.strip():
            msg = f"{type(content).__name__} input has a blank url — provide its value inline, or a https://, data: or pipelex-storage:// URL."
            raise PipelineInputUrlMissingError(msg, **_refused_file_input(path=path, field_suffix=_URL_FIELD))
        if is_data_url(uri=content.url):
            _check_stored_value_data_url(content=content, path=path)
        authorize_uri_read(
            uri=content.url,
            read_scope=context.read_scope,
            position=f"the value given for input '{format_file_value_path(path)}'",
            **_refused_file_input(path=path),
        )
        return content
    if not context.is_relocation_enabled or context.is_dry_run:
        return content
    stored_copy = content.model_copy()
    async with context.semaphore:
        is_stored = await store_value_if_large(
            stored_copy, storage_provider=context.storage, storage_scope=context.storage_scope, leaf=INPUT_ASSETS_LEAF
        )
    return stored_copy if is_stored else content


def _check_stored_value_data_url(*, content: StoredValueContent, path: FileInputPath) -> None:
    """Refuse a stored value's `data:` URL unless it is a base64 data URL, the only form the runtime reads.

    Raises:
        PipelineInputContentError: The URL is not a base64 data URL, naming the input's `url`.
    """
    if content.url is None:
        return
    try:
        parse_base64_data_url(uri=content.url)
    except DataUrlError as exc:
        msg = (
            f"{type(content).__name__} input '{format_file_value_path(path)}': the data URL is not one this runtime reads ({exc}). "
            f"Give it as {ACCEPTED_DATA_URL_FORM}, or give the value inline."
        )
        file_type = JSON_FILE_TYPE if isinstance(content, JSONContent) else STORED_TEXT_FILE_TYPE
        raise _refused_declaration(
            file_type=file_type, path=path, field=_URL_FIELD, reason=FileInputUnreadableReason.INVALID_DATA_URL, msg=msg
        ) from exc


def _prepare_http_url(*, content: FileContent, resolved_uri: ResolvedHttpUrl, path: FileInputPath, context: _PreparationContext) -> FileContent:
    # Never fetched: setup makes no outbound request to a host the caller chose. The operator that
    # consumes the input fetches it and reports a real failure. Its format is only what the caller
    # declared: the checks compare a declared type, and leave a URL that declares none to the provider.
    if not context.is_relocation_enabled:
        return content
    # Syntax only, no network: the operator's fetch is the one honest test of a remote resource.
    try:
        validate_http_url_syntax(url=resolved_uri.url)
    except ValueError as exc:
        msg = f"{type(content).__name__} input: {exc}"
        raise PipelineInputUrlInvalidError(msg, **_refused_file_input(path=path, field_suffix=_URL_FIELD)) from exc
    if content.public_url is not None:
        return content
    return content.model_copy(update={"public_url": content.url})


async def _prepare_storage_reference(
    *,
    content: FileContent,
    resolved_uri: ResolvedPipelexStorage,
    caller_mime_type: str | None,
    path: FileInputPath,
    context: _PreparationContext,
) -> FileContent:
    display_path = format_file_value_path(path)
    try:
        stored_head = await context.storage.load_head_with_metadata(uri=resolved_uri.storage_uri, nb_bytes=FILE_HEAD_NB_BYTES)
    except StorageFileNotFoundError as exc:
        msg = f"{type(content).__name__} input '{display_path}': the storage reference '{content.url}' names no stored file"
        raise PipelineInputContentError(msg, **_refused_file_input(path=path)).with_error_code(CoreCode.INPUT_REFERENCE_NOT_FOUND) from exc
    except StorageInvalidUriError as exc:
        msg = f"{type(content).__name__} input '{display_path}': the storage reference '{content.url}' cannot be read ({exc})"
        raise PipelineInputContentError(msg) from exc
    head = stored_head.data
    updates: dict[str, Any] = {}
    stored_file_name = file_name_of(content=content)
    mime_type = _identify_file_input(
        content=content,
        head=head,
        declared_mime_type=content.mime_type,
        file_name=stored_file_name,
        path=path,
    )
    # The type the provider recorded for the object is what whoever stored it declared, so it ranks as a declaration,
    # after the value's own and below the bytes (`deciding_media_type`).
    _ensure_read_file_in_site_formats(
        content=content,
        head=head,
        read_media_type=None,
        recorded_media_type=reported_media_type(media_type=stored_head.mime_type),
        caller_mime_type=caller_mime_type,
        file_name=stored_file_name,
        path=path,
        context=context,
    )
    if mime_type != content.mime_type:
        updates["mime_type"] = mime_type

    if context.is_relocation_enabled:
        # The reference is the durable fact and the link a derivative with an expiry, so the link is
        # always signed afresh: an input carrying both is usually a previous run's output passed back in.
        try:
            public_url = await context.storage.public_url(uri=resolved_uri.storage_uri)
        except StorageInvalidUriError as exc:
            msg = f"{type(content).__name__} input: the storage reference '{content.url}' cannot be linked ({exc})"
            raise PipelineInputContentError(msg) from exc
        if public_url is not None:
            updates["public_url"] = public_url

    if not updates:
        return content
    return content.model_copy(update=updates)


def _refused_declaration(
    *, file_type: str, path: FileInputPath, field: str, reason: FileInputUnreadableReason, msg: str
) -> PipelineInputContentError:
    """The refusal of a file input whose declaration is not one this runtime reads, naming the field at fault.

    `input.file_unreadable`, as a data URL that is not valid base64 is. The message is the operator's and never quotes
    the declaration, which is the caller's content.
    """
    return (
        PipelineInputContentError(msg, **_refused_file_input(path=path, field_suffix=field))
        .with_error_code(CoreCode.INPUT_FILE_UNREADABLE)
        .with_params(file_type=file_type, reason=reason)
    )


def _with_declared_mime_type(*, content: FileContent, path: FileInputPath) -> FileContent:
    """The content with its `mime_type` field reduced to its bare type, or the content itself when that changes nothing.

    Raises:
        PipelineInputContentError: The field is not one media type, naming the input's `mime_type`.
    """
    try:
        mime_type = declared_media_type(media_type=content.mime_type)
    except DeclaredMediaTypeError as exc:
        msg = (
            f"{type(content).__name__} input '{format_file_value_path(path)}': its mime_type is not one media type ({exc}). "
            "Give it as <type>/<subtype>, optionally followed by ;parameters."
        )
        raise _refused_declaration(
            file_type=_file_type_of(content=content), path=path, field=_MIME_TYPE_FIELD, reason=FileInputUnreadableReason.INVALID_MEDIA_TYPE, msg=msg
        ) from exc
    if mime_type is not None and isinstance(content, AudioContent):
        # An http(s) recording is never fetched, so the type its caller declared is the one its checks compare.
        mime_type = canonical_audio_mime_type(mime_type=mime_type)
    if mime_type == content.mime_type:
        return content
    return content.model_copy(update={"mime_type": mime_type})


def _declared_data_url_media_type(*, content: FileContent, path: FileInputPath) -> str | None:
    """The bare type a `data:` input's header declares, `None` when it declares none.

    Raises:
        PipelineInputContentError: The URL is not a base64 data URL, or its header declares a type that is not one media
            type, naming the input's `url`.
    """
    try:
        return declared_media_type(media_type=parse_base64_data_url(uri=content.url).media_type)
    except (DataUrlError, DeclaredMediaTypeError) as exc:
        msg = (
            f"{type(content).__name__} input '{format_file_value_path(path)}': the data URL is not one this runtime reads ({exc}). "
            f"Give it as {ACCEPTED_DATA_URL_FORM}."
        )
        raise _refused_declaration(
            file_type=_file_type_of(content=content), path=path, field=_URL_FIELD, reason=FileInputUnreadableReason.INVALID_DATA_URL, msg=msg
        ) from exc


async def _prepare_data_url(
    *,
    content: FileContent,
    resolved_uri: ResolvedBase64DataUrl,
    data_url_media_type: str | None,
    caller_mime_type: str | None,
    path: FileInputPath,
    context: _PreparationContext,
) -> FileContent:
    # Lenient on purpose, as it always was: characters outside the alphabet, such as the line breaks
    # of wrapped base64, are skipped. Only a payload that cannot decode at all is refused.
    # Bad padding raises a `binascii.Error`, and a character outside ASCII a plain `ValueError`, of which the first is a
    # kind. Neither message quotes the payload.
    try:
        raw_bytes = base64.b64decode(resolved_uri.base64_data)
    except ValueError as exc:
        msg = f"{type(content).__name__} input '{format_file_value_path(path)}': the data URL does not hold valid base64 ({exc})"
        raise (
            PipelineInputContentError(msg, **_refused_file_input(path=path))
            .with_error_code(CoreCode.INPUT_FILE_UNREADABLE)
            .with_params(file_type=_file_type_of(content=content), reason=FileInputUnreadableReason.INVALID_BASE64)
        ) from exc
    mime_type = _identify_file_input(
        content=content,
        head=raw_bytes[:FILE_HEAD_NB_BYTES],
        # The header's bare type, else the content's field, both already reduced (`_prepare_url_content`). A header that
        # says only "bytes", `application/octet-stream`, declares nothing, so the caller's declaration stands: a CSV
        # given as `data:application/octet-stream` with `text/csv` declared stays a CSV.
        declared_mime_type=content.mime_type if is_unknown_media_type(media_type=data_url_media_type) else data_url_media_type,
        file_name=content.filename,
        path=path,
    )
    # The type a data URL's header names is the one its read reports, which decides before what the bytes look like.
    _ensure_read_file_in_site_formats(
        content=content,
        head=raw_bytes[:FILE_HEAD_NB_BYTES],
        read_media_type=data_url_media_type,
        caller_mime_type=caller_mime_type,
        file_name=content.filename,
        path=path,
        context=context,
    )

    if not context.is_relocation_enabled:
        if mime_type == content.mime_type:
            return content
        return content.model_copy(update={"mime_type": mime_type})

    # `{scope}/assets/`, NOT the old flat `normalized/`. That top-level
    # prefix was shared by every run of every tenant: the bytes of an input
    # someone pasted as a data: URL landed beside everyone else's, keyed
    # only by a random id. Under the run's own scope they are inside the
    # tenant's namespace and go away with the run.
    extension = _storage_key_extension(raw_bytes=raw_bytes, mime_type=mime_type, fallback_suffix=None)
    key = _input_asset_key(context=context, file_name=content.filename, extension=extension)
    storage_uri = await context.storage.store(data=raw_bytes, key=key, content_type=mime_type)
    public_url = await context.storage.public_url(uri=storage_uri)

    # model_copy preserves all type-specific fields
    return content.model_copy(
        update={
            "url": storage_uri,
            "public_url": public_url,
            "mime_type": mime_type,
        }
    )


def _input_asset_key(*, context: _PreparationContext, file_name: str | None, extension: str) -> str:
    """The key an input's bytes are uploaded under, in the `assets/` leaf of the run's storage scope.

    Its last segment is random, so no input takes another's key. A storage that chooses its addresses reads only a name
    there, which its owner then sees listed: it is given the file's own, which also lets the same file sent again be
    recognized as the one it holds.
    """
    asset_name = f"{shortuuid.uuid()}.{extension}"
    if context.storage.chooses_addresses:
        asset_name = path_safe_file_name(name=file_name or "", fallback=_INPUT_ASSET_FALLBACK_STEM, extension=extension)
    return f"{context.storage_scope}/{INPUT_ASSETS_LEAF}/{asset_name}"


async def _prepare_local_path(
    *,
    content: FileContent,
    resolved_uri: ResolvedLocalPath,
    caller_mime_type: str | None,
    path: FileInputPath,
    context: _PreparationContext,
) -> FileContent:
    local_path = Path(resolved_uri.path)
    if not (context.is_relocation_enabled and get_config().runtime.storage.is_upload_local_content_enabled):
        # Kept for its consumer to read. A path that cannot be read here is left unidentified: whoever
        # reads it later reports that failure, as it did before identification existed. A file a site with formats
        # judges is refused now, as a step refuses a file it cannot read: it could not be judged.
        try:
            head = await _load_local_head(local_path)
        except (OSError, ValueError) as exc:
            _ensure_unread_file_judged_by_no_site(content=content, path=path, context=context, exc=exc)
            return content
        mime_type = _identify_file_input(
            content=content, head=head, declared_mime_type=content.mime_type, file_name=file_name_of(content=content), path=path
        )
        _ensure_read_file_in_site_formats(
            content=content,
            head=head,
            read_media_type=None,
            caller_mime_type=caller_mime_type,
            file_name=file_name_of(content=content),
            path=path,
            context=context,
        )
        if mime_type == content.mime_type:
            return content
        return content.model_copy(update={"mime_type": mime_type})

    # Read the local file, identify it, upload it to storage. OSError covers
    # the caller-controllable failure surface (FileNotFoundError,
    # IsADirectoryError, PermissionError, name-too-long, not a regular file,
    # ...) and ValueError the one left, a NUL byte in the path — all of them
    # mean the supplied path is unusable, an INPUT fault. A file past
    # `max_fetch_bytes` is refused as every reader of the stored copy would.
    try:
        raw_bytes = await load_bytes_from_any_uri(resolved_uri.original, max_bytes=fetch_max_bytes(), input_name=str(path[0]))
    except (OSError, ValueError) as exc:
        msg = f"Input file cannot be read: '{resolved_uri.path}' ({type(exc).__name__})"
        raise (
            PipelineInputContentError(msg, **_refused_file_input(path=path))
            .with_error_code(CoreCode.INPUT_FILE_UNREADABLE)
            .with_params(file_type=_file_type_of(content=content), reason=FileInputUnreadableReason.PATH_UNREADABLE)
        ) from exc
    mime_type = _identify_file_input(
        content=content,
        head=raw_bytes[:FILE_HEAD_NB_BYTES],
        declared_mime_type=content.mime_type,
        file_name=file_name_of(content=content),
        path=path,
    )
    _ensure_read_file_in_site_formats(
        content=content,
        head=raw_bytes[:FILE_HEAD_NB_BYTES],
        read_media_type=None,
        caller_mime_type=caller_mime_type,
        file_name=file_name_of(content=content),
        path=path,
        context=context,
    )
    extension = _storage_key_extension(raw_bytes=raw_bytes, mime_type=mime_type, fallback_suffix=local_path.suffix.removeprefix(".") or None)
    key = _input_asset_key(context=context, file_name=file_name_of(content=content), extension=extension)
    storage_uri = await context.storage.store(data=raw_bytes, key=key, content_type=mime_type)
    public_url = await context.storage.public_url(uri=storage_uri)

    return content.model_copy(
        update={
            "url": storage_uri,
            "public_url": public_url,
            "mime_type": mime_type,
        }
    )


def _ensure_read_file_in_site_formats(
    *,
    content: FileContent,
    head: bytes | None,
    read_media_type: str | None,
    caller_mime_type: str | None,
    file_name: str | None,
    path: FileInputPath,
    context: _PreparationContext,
    recorded_media_type: str | None = None,
) -> None:
    """Refuse a file whose bytes were read, which is in none of its site's file formats, as `input.invalid`.

    The file is judged against its entry slot's site, then against the site of each step slot certain to receive it. It is
    named by the dotted path from its input to its `mime_type`: `mime_type` when the input is the file, an item of a plural
    input included, and `contract.mime_type` for a file a structured input holds in its `contract` field, whichever slot
    refuses it. A site with no effective file formats checks nothing.

    The deciding type is recorded whether a site judges the file or not, so that a step judging it later reuses it.

    Raises:
        PipelineInputFileFormatError: The file's deciding media type is in none of a site's formats, or is unknown.
    """
    input_name = str(path[0])
    media_type = deciding_media_type(
        is_recording=isinstance(content, AudioContent),
        head=head,
        read_media_type=read_media_type,
        declared_mime_type=caller_mime_type,
        recorded_media_type=recorded_media_type,
        file_name=file_name,
    )
    context.deciding_media_types[path] = media_type
    checked_sites = _sites_judging_file(path=path, context=context)
    if not checked_sites:
        return
    mime_type_path = _mime_type_path(path=path)
    for site, pipe_code in checked_sites:
        formats = site.formats or []
        if media_type_is_in_formats(media_type=media_type, formats=formats):
            continue
        described = f"of the type '{media_type}'" if media_type is not None else "of a type its bytes and its declaration leave unknown"
        where = f"the slot of step '{pipe_code}' that receives it takes" if pipe_code is not None else "its site takes"
        msg = (
            f"{type(content).__name__} input '{format_file_value_path(path)}' is a file {described}, "
            f"in none of the formats {where}: {', '.join(formats)}"
        )
        raise PipelineInputFileFormatError(msg, input_name=input_name, field=mime_type_path)


def _ensure_unread_file_judged_by_no_site(*, content: FileContent, path: FileInputPath, context: _PreparationContext, exc: Exception) -> None:
    """Refuse a file the setup could not read when a site with formats judges it, as the step judging it would.

    Raises:
        PipelineInputFileFormatError: A site with formats judges the file, naming its `mime_type` path.
    """
    checked_sites = _sites_judging_file(path=path, context=context)
    if not checked_sites:
        return
    site, pipe_code = checked_sites[0]
    where = f"the slot of step '{pipe_code}' that receives it takes" if pipe_code is not None else "its site takes"
    msg = (
        f"{type(content).__name__} input '{format_file_value_path(path)}' is a local file that cannot be read ({type(exc).__name__}), "
        f"so it cannot be judged against the formats {where}: {', '.join(site.formats or [])}"
    )
    raise PipelineInputFileFormatError(msg, input_name=str(path[0]), field=_mime_type_path(path=path)) from exc


def _sites_judging_file(*, path: FileInputPath, context: _PreparationContext) -> list[tuple[FileFormatSite, str | None]]:
    """The sites with formats the file at `path` is judged against: its entry slot's, then each receiving step slot's whose
    step runs with it, each with the step's code, `None` for the entry slot.
    """
    input_name = str(path[0])
    checked_sites: list[tuple[FileFormatSite, str | None]] = []
    if (entry_sites := context.file_format_sites.get(input_name)) is not None:
        checked_sites.append((entry_sites.site_at(path=path[1:]), None))
    for receiver in context.file_format_receivers.get(input_name, ()):
        # Whether the slot receives the file at all is told by the paths alone, so it is asked before the lists are looked at.
        receiver_site = receiver.site_for(file_input_path=path)
        if receiver_site is None or not _receiver_reaches_file(receiver=receiver, file_input_path=path, context=context):
            continue
        checked_sites.append((receiver_site, receiver.pipe_code))
    return [(site, pipe_code) for site, pipe_code in checked_sites if site.formats is not None]


def _mime_type_path(*, path: FileInputPath) -> str:
    """The dotted path from the file's input to its `mime_type`: `mime_type`, or `contract.mime_type`."""
    return ".".join([*(segment for segment in path[1:] if isinstance(segment, str)), MIME_TYPE_SEGMENT])


def _identify_file_input(
    *, content: FileContent, head: bytes | None, declared_mime_type: str | None, file_name: str | None, path: FileInputPath
) -> str | None:
    """The MIME type that describes a file input, refusing an Image or Audio input whose bytes identify another kind of file.

    The type comes from `identify_mime_type`: the sniffed type wins, the declared one stands when the
    sniff fails, and a bare zip is narrowed by the declared type or the file's name. An Audio input's type comes from
    `identify_audio_mime_type`, which reads the audio containers `filetype` misses and names every audio format by
    its canonical name. The refusal fires
    only when the bytes were identified, so an image the sniffer cannot identify, an SVG for one, is
    left to its consumer, and so is a type the caller merely declared. A bare zip is neither an image
    nor a recording whatever it holds, so it is refused even when its precise format stays unknown.

    Raises:
        PipelineInputNotAnImageError: If the content is an ImageContent and its bytes identify a
            format other than an image.
        PipelineInputNotAnAudioError: If the content is an AudioContent and its bytes identify a
            format other than a recording, a PDF or an image for one.
    """
    if isinstance(content, AudioContent):
        # A recording is read by the audio sniffer first, and named by its format's canonical name.
        audio_mime_type = identify_audio_mime_type(head=head, declared_mime_type=declared_mime_type, file_name=file_name)
        if not head or (audio_mime_type is not None and audio_mime_type.startswith("audio/")):
            return audio_mime_type
        sniffed_audio_input = guess_file_type_from_bytes(raw_bytes=head)
        if sniffed_audio_input is None:
            # The bytes were not identified, so the type is only what the caller declared: left to the consumer.
            return audio_mime_type
        # A bare zip is not a recording whatever it holds, so it is refused even when its precise format stays unknown.
        audio_mime_type_to_describe = audio_mime_type or sniffed_audio_input.mime
        format_key = format_key_from_mime_type(mime_type=audio_mime_type_to_describe)
        if format_key is None:
            return audio_mime_type
        file_format = describe_file_format(format_key=format_key, mime_type=audio_mime_type_to_describe)
        msg = (
            f"Input '{format_file_value_path(path)}' expects a recording, but the file is {file_format}. Give an audio file such as WAV, MP3 or M4A."
        )
        raise PipelineInputNotAnAudioError(msg, **_refused_file_input(path=path)).with_params(format=format_key)
    mime_type = identify_mime_type(head=head, declared_mime_type=declared_mime_type, file_name=file_name)
    if not isinstance(content, ImageContent) or not head:
        return mime_type
    sniffed = guess_file_type_from_bytes(raw_bytes=head)
    if sniffed is None:
        return mime_type
    mime_type_to_describe = mime_type or sniffed.mime
    format_key = format_key_from_mime_type(mime_type=mime_type_to_describe)
    if format_key is None or format_key == IMAGE_FORMAT_KEY:
        return mime_type
    file_format = describe_file_format(format_key=format_key, mime_type=mime_type_to_describe)
    msg = f"Input '{format_file_value_path(path)}' expects an image, but the file is {file_format}. Give an image file such as PNG, JPEG or WebP."
    # No model reads the input yet, so the code's sentence, which names one, falls back to its title.
    raise PipelineInputNotAnImageError(msg, **_refused_file_input(path=path)).with_params(format=format_key)


async def _load_local_head(local_path: Path) -> bytes:
    """The first bytes of a local file, which is all identifying it needs."""
    return await load_binary_async(local_path, nb_bytes=FILE_HEAD_NB_BYTES)


def _storage_key_extension(*, raw_bytes: bytes, mime_type: str | None, fallback_suffix: str | None) -> str:
    """The extension a relocated file's storage key ends with.

    The sniffed extension when the bytes were identified, else the extension of the declared type,
    else the local file's own suffix when it is plainly letters and digits (`path_safe_extension`), so
    every reader of the key accepts it, the hosted platform's included, else `bin`.
    """
    sniffed = guess_file_type_from_bytes(raw_bytes=raw_bytes)
    if sniffed is not None and sniffed.mime == mime_type:
        return sniffed.extension
    if mime_type:
        extension = mime_type_to_extension(mime_type)
        if extension != UNKNOWN_FILE_TYPE:
            return extension
    return path_safe_extension(extension=fallback_suffix or "")
