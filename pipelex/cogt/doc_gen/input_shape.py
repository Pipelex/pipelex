"""The shape of a step's inputs as plain data, which a template checker compares a template file with.

An office template is filled from plain data (`plain_data.py`), so what a checker needs to know is the shape
of that data: which fields each input has, which of them are lists, and what their items hold. It learns it
from an `InputShape` tree per input rather than from Pipelex's concepts and classes, which keeps the checker
on the plugin contract (`template_check.py`).
"""

import datetime
import types
import typing
from collections.abc import Iterable, Sequence
from decimal import Decimal
from enum import Enum, StrEnum
from typing import Any, Literal, NamedTuple, Union

from pydantic import BaseModel, Field

from pipelex.cogt.doc_gen.plain_data import plain_data
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.choice_content import ChoiceContent
from pipelex.core.stuffs.composite_content import CompositeContent
from pipelex.core.stuffs.date_content import DateContent
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.html_content import HtmlContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.json_content import JSONContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.markdown_content import MarkdownContent
from pipelex.core.stuffs.number_content import NumberContent
from pipelex.core.stuffs.rating_content import RatingContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.core.stuffs.time_content import TimeContent
from pipelex.core.stuffs.yes_no_content import YesNoContent
from pipelex.tools.misc.path_scoped_memo import PathScopedMemo


class InputShapeKind(StrEnum):
    TEXT = "text"
    MARKDOWN = "markdown"
    HTML = "html"
    NUMBER = "number"
    BOOLEAN = "boolean"
    DATE = "date"
    DATETIME = "datetime"
    TIME = "time"
    IMAGE = "image"
    DOCUMENT = "document"
    STRUCTURE = "structure"
    LIST = "list"
    ANY = "any"


class InputShape(BaseModel):
    """One value's shape as plain data.

    A structure lists its `fields`, which an image and a document also do (their URL among them, which an
    engine reads through `RenderResources`); a list has its `item`; anything else is a leaf. `DOCUMENT` is every
    file that is not an image, a recording included, since an engine prints both the same way, as a linked file. `ANY` is a value
    whose shape is not declared, such as a JSON input, so a checker cannot tell what it holds. A native `Date`
    is `DATE`, and its plain data is a `datetime.date`, or a `datetime.datetime`, which is one too, when it
    carries a time of day.
    """

    kind: InputShapeKind = Field(strict=False)
    title: str | None = None
    description: str | None = None
    fields: dict[str, "InputShape"] = Field(default_factory=dict)
    item: "InputShape | None" = None


InputShape.model_rebuild()

_NONE_TYPE = type(None)


def _leaf(kind: InputShapeKind, *, title: str | None = None, description: str | None = None) -> InputShape:
    return InputShape(kind=kind, title=title, description=description)


def _content_leaf_kind(content_class: type[BaseModel]) -> InputShapeKind | None:
    """The leaf kind of a native content class, whose plain data is a single value; None for any other class."""
    if issubclass(content_class, MarkdownContent):
        return InputShapeKind.MARKDOWN
    if issubclass(content_class, TextContent):
        return InputShapeKind.TEXT
    if issubclass(content_class, HtmlContent):
        return InputShapeKind.HTML
    if issubclass(content_class, NumberContent):
        return InputShapeKind.NUMBER
    if issubclass(content_class, YesNoContent):
        return InputShapeKind.BOOLEAN
    if issubclass(content_class, ChoiceContent):
        return InputShapeKind.TEXT
    if issubclass(content_class, RatingContent):
        return InputShapeKind.NUMBER
    if issubclass(content_class, DateContent):
        return InputShapeKind.DATE
    if issubclass(content_class, TimeContent):
        return InputShapeKind.TIME
    if issubclass(content_class, (JSONContent, ListContent, CompositeContent)):
        return InputShapeKind.ANY
    return None


def shape_of_class(content_class: type[BaseModel], *, node_budget: int, title: str | None = None, description: str | None = None) -> InputShape:
    """The plain-data shape of a content class, or of any pydantic class nested in one, holding at most `node_budget` nodes.

    A class that several fields hold is described once and its fields reused (`PathScopedMemo`), so a few classes that
    each hold several fields of the next one are described level by level rather than once per path to each of them.
    The shape is a tree, though, which holds a reused class again at every field holding it, so its nodes are counted,
    a reused class with every node below it, and a class that would take the count past `node_budget` is described as
    `ANY`, a value whose shape is not declared, as is every class reached after that.
    """
    return _ShapeWalk(node_budget=node_budget).shape_of_class(content_class=content_class, title=title, description=description, seen=frozenset())


