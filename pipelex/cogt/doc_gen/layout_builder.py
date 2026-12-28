"""Build the layout tree of a step's inputs, the auto-layout every engine writes.

What counts as a table is decided by the CSV codec's own flatness gate, `flat_field_names`, so "a list
that makes a table" means the same thing everywhere in Pipelex. The builder deliberately does not reuse
`StructuredContent.rendered_html`, which renders a list of structures as a list of small two-column
tables, so an invoice's line items would never come out as one table.

The layout is measured as it is built (`_LayoutMeter`), in cells and in bytes of text, against
`[runtime.doc_gen_limits]`, and refused with `DocGenLayoutTooLargeError` at the first block past either bound. A value
the run reaches by several fields, such as one a construct step copied into two, is laid out once for each, so the
layout can grow much faster than the run's data, and the path a table keeps names every value on the way to it: each
block, a table's path included, is charged before the work it takes, and the bound holds whatever the value's shape.
"""

import datetime
from decimal import Decimal
from enum import Enum
from html.parser import HTMLParser
from typing import Any, Final, NamedTuple

from mthds.protocol.problem.registry import InputTooLargeUnit
from pydantic import BaseModel
from typing_extensions import override

from pipelex.cogt.doc_gen.doc_gen_limits_config import DocGenLimitsConfig
from pipelex.cogt.doc_gen.exceptions import DocGenLayoutTooLargeError
from pipelex.cogt.doc_gen.layout_tree import (
    FieldGridBlock,
    ImageBlock,
    LayoutBlock,
    LayoutColumn,
    LayoutDocument,
    LayoutField,
    LayoutScalar,
    MarkdownBlock,
    ParagraphsBlock,
    SectionBlock,
    TableBlock,
)
from pipelex.config import doc_gen_limits
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.choice_content import ChoiceContent
from pipelex.core.stuffs.date_content import DateContent
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.gap_content import GapContent
from pipelex.core.stuffs.html_content import HtmlContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.json_content import JSONContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.markdown_content import MarkdownContent
from pipelex.core.stuffs.number_content import NumberContent
from pipelex.core.stuffs.rating_content import RatingContent
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.core.stuffs.time_content import TimeContent
from pipelex.core.stuffs.yes_no_content import YesNoContent
from pipelex.tools.markdown.markdown_parser import table_cells_bound, table_lines_bound
from pipelex.tools.tabular.csv_codec import flat_field_names
from pipelex.tools.tabular.exceptions import CsvFlatnessError
from pipelex.tools.uri.data_url import is_data_url

# The tags after which the text of an HTML value starts a new paragraph when it is printed as text.
_HTML_BLOCK_TAGS = frozenset(
    {"p", "div", "br", "hr", "pre", "blockquote", "address", "details", "summary", "h1", "h2", "h3", "h4", "h5", "h6"}
    | {"ul", "ol", "li", "dl", "dt", "dd", "table", "caption", "tr"}
    | {"section", "article", "header", "footer", "main", "nav", "aside", "figure", "figcaption"}
)
# The tags that start a table cell: a row stays one paragraph, its cells separated.
_HTML_CELL_TAGS = frozenset({"td", "th"})
_HTML_CELL_SEPARATOR = " | "
# The tags whose content is never text a reader sees.
_HTML_HIDDEN_TAGS = frozenset({"script", "style", "head", "title", "template"})


