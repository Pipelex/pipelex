"""The content standing in a list where an item is missing: a gap, which says why there is no item."""

import html
from typing import Any

from mthds.protocol.absence import AbsenceDocument, is_absence_document
from pydantic import ConfigDict, GetJsonSchemaHandler, model_serializer, model_validator
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema
from typing_extensions import override

from pipelex.core.memory.absence import AbsenceKind, AbsenceRecord
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.tools.jinja2.template_surface import TemplateSurface

__all__ = ["GapContent"]


class GapContent(StuffContent):
    """The absence of one item of a list, in the item's place.

    A gap stands only among the items of a `ListContent`, never as the content of a stuff: a single value that is absent has no
    stuff, only a record in the run's memory. It is the one content every list may hold beside those of its own concept, so
    that the items around it keep their places. The standard defines it in "Lists With Gaps" of `mthds-format.md`.

    - It is false, so that `if item` tells a value from a gap, in a template as in a function.
    - It prints the reason of the first absence of its chain, the one saying why the item is really missing.
    - It has no field a template may read: such a read fails the render, never printing an empty text in the field's place.
    - It serializes as the standard's absence document, and reads back from it.
    """

    model_config = ConfigDict(frozen=True)

    record: AbsenceRecord

    __template_surface__ = TemplateSurface(callable_names=frozenset(), private_names=frozenset(), has_fields=False)

    @model_validator(mode="before")
    @classmethod
    def read_document(cls, data: Any) -> Any:
        """Read a written gap, which is an absence document and has no `record` member."""
        if is_absence_document(data):
            return {"record": data}
        return data

    @model_serializer(mode="plain")
    def serialize_as_document(self) -> dict[str, Any]:
        """The absence document, in JSON types whatever the mode: it holds nothing a Python dump would keep as an object."""
        return self.record.as_document()

    @classmethod
    @override
    def __get_pydantic_json_schema__(cls, core_schema: CoreSchema, /, handler: GetJsonSchemaHandler) -> JsonSchemaValue:
        """The schema of the document a gap is written as and read from, rather than of its one Python field."""
        return handler(AbsenceDocument.__pydantic_core_schema__)

    def __bool__(self) -> bool:
        return False

    @property
    def reason(self) -> str:
        """Why the item is missing: the reason of the first absence of the chain, which a skipped item only passes on."""
        return self.record.origin().reason

    @property
    def is_due_to_failure(self) -> bool:
        """Whether the item is missing because a pipe failed: the first absence of its chain is a tolerated failure."""
        match self.record.origin().kind:
            case AbsenceKind.FAILED:
                return True
            case AbsenceKind.DECLARED_ABSENT | AbsenceKind.SKIPPED | AbsenceKind.NOT_PROVIDED | AbsenceKind.NOT_ATTEMPTED:
                return False

    @property
    @override
    def short_desc(self) -> str:
        return "a missing item"

    @override
    def rendered_plain(self) -> str:
        return self.reason

    @override
    def rendered_markdown(self, *, level: int = 1, is_pretty: bool = False) -> str:
        return self.reason

    @override
    def rendered_html(self) -> str:
        return f"<em>{html.escape(self.reason)}</em>"