class _StructureBody(NamedTuple):
    """What a structure's shape holds besides its own title and description, shared by every field of its class."""

    kind: InputShapeKind
    fields: dict[str, InputShape]


class _ShapeWalk:
    """One description of a class's shape, which describes each nested class once and at most `node_budget` nodes, each
    further class standing as one `ANY` leaf.
    """

    def __init__(self, *, node_budget: int) -> None:
        self._memo: PathScopedMemo[type[BaseModel], _StructureBody] = PathScopedMemo()
        self._node_budget = node_budget
        self._placed_nodes = 0
        self._budget_spent = False
        # By `id`, the number of nodes each counted shape holds, itself and every shape below it, beside the shape, which
        # keeps its `id` from being reused while the walk lives.
        self._node_counts: dict[int, tuple[int, InputShape]] = {}

    def _node_count(self, *, shape: InputShape) -> int:
        """The nodes `shape` holds, itself and every shape below it, each counted once per place it is held."""
        counted = self._node_counts.get(id(shape))
        if counted is not None and counted[1] is shape:
            return counted[0]
        count = 1 + sum(self._node_count(shape=field) for field in shape.fields.values())
        if shape.item is not None:
            count += self._node_count(shape=shape.item)
        self._node_counts[id(shape)] = (count, shape)
        return count

    def _fits_budget(self, *, placed_before: int, node_count: int) -> bool:
        """Whether nodes counting `node_count`, placed where `placed_before` nodes were placed, keep within the budget.

        The nodes are counted as placed when they fit, and the `ANY` leaf standing for them when they do not. Whatever a
        computation of them placed below them is counted again within `node_count`, so the count restarts from
        `placed_before`.
        """
        if placed_before + node_count > self._node_budget:
            self._placed_nodes = placed_before + 1
            self._budget_spent = True
            return False
        self._placed_nodes = placed_before + node_count
        return True

    def _may_start(self, *, placed_before: int) -> bool:
        """Whether a node reached now may be described: never once nodes were turned away (`_fits_budget`), so that
        every node reached after that is the `ANY` leaf standing for it, and otherwise when its own node fits.

        Nodes already being described when the budget turned one away are still described around it, within the budget.
        """
        if self._budget_spent:
            self._placed_nodes = placed_before + 1
            return False
        return self._fits_budget(placed_before=placed_before, node_count=1)

    def shape_of_class(self, *, content_class: type[BaseModel], title: str | None, description: str | None, seen: frozenset[type]) -> InputShape:
        leaf_kind = _content_leaf_kind(content_class)
        if leaf_kind is not None:
            return _leaf(leaf_kind, title=title, description=description)
        self._memo.touch(node=content_class)
        if content_class in seen:
            # A recursive structure: the level that repeats is not described again.
            return _leaf(InputShapeKind.ANY, title=title, description=description)
        placed_before = self._placed_nodes
        if not self._may_start(placed_before=placed_before):
            return _leaf(InputShapeKind.ANY, title=title, description=description)
        body = self._memo.recall_or_compute(
            key=content_class,
            path=seen,
            compute=lambda: self._structure_body(content_class=content_class, seen=seen | {content_class}),
        )
        if not self._fits_budget(placed_before=placed_before, node_count=1 + sum(self._node_count(shape=field) for field in body.fields.values())):
            return _leaf(InputShapeKind.ANY, title=title, description=description)
        return InputShape(kind=body.kind, title=title, description=description, fields=body.fields)

    def _structure_body(self, *, content_class: type[BaseModel], seen: frozenset[type]) -> _StructureBody:
        kind = InputShapeKind.STRUCTURE
        if issubclass(content_class, ImageContent):
            kind = InputShapeKind.IMAGE
        elif issubclass(content_class, (DocumentContent, AudioContent)):
            # A recording is printed as a file, like a document: a name and an address, never a picture.
            kind = InputShapeKind.DOCUMENT
        fields: dict[str, InputShape] = {}
        for field_name, field_info in content_class.model_fields.items():
            fields[field_name] = self.shape_of_annotation(
                annotation=field_info.annotation,
                title=field_info.title,
                description=field_info.description,
                seen=seen,
            )
        return _StructureBody(kind=kind, fields=fields)

    def shape_of_annotation(self, *, annotation: Any, title: str | None, description: str | None, seen: frozenset[type]) -> InputShape:
        origin = typing.get_origin(annotation)
        if origin in {Union, types.UnionType}:
            members = [member for member in typing.get_args(annotation) if member is not _NONE_TYPE]
            if len(members) == 1:
                return self.shape_of_annotation(annotation=members[0], title=title, description=description, seen=seen)
            return _leaf(InputShapeKind.ANY, title=title, description=description)
        if origin is typing.Annotated:
            return self.shape_of_annotation(annotation=typing.get_args(annotation)[0], title=title, description=description, seen=seen)
        if origin is Literal:
            return _leaf(_kind_of_values(values=typing.get_args(annotation)), title=title, description=description)
        if origin in {list, tuple, set, frozenset, Sequence}:
            item_args = typing.get_args(annotation)
            item = (
                self.shape_of_annotation(annotation=item_args[0], title=None, description=None, seen=seen) if item_args else _leaf(InputShapeKind.ANY)
            )
            return InputShape(kind=InputShapeKind.LIST, title=title, description=description, item=item)
        if origin is not None or not isinstance(annotation, type):
            return _leaf(InputShapeKind.ANY, title=title, description=description)
        if issubclass(annotation, BaseModel):
            return self.shape_of_class(content_class=annotation, title=title, description=description, seen=seen)
        scalar_type: type = annotation  # pyright: ignore[reportUnknownVariableType]
        return _leaf(_scalar_kind(scalar_type), title=title, description=description)