class _HtmlTextExtractor(HTMLParser):
    """Collect an HTML value's visible text, one paragraph per block-level element."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._paragraphs: list[str] = []
        self._current: list[str] = []
        # Whether the current paragraph holds more than spaces, which starting a cell asks for each one.
        self._has_text = False
        self._hidden_depth = 0

    def _break(self) -> None:
        paragraph = " ".join("".join(self._current).split())
        if paragraph:
            self._paragraphs.append(paragraph)
        self._current = []
        self._has_text = False

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _HTML_HIDDEN_TAGS:
            self._hidden_depth += 1
        elif tag in _HTML_BLOCK_TAGS:
            self._break()
        elif tag in _HTML_CELL_TAGS and self._has_text:
            self._current.append(_HTML_CELL_SEPARATOR)

    @override
    def handle_endtag(self, tag: str) -> None:
        if tag in _HTML_HIDDEN_TAGS:
            self._hidden_depth = max(0, self._hidden_depth - 1)
        elif tag in _HTML_BLOCK_TAGS:
            self._break()

    @override
    def handle_data(self, data: str) -> None:
        if self._hidden_depth == 0:
            self._current.append(data)
            self._has_text = self._has_text or bool(data.strip())

    def paragraphs(self) -> list[str]:
        self._break()
        return self._paragraphs


def html_to_paragraphs(html: str) -> list[str]:
    """The visible text of an HTML value, one paragraph per block-level element, with every tag removed.

    The built-in engine does not interpret HTML, so this is what an `Html` value prints as when a PDF is laid
    out without a template; a PDF that must keep the formatting uses an HTML template, which the plugin prints.
    """
    extractor = _HtmlTextExtractor()
    extractor.feed(html)
    extractor.close()
    return extractor.paragraphs()


def _text_bytes(*, text: str) -> int:
    """The bytes of a text in UTF-8, counted without encoding it when it is ASCII."""
    if text.isascii():
        return len(text)
    return len(text.encode("utf-8", errors="replace"))


# What a list of scalars is joined with, in the one field it is laid out as.
_LIST_SEPARATOR = ", "


# How much text a layout holds at most while the cells of a Markdown text are counted as they parse, when the bound taken from its
# lines does not fit. A layout is built in workflow code on a hosted plane, where a step may not hold its thread for two
# seconds, and the count takes about as long as a parse: up to half a second for the slowest text of this length.
_MAX_COUNTED_TEXT_BYTES: Final = 100_000


class _LayoutMeter:
    """The size of one layout as it is built, in cells and in bytes of text, refused once past its limits.

    Every block is charged before the work it takes where that work grows with its value, and after it otherwise, so a
    layout never grows by more than one value's own size past the bounds before it is refused. `input_name` is the
    step's input being laid out, which the refusal names.
    """

    def __init__(self, *, limits: DocGenLimitsConfig):
        self._limits = limits
        self.cells = 0
        self.text_bytes = 0
        self.input_name = ""

    @property
    def remaining_cells(self) -> int:
        return self._limits.max_layout_cells - self.cells

    def charge_cells(self, *, cell_count: int) -> None:
        self.cells += cell_count
        if self.cells > self._limits.max_layout_cells:
            self._refuse(what="cells", limit=self._limits.max_layout_cells, size=self.cells, unit=InputTooLargeUnit.CELLS)

    def charge_text(self, *, text: str) -> None:
        self.text_bytes += _text_bytes(text=text)
        if self.text_bytes > self._limits.max_layout_text_bytes:
            self._refuse(what="bytes of text", limit=self._limits.max_layout_text_bytes, size=self.text_bytes, unit=InputTooLargeUnit.BYTES)

    def charge_field(self, *, label: str, value: LayoutScalar) -> None:
        """A field of a grid: its label's cell and its value's, and their text."""
        self.charge_label(label=label)
        if isinstance(value, str):
            self.charge_text(text=value)

    def charge_label(self, *, label: str) -> None:
        """A field of a grid whose value is charged as it is built: its label's cell and its value's, and the label's text."""
        self.charge_cells(cell_count=2)
        self.charge_text(text=label)

    def _refuse(self, *, what: str, limit: int, size: int, unit: InputTooLargeUnit) -> None:
        msg = (
            f"The document laid out from the input '{self.input_name}' would hold more than {limit:,} {what}, "
            "the most a PipeDocGen step lays out without a template ([runtime.doc_gen_limits]). "
            "A value reached through several fields is laid out once for each of them."
        )
        raise DocGenLayoutTooLargeError(msg, input_name=self.input_name, limit=limit, size=size, unit=unit)


