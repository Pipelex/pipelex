"""The content classes of the file-valued natives, `Image`, `Document` and `Audio`, stated once.

Every walk that visits a run's files, such as the input normalizer and the naming of produced files, reads this
tuple: a class missing from it would be skipped silently, so a new file native is added here and nowhere else.
"""

from collections.abc import Iterator
from typing import Any, Final, TypeAlias, cast

from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.structured_content import StructuredContent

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