def _kind_of_values(*, values: Iterable[Any]) -> InputShapeKind:
    """The kind every one of these values has as plain data, an enum member being its value; `ANY` when they differ.

    A `None` among them is left out, as an optional field's is.
    """
    kinds: set[InputShapeKind] = set()
    for value in values:
        if value is not None:
            plain_value: object = plain_data(value)
            kinds.add(_scalar_kind(type(plain_value)))
    if len(kinds) == 1:
        return kinds.pop()
    return InputShapeKind.ANY


def _scalar_kind(annotation: type) -> InputShapeKind:
    if issubclass(annotation, Enum):
        enum_class: type[Enum] = annotation
        return _kind_of_values(values=[member.value for member in enum_class])
    if issubclass(annotation, bool):
        return InputShapeKind.BOOLEAN
    if issubclass(annotation, (int, float, Decimal)):
        return InputShapeKind.NUMBER
    if issubclass(annotation, str):
        return InputShapeKind.TEXT
    if issubclass(annotation, datetime.datetime):
        return InputShapeKind.DATETIME
    if issubclass(annotation, datetime.date):
        return InputShapeKind.DATE
    if issubclass(annotation, datetime.time):
        return InputShapeKind.TIME
    return InputShapeKind.ANY


class ShapeSize(NamedTuple):
    """What a shape holds once written out, a part held in several places counted at each."""

    nodes: int
    characters: int
    """The names, titles and descriptions of its fields."""


class ShapeMeter:
    """Measures shapes that may share their parts, each distinct part read once."""

    def __init__(self) -> None:
        # By `id`, beside the shape, which keeps its `id` from being reused while the meter lives.
        self._sizes: dict[int, tuple[ShapeSize, InputShape]] = {}

    def size_of(self, *, shape: InputShape) -> ShapeSize:
        measured = self._sizes.get(id(shape))
        if measured is not None:
            return measured[0]
        nodes = 1
        characters = len(shape.title or "") + len(shape.description or "")
        for field_name, field_shape in shape.fields.items():
            field_size = self.size_of(shape=field_shape)
            nodes += field_size.nodes
            characters += len(field_name) + field_size.characters
        if shape.item is not None:
            item_size = self.size_of(shape=shape.item)
            nodes += item_size.nodes
            characters += item_size.characters
        size = ShapeSize(nodes=nodes, characters=characters)
        self._sizes[id(shape)] = (size, shape)
        return size


def shape_of_input(
    *, content_class: type[BaseModel] | None, is_list: bool, node_budget: int, described: dict[type[BaseModel], InputShape] | None = None
) -> InputShape:
    """The plain-data shape of one declared input: its content class's, or a list of it for a list input.

    An input whose concept declares no content class, `Anything`, has a shape that is not declared. The shape holds at
    most `node_budget` nodes (`shape_of_class`). `described` holds the shapes of the classes the step's other inputs are
    of, under the same `node_budget`: a class it holds is not described again, and one it does not is added.
    """
    shape: InputShape
    if content_class is None:
        shape = _leaf(InputShapeKind.ANY)
    elif described is not None and content_class in described:
        shape = described[content_class]
    else:
        shape = shape_of_class(content_class, node_budget=node_budget)
        if described is not None:
            described[content_class] = shape
    if is_list:
        return InputShape(kind=InputShapeKind.LIST, item=shape)
    return shape
