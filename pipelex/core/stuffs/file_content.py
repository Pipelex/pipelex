"""The content classes of the file-valued natives, `Image`, `Document` and `Audio`, stated once.

Every walk that visits a run's files, such as the input normalizer and the naming of produced files, reads this
tuple: a class missing from it would be skipped silently, so a new file native is added here and nowhere else.
"""

from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import Any, Final, TypeAlias, cast

from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.tools.uri.data_url_exceptions import DataUrlError
from pipelex.tools.uri.resolved_uri import ResolvedLocalPath, ResolvedPipelexStorage
from pipelex.tools.uri.uri_resolver import resolve_uri

FileContent = ImageContent | DocumentContent | AudioContent

FILE_CONTENT_CLASSES: Final = (ImageContent, DocumentContent, AudioContent)

FileValuePath: TypeAlias = tuple[str | int, ...]
"""Where a file sits in a value: field names and list positions, as `("case", "attachments", 0)`."""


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
