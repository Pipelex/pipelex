"""The file formats of the files a structured value holds in its fields, resolved once, where the concepts are loaded.

A structured value holds a file in a field typed by a file-valued concept, or in each item of a `list` field whose items
are, and in the fields of a structured concept a field holds, recursively (spec: mthds-format.md, "File Formats"). Each
such field has its effective file formats: its own list, else the one of the concept it holds. Which concept a field
holds is a reference written in the namespace of the concept that declares the field: its domain, and for a dependency's
concept, its package. So the tree is resolved where that namespace is known, when the library resolves its concepts'
meaning facts (`pipelex.core.concepts.concept_meaning_resolution`), and it travels with the site from then on, on the
`StuffSpec` of an input slot or an output, so a check reads it without walking any concept again, in another process too.

Only the fields leading to a file with formats are kept: a field holding no file, or one whose files have no formats and
hold none in turn, has no node, so the tree of a concept with no file formats anywhere in its structure is empty. A
structure that holds itself, directly or through other concepts, is resolved down to where it meets itself again, which
the resolution of its facts stops at.
"""

from collections.abc import Mapping, Sequence
from typing import Self

from pydantic import BaseModel, ConfigDict, SerializerFunctionWrapHandler, model_serializer


class FileFormatField(BaseModel):
    """One field of a structured value on the way to a file with file formats."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    formats: list[str] | None = None
    """The field's effective file formats, for the file it holds or each item of a `list` field: `None` when it has none."""
    fields: dict[str, "FileFormatField"] | None = None
    """The fields of the structured concept the field holds, by name, that lead to a file with formats."""

    @classmethod
    def make(cls, *, formats: Sequence[str] | None, fields: Mapping[str, "FileFormatField"] | None) -> Self | None:
        """The node of a field, or `None` when no file below it has formats."""
        if formats is None and not fields:
            return None
        return cls(formats=list(formats) if formats is not None else None, fields=dict(fields) if fields else None)

    @model_serializer(mode="wrap")
    def serialize_without_absent_members(self, handler: SerializerFunctionWrapHandler):
        """An absent member is absent, never `null`. The return is deliberately unannotated, as on `ConceptBlueprint`."""
        dumped = handler(self)
        return {key: value for key, value in dumped.items() if value is not None}