class _BlockPath(NamedTuple):
    """Where a value sits in the step's data, held as a link to where its holder sits, so going one level down copies no name.

    A list's items and a structure's fields each have a path, and a name has no maximum length, so the text is written
    only for the block that keeps it (`charged_text`).
    """

    segment: str
    holder: "_BlockPath | None" = None

    def below(self, *, segment: str) -> "_BlockPath":
        return _BlockPath(segment=segment, holder=self)

    def charged_text(self, *, meter: _LayoutMeter) -> str:
        """The dotted path, such as `invoice.line_items`, its text charged before it is written."""
        segments: list[str] = []
        link: _BlockPath | None = self
        while link is not None:
            meter.charge_text(text=link.segment if link.holder is None else f".{link.segment}")
            segments.append(link.segment)
            link = link.holder
        return ".".join(reversed(segments))


def humanize(name: str) -> str:
    """`unit_price` reads 'Unit price', `lineItems` stays readable as 'LineItems'."""
    words = name.replace("_", " ").strip()
    if not words:
        return name
    return words[0].upper() + words[1:]


def _scalar(value: Any) -> tuple[bool, LayoutScalar]:
    """Whether a value is a scalar a field grid can hold, and the value as the grid holds it.

    A `Markdown` value is never a scalar: it is prose to format, so it gets a block of its own.
    """
    match value:
        case None | str() | bool() | int() | float() | datetime.datetime() | datetime.date() | datetime.time():
            return True, value
        case Decimal():
            return True, float(value)
        case Enum():
            return _scalar(value.value)
        case MarkdownContent():
            return False, None
        case TextContent():
            return True, value.require_text()
        case NumberContent():
            return True, value.number
        case YesNoContent():
            return True, value.yes_no
        case ChoiceContent():
            return True, value.choice
        case RatingContent():
            return True, value.level
        case DateContent():
            if value.time is None:
                return True, value.date
            return True, datetime.datetime.combine(value.date, value.time)
        case TimeContent():
            return True, value.time
        case GapContent():
            return True, value.reason
        case _:
            return False, None


def _collection_items(*, value: Any) -> list[Any] | None:
    """The items of a list, a tuple or a set, a set's in a stable order; None for any other value."""
    match value:
        case list() | tuple():
            return list(value)  # pyright: ignore[reportUnknownArgumentType]
        case set() | frozenset():
            return sorted(value, key=str)  # pyright: ignore[reportUnknownArgumentType]
        case _:
            return None


def _is_list_of_scalars(value: Any) -> bool:
    items = _collection_items(value=value)
    if items is None:
        return False
    return all(_scalar(item)[0] for item in items)


def _joined_scalars(items: list[Any], *, meter: _LayoutMeter) -> str:
    """The items of a list of scalars joined by commas, each item's text and separator charged before it is joined."""
    parts: list[str] = []
    for item in items:
        scalar = _scalar(item)[1]
        text = "" if scalar is None else str(scalar)
        if parts:
            meter.charge_text(text=_LIST_SEPARATOR)
        meter.charge_text(text=text)
        parts.append(text)
    return _LIST_SEPARATOR.join(parts)


def _flat_columns(items: list[Any]) -> list[LayoutColumn] | None:
    """The table columns for a list of structures, or None when the list does not make a table. A missing item decides nothing.

    Only a structure a method declares makes a table. A native content such as an image or a Markdown text
    has flat fields too, but they are how it is stored rather than what it shows, so a list of them lays
    out item by item.
    """
    existing_items = [item for item in items if not isinstance(item, GapContent)]
    if not existing_items:
        return None
    first_item: object = existing_items[0]
    if not isinstance(first_item, StructuredContent):
        return None
    first_class = type(first_item)
    if not all(type(item) is first_class for item in existing_items):
        return None
    try:
        field_names = flat_field_names(first_class)
    except CsvFlatnessError:
        return None
    columns: list[LayoutColumn] = []
    for field_name in field_names:
        field_info = first_class.model_fields[field_name]
        columns.append(LayoutColumn(key=field_name, label=field_info.title or humanize(field_name)))
    return columns


