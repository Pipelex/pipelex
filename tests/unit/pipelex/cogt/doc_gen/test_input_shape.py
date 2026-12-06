import datetime
from enum import Enum, IntEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, create_model

from pipelex.cogt.doc_gen.input_shape import InputShape, InputShapeKind, shape_of_class, shape_of_input
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.choice_content import ChoiceContent
from pipelex.core.stuffs.composite_content import CompositeContent
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.markdown_content import MarkdownContent
from pipelex.core.stuffs.rating_content import RatingContent
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.core.stuffs.yes_no_content import YesNoContent


class _LineItem(StructuredContent):
    description: str
    amount: float = Field(title="Amount", description="In euros")


class _Node(StructuredContent):
    name: str
    children: list["_Node"]


class _Invoice(StructuredContent):
    number: str
    status: Literal["draft", "paid"]
    issued_at: datetime.datetime
    due_on: datetime.date | None = None
    is_paid: bool
    line_items: list[_LineItem]
    logo: ImageContent | None = None


class _Priority(IntEnum):
    LOW = 1
    HIGH = 2


class _Mixed(Enum):
    ONE = 1
    NAMED = "named"


class _Ticket(StructuredContent):
    priority: _Priority
    mixed: _Mixed
    level: Literal[1, 2]
    is_flagged: Literal[True]
    status: Literal["open"] | None
    blend: Literal["open", 1]


class TestInputShape:
    def test_a_structure_lists_its_fields_with_their_kinds(self) -> None:
        shape = shape_of_class(_Invoice)

        assert shape.kind == InputShapeKind.STRUCTURE
        kinds = {field_name: field_shape.kind for field_name, field_shape in shape.fields.items()}
        assert kinds == {
            "number": InputShapeKind.TEXT,
            "status": InputShapeKind.TEXT,
            "issued_at": InputShapeKind.DATETIME,
            "due_on": InputShapeKind.DATE,
            "is_paid": InputShapeKind.BOOLEAN,
            "line_items": InputShapeKind.LIST,
            "logo": InputShapeKind.IMAGE,
        }

    def test_a_list_field_describes_its_items(self) -> None:
        line_items = shape_of_class(_Invoice).fields["line_items"]

        assert line_items.item is not None
        amount = line_items.item.fields["amount"]
        assert amount.kind == InputShapeKind.NUMBER
        assert amount.title == "Amount"
        assert amount.description == "In euros"

    def test_native_contents_are_leaves(self) -> None:
        assert shape_of_class(TextContent).kind == InputShapeKind.TEXT
        assert shape_of_class(MarkdownContent).kind == InputShapeKind.MARKDOWN
        assert shape_of_class(YesNoContent).kind == InputShapeKind.BOOLEAN
        assert shape_of_class(ChoiceContent).kind == InputShapeKind.TEXT
        assert shape_of_class(RatingContent).kind == InputShapeKind.NUMBER
        assert "url" in shape_of_class(ImageContent).fields

    def test_a_recording_is_a_file_like_a_document(self) -> None:
        assert shape_of_class(DocumentContent).kind == InputShapeKind.DOCUMENT
        audio_shape = shape_of_class(AudioContent)
        assert audio_shape.kind == InputShapeKind.DOCUMENT
        assert "url" in audio_shape.fields
        recordings = shape_of_input(content_class=AudioContent, is_list=True)
        assert recordings.item is not None
        assert recordings.item.kind == InputShapeKind.DOCUMENT

    def test_a_recursive_structure_stops_where_it_repeats(self) -> None:
        children = shape_of_class(_Node).fields["children"]
        assert children.item is not None
        assert children.item.kind == InputShapeKind.ANY

    def test_a_list_input_is_a_list_of_its_concept(self) -> None:
        shape = shape_of_input(content_class=_LineItem, is_list=True)
        assert shape.kind == InputShapeKind.LIST
        assert shape.item is not None
        assert shape.item.kind == InputShapeKind.STRUCTURE

    def test_an_input_without_a_content_class_has_an_undeclared_shape(self) -> None:
        assert shape_of_input(content_class=None, is_list=False).kind == InputShapeKind.ANY
        list_shape = shape_of_input(content_class=None, is_list=True)
        assert list_shape.kind == InputShapeKind.LIST
        assert list_shape.item is not None
        assert list_shape.item.kind == InputShapeKind.ANY

    def test_a_shape_round_trips_through_json(self) -> None:
        shape = shape_of_class(_Invoice)
        assert InputShape.model_validate_json(shape.model_dump_json()) == shape

    def test_an_enum_or_a_literal_has_the_kind_of_its_values(self) -> None:
        kinds = {field_name: field_shape.kind for field_name, field_shape in shape_of_class(_Ticket).fields.items()}
        assert kinds == {
            "priority": InputShapeKind.NUMBER,
            "mixed": InputShapeKind.ANY,
            "level": InputShapeKind.NUMBER,
            "is_flagged": InputShapeKind.BOOLEAN,
            "status": InputShapeKind.TEXT,
            "blend": InputShapeKind.ANY,
        }

    def test_a_composite_is_undeclared(self) -> None:
        assert shape_of_class(CompositeContent).kind == InputShapeKind.ANY


def _branching_classes(*, width: int, depth: int) -> type[BaseModel]:
    """Classes in which each level holds `width` fields of the next level."""
    leaf_class: type[BaseModel] = create_model("ShapeBranchLeaf", label=(str, ...))
    level_classes: list[type[BaseModel]] = [leaf_class]
    for level_index in range(depth):
        field_definitions: dict[str, Any] = {f"part_{field_index}": (level_classes[-1], ...) for field_index in range(width)}
        level_classes.append(create_model(f"ShapeBranchLevel{level_index}", **field_definitions))
    return level_classes[-1]


def test_a_class_held_by_several_fields_is_described_once() -> None:
    shape = shape_of_class(_branching_classes(width=4, depth=12))

    assert shape.kind == InputShapeKind.STRUCTURE
    assert sorted(shape.fields) == ["part_0", "part_1", "part_2", "part_3"]
    first_part = shape.fields["part_0"]
    last_part = shape.fields["part_3"]
    assert first_part.kind == InputShapeKind.STRUCTURE
    assert first_part.fields["part_0"] is last_part.fields["part_0"]
