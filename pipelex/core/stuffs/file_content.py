"""The content classes of the file-valued natives, `Image`, `Document` and `Audio`, stated once.

Every walk that visits a run's files, such as the input normalizer and the naming of produced files, reads this
tuple: a class missing from it would be skipped silently, so a new file native is added here and nowhere else.
"""

from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import Any, Final, TypeAlias, cast

from pydantic import BaseModel

from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.search_result_content import SearchResultContent
from pipelex.core.stuffs.stored_value_content import StoredValueContent
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.tools.uri.data_url_exceptions import DataUrlError
from pipelex.tools.uri.resolved_uri import ResolvedLocalPath, ResolvedPipelexStorage
from pipelex.tools.uri.uri_resolver import resolve_uri

FileContent = ImageContent | DocumentContent | AudioContent

FILE_CONTENT_CLASSES: Final = (ImageContent, DocumentContent, AudioContent)

FileValuePath: TypeAlias = tuple[str | int, ...]
"""Where a file sits in a value: field names and list positions, as `("case", "attachments", 0)`."""


def format_file_value_path(path: FileValuePath) -> str:
    """Render a file's path the way a caller writes it: `transcripts[2]`, `case.attachments[0]`."""
    rendered = ""
    for segment in path:
        if isinstance(segment, int):
            rendered += f"[{segment}]"
        elif rendered:
            rendered += f".{segment}"
        else:
            rendered = segment
    return rendered


def iter_file_contents(*, value: Any, path: FileValuePath) -> Iterator[tuple[FileValuePath, FileContent]]:
    """Every file a value holds, with its path: the value itself, the items of a list, and the fields of a structured
    content, recursively. The images inside a `TextAndImagesContent` are not reached.
    """
    if isinstance(value, FILE_CONTENT_CLASSES):
        yield path, value
    elif isinstance(value, StructuredContent):
        for field_name, field_value in value:
            yield from iter_file_contents(value=field_value, path=(*path, field_name))
    elif isinstance(value, ListContent):
        list_items = cast("list[Any]", value.items)  # pyright: ignore[reportUnknownMemberType]
        for item_index, item in enumerate(list_items):
            yield from iter_file_contents(value=item, path=(*path, item_index))
    elif isinstance(value, list):
        for item_index, item in enumerate(cast("list[Any]", value)):
            yield from iter_file_contents(value=item, path=(*path, item_index))


def iter_every_file_content(*, value: Any, path: FileValuePath, with_search_sources: bool = False) -> Iterator[tuple[FileValuePath, FileContent]]:
    """Every file a value holds at any depth, with its path, the images inside a `TextAndImagesContent` included.

    It is the walk of a reader that hands the files themselves over, such as the one giving a `PipeFunc`'s function the
    files of its declared inputs, where `iter_file_contents` is the walk of the checks and the preparation a run's files go
    through, which leave the images of a `TextAndImagesContent` alone. It goes through every field of every content, so
    through the pages of an extraction and the components of a `CompositeContent` too, and through plain lists and
    mappings. The sources of a `SearchResultContent` are not files but citations of web pages, so they are left out,
    unless `with_search_sources` asks for them, as a check of every address a value carries does.

    A part of the value reached twice is walked once, under the first path that reaches it.
    """
    yield from _walk_every_file_content(value=value, path=path, seen_ids=set(), with_search_sources=with_search_sources)


def _walk_every_file_content(
    *, value: Any, path: FileValuePath, seen_ids: set[int], with_search_sources: bool
) -> Iterator[tuple[FileValuePath, FileContent]]:
    if not isinstance(value, (BaseModel, list, tuple, dict)):
        return
    value_id = id(cast("object", value))
    if value_id in seen_ids:
        return
    seen_ids.add(value_id)
    if isinstance(value, FILE_CONTENT_CLASSES):
        yield path, value
    elif isinstance(value, StoredValueContent) or (isinstance(value, SearchResultContent) and not with_search_sources):
        return
    elif isinstance(value, ListContent):
        # The items sit at the list's own path, as a caller writes it: `invoices[2]`, never `invoices.items[2]`.
        list_items = cast("list[Any]", value.items)  # pyright: ignore[reportUnknownMemberType]
        yield from _walk_every_file_content(value=list_items, path=path, seen_ids=seen_ids, with_search_sources=with_search_sources)
    elif isinstance(value, BaseModel):
        for field_name in type(value).model_fields:
            yield from _walk_every_file_content(
                value=getattr(value, field_name), path=(*path, field_name), seen_ids=seen_ids, with_search_sources=with_search_sources
            )
        for extra_name, extra_value in (value.model_extra or {}).items():
            yield from _walk_every_file_content(
                value=extra_value, path=(*path, extra_name), seen_ids=seen_ids, with_search_sources=with_search_sources
            )
    elif isinstance(value, dict):
        for item_key, item in cast("dict[Any, Any]", value).items():
            yield from _walk_every_file_content(value=item, path=(*path, str(item_key)), seen_ids=seen_ids, with_search_sources=with_search_sources)
    else:
        for item_index, item in enumerate(cast("list[Any] | tuple[Any, ...]", value)):
            yield from _walk_every_file_content(value=item, path=(*path, item_index), seen_ids=seen_ids, with_search_sources=with_search_sources)


def file_name_of(*, content: FileContent) -> str | None:
    """The name a file is known by: the one it carries, else the last segment of its storage key or its local path.

    A file read from storage or from a local path keeps a name even when its value gives none, the one it is stored or
    saved under, so a check that falls back on a name judges a stored `report.csv` the same whether a run's input or a
    step's output holds it. An http(s) address and a data URL lend no name.
    """
    if content.filename:
        return content.filename
    try:
        resolved_uri = resolve_uri(content.url)
    except DataUrlError:
        return None
    match resolved_uri:
        case ResolvedPipelexStorage():
            return PurePosixPath(resolved_uri.storage_uri).name or None
        case ResolvedLocalPath():
            return Path(resolved_uri.path).name or None
        case _:
            return None