def _table(*, title: str, path: _BlockPath, items: list[Any], columns: list[LayoutColumn], meter: _LayoutMeter) -> TableBlock:
    meter.charge_cells(cell_count=1 + (len(items) + 1) * len(columns))
    meter.charge_text(text=title)
    for column in columns:
        meter.charge_text(text=column.label)
    path_text = path.charged_text(meter=meter)
    rows: list[dict[str, LayoutScalar]] = []
    for item in items:
        row: dict[str, LayoutScalar] = {}
        for column_index, column in enumerate(columns):
            cell: LayoutScalar
            if isinstance(item, GapContent):
                # A missing item keeps its row, whose first cell says why.
                cell = item.reason if column_index == 0 else None
            else:
                _, cell = _scalar(getattr(item, column.key))
            if isinstance(cell, str):
                meter.charge_text(text=cell)
            row[column.key] = cell
        rows.append(row)
    return TableBlock(title=title, path=path_text, columns=columns, rows=rows)


def _paragraphs(*, text: str, meter: _LayoutMeter) -> ParagraphsBlock:
    meter.charge_text(text=text)
    paragraphs = [paragraph.strip() for paragraph in text.split("\n\n") if paragraph.strip()]
    meter.charge_cells(cell_count=len(paragraphs))
    return ParagraphsBlock(paragraphs=paragraphs)


def _html_paragraphs(*, html: str, meter: _LayoutMeter) -> ParagraphsBlock:
    meter.charge_text(text=html)
    paragraphs = html_to_paragraphs(html)
    meter.charge_cells(cell_count=len(paragraphs))
    return ParagraphsBlock(paragraphs=paragraphs)


def _markdown(*, markdown: str, meter: _LayoutMeter) -> MarkdownBlock:
    """A Markdown text, charged a cell for itself and one for every cell its tables parse into, padded rows included."""
    meter.charge_text(text=markdown)
    meter.charge_cells(cell_count=1)
    table_cells = table_lines_bound(markdown_text=markdown)
    if table_cells > meter.remaining_cells and meter.text_bytes <= _MAX_COUNTED_TEXT_BYTES:
        table_cells = table_cells_bound(markdown_text=markdown, max_cells=meter.remaining_cells)
    meter.charge_cells(cell_count=table_cells)
    return MarkdownBlock(markdown=markdown)


def _charge_heading(*, title: str, meter: _LayoutMeter) -> None:
    """A section's heading: a cell, and its title's text."""
    meter.charge_cells(cell_count=1)
    meter.charge_text(text=title)


def _section(*, title: str, level: int, blocks: list[LayoutBlock]) -> SectionBlock:
    return SectionBlock(title=title, level=level, blocks=blocks)


def _single_field_grid(*, label: str, value: LayoutScalar, meter: _LayoutMeter) -> FieldGridBlock:
    meter.charge_field(label=label, value=value)
    return FieldGridBlock(fields=[LayoutField(label=label, value=value)])


def _file_location(*, url: str, public_url: str | None, mime_type: str | None) -> str:
    """Where a file input can be opened: its public URL, else its URL, unless that URL embeds the whole file's bytes."""
    if public_url:
        return public_url
    if is_data_url(uri=url):
        return f"embedded {mime_type or 'file'}"
    return url


def _blocks_for_value(*, value: Any, title: str, path: _BlockPath, level: int, meter: _LayoutMeter) -> list[LayoutBlock]:
    """The blocks that show one value, which is either a whole input or a field inside one."""
    is_scalar, scalar = _scalar(value)
    if is_scalar and not isinstance(value, TextContent):
        return [_single_field_grid(label=title, value=scalar, meter=meter)]
    match value:
        case MarkdownContent():
            _charge_heading(title=title, meter=meter)
            return [_section(title=title, level=level, blocks=[_markdown(markdown=value.require_text(), meter=meter)])]
        case TextContent():
            _charge_heading(title=title, meter=meter)
            return [_section(title=title, level=level, blocks=[_paragraphs(text=value.require_text(), meter=meter)])]
        case HtmlContent():
            _charge_heading(title=title, meter=meter)
            return [_section(title=title, level=level, blocks=[_html_paragraphs(html=value.require_inner_html(), meter=meter)])]
        case ImageContent():
            caption = value.caption or title
            meter.charge_cells(cell_count=1)
            meter.charge_text(text=caption)
            if not is_data_url(uri=value.url):
                # An embedded image's URL is its file, which the print reads rather than lays out.
                meter.charge_text(text=value.url)
            return [ImageBlock(url=value.url, caption=caption)]
        case DocumentContent() | AudioContent():
            label = value.title or value.filename or title
            location = _file_location(url=value.url, public_url=value.public_url, mime_type=value.mime_type)
            return [_single_field_grid(label=label, value=location, meter=meter)]
        case JSONContent():
            return _blocks_for_value(value=value.require_json_obj(), title=title, path=path, level=level, meter=meter)
        case ListContent():
            return _blocks_for_list(items=list(value.items), title=title, path=path, level=level, meter=meter)  # pyright: ignore[reportUnknownArgumentType, reportUnknownMemberType]
        case list() | tuple() | set() | frozenset():
            return _blocks_for_list(items=_collection_items(value=value) or [], title=title, path=path, level=level, meter=meter)
        case BaseModel():
            _charge_heading(title=title, meter=meter)
            return [_section(title=title, level=level, blocks=_blocks_for_structure(structure=value, path=path, level=level + 1, meter=meter))]
        case dict():
            _charge_heading(title=title, meter=meter)
            json_object: dict[Any, Any] = value  # pyright: ignore[reportUnknownVariableType]
            named_values = [(str(key), humanize(str(key)), item) for key, item in json_object.items()]
            return [
                _section(
                    title=title, level=level, blocks=_blocks_for_named_values(named_values=named_values, path=path, level=level + 1, meter=meter)
                )
            ]
        case _:
            return [_single_field_grid(label=title, value=str(value), meter=meter)]


def _blocks_for_list(*, items: list[Any], title: str, path: _BlockPath, level: int, meter: _LayoutMeter) -> list[LayoutBlock]:
    if _is_list_of_scalars(items):
        meter.charge_label(label=title)
        return [FieldGridBlock(fields=[LayoutField(label=title, value=_joined_scalars(items, meter=meter))])]
    columns = _flat_columns(items)
    if columns is not None:
        return [_table(title=title, path=path, items=items, columns=columns, meter=meter)]
    _charge_heading(title=title, meter=meter)
    item_title = title[:-1] if title.endswith("s") and len(title) > 1 else title
    blocks: list[LayoutBlock] = []
    for index, item in enumerate(items, start=1):
        blocks.extend(
            _blocks_for_value(value=item, title=f"{item_title} {index}", path=path.below(segment=str(index - 1)), level=level + 1, meter=meter)
        )
    return [_section(title=title, level=level, blocks=blocks)]


def _named_fields(*, structure: BaseModel) -> list[tuple[str, str, Any]]:
    """A structure's fields as (name, label, value): the declared ones in order, then the public extra ones.

    The extra fields are where `CompositeContent` holds its parts. They are read from `model_extra` and never
    with getattr, so a part named like a pydantic attribute resolves to the part.
    """
    named_fields: list[tuple[str, str, Any]] = []
    for field_name, field_info in type(structure).model_fields.items():
        named_fields.append((field_name, field_info.title or humanize(field_name), getattr(structure, field_name)))
    for field_name, value in (structure.model_extra or {}).items():
        if not field_name.startswith("_"):
            named_fields.append((field_name, humanize(field_name), value))
    return named_fields


def _blocks_for_structure(*, structure: BaseModel, path: _BlockPath, level: int, meter: _LayoutMeter) -> list[LayoutBlock]:
    return _blocks_for_named_values(named_values=_named_fields(structure=structure), path=path, level=level, meter=meter)


def _blocks_for_named_values(*, named_values: list[tuple[str, str, Any]], path: _BlockPath, level: int, meter: _LayoutMeter) -> list[LayoutBlock]:
    """Named values, a structure's fields or a JSON object's, lay out as one grid of the scalar ones, then the others in order."""
    grid_fields: list[LayoutField] = []
    other_blocks: list[LayoutBlock] = []
    for name, label, value in named_values:
        is_scalar, scalar = _scalar(value)
        if is_scalar:
            meter.charge_field(label=label, value=scalar)
            grid_fields.append(LayoutField(label=label, value=scalar))
        elif _is_list_of_scalars(value):
            meter.charge_label(label=label)
            joined = _joined_scalars(_collection_items(value=value) or [], meter=meter)
            grid_fields.append(LayoutField(label=label, value=joined))
        else:
            other_blocks.extend(_blocks_for_value(value=value, title=label, path=path.below(segment=name), level=level, meter=meter))
    blocks: list[LayoutBlock] = []
    if grid_fields:
        blocks.append(FieldGridBlock(fields=grid_fields))
    blocks.extend(other_blocks)
    return blocks


def _is_structure_input(content: StuffContent) -> bool:
    """Whether an input is a structure whose own fields can fill the document's top level."""
    if isinstance(content, (ListContent, TextContent, HtmlContent, ImageContent, DocumentContent, AudioContent, JSONContent)):
        return False
    is_scalar, _ = _scalar(content)
    return not is_scalar


def build_layout_document(*, title: str, named_contents: list[tuple[str, StuffContent]], limits: DocGenLimitsConfig | None = None) -> LayoutDocument:
    """Lay out a step's inputs as one document.

    A single input is the document itself: a structure's fields fill the top level, and a text, such as a
    `Markdown` report, is the whole body, under the given title in both cases. Several inputs each get a
    section of their own, in the order the step declares them.

    Args:
        title: The document's title.
        named_contents: The step's inputs, by name, in the order the step declares them.
        limits: The bounds the layout is held to; this process's `[runtime.doc_gen_limits]` when None.

    Raises:
        DocGenLayoutTooLargeError: the layout would hold more cells or more bytes of text than `limits` allow.
    """
    meter = _LayoutMeter(limits=limits or doc_gen_limits())
    meter.charge_text(text=title)
    if len(named_contents) == 1:
        name, content = named_contents[0]
        meter.input_name = name
        if _is_structure_input(content):
            return LayoutDocument(title=title, blocks=_blocks_for_structure(structure=content, path=_BlockPath(segment=name), level=1, meter=meter))
        single_blocks = _blocks_for_value(value=content, title=humanize(name), path=_BlockPath(segment=name), level=1, meter=meter)
        match single_blocks:
            case [SectionBlock(blocks=[MarkdownBlock() | ParagraphsBlock() as body_block])]:
                return LayoutDocument(title=title, blocks=[body_block])
            case _:
                return LayoutDocument(title=title, blocks=single_blocks)
    blocks: list[LayoutBlock] = []
    for name, content in named_contents:
        meter.input_name = name
        blocks.extend(_blocks_for_value(value=content, title=humanize(name), path=_BlockPath(segment=name), level=1, meter=meter))
    return LayoutDocument(title=title, blocks=blocks)
