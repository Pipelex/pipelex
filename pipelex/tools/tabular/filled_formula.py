"""A formula a workbook states once for the cells it fills, written as each of those cells holds it.

The formula is cut once into what stays the same and what moves with the cell, so writing it in one more cell copies the
first and adds the cell's offset to the second, without reading the formula again.
"""

from array import array
from typing import NamedTuple, cast

from openpyxl.formula.translate import Translator, TranslatorError
from openpyxl.utils.cell import column_index_from_string, get_column_letter

from pipelex.tools.tabular.formula_operands import operand_spans

# How many moving columns and rows a stretch of a formula holds at most: writing one makes a list of them.
_MAX_STRETCH_MOVES = 4096


class _Stretch(NamedTuple):
    """A part of a formula: a format with a `%s` for each column that moves and a `%%d` for each row that does.

    The format is kept in UTF-8, where one character such as an emoji does not make every other one take as much memory.
    """

    text_format: bytes
    columns: "array[int]"
    rows: "array[int]"


class FilledFormula:
    """A formula ready to be written in other cells, each reference moved by their offset, one a `$` fixes left as it is."""

    def __init__(self, *, formula: str):
        """Cut a formula into what stays and what moves.

        Raises:
            UnreadableFormulaError: The text is no formula a spreadsheet writes.
        """
        self._stretches: list[_Stretch] = []
        self._pieces: list[str] = []
        self._columns: array[int] = array("i")
        self._rows: array[int] = array("i")
        position = 0
        for start, end in operand_spans(formula=formula):
            self._add_text(text=formula[position:start])
            self._add_operand(operand=formula[start:end])
            position = end
            if len(self._columns) + len(self._rows) >= _MAX_STRETCH_MOVES:
                self._end_stretch()
        self._add_text(text=formula[position:])
        self._end_stretch()
        # The formats with the columns of the last offset written, which the cells of one column share.
        self._column_offset: int | None = None
        self._row_formats: list[str] = []

    def forget_column(self) -> None:
        """Let go of what the cells of the last column share, made again for the next cell."""
        self._column_offset = None
        self._row_formats = []

    def moved(self, *, row_offset: int, column_offset: int) -> str:
        """The formula as a spreadsheet writes it in the cell at these offsets from its own.

        Raises:
            TranslatorError: A reference leaves the sheet.
        """
        if self._column_offset != column_offset:
            self._row_formats = [
                stretch.text_format.decode() % tuple([_moved_column(column=column, offset=column_offset) for column in stretch.columns])
                for stretch in self._stretches
            ]
            self._column_offset = column_offset
        if any(stretch.rows and min(stretch.rows) + row_offset <= 0 for stretch in self._stretches):
            msg = "Formula out of range"
            raise TranslatorError(msg)
        return "".join(
            [
                row_format % tuple([row + row_offset for row in stretch.rows])
                for row_format, stretch in zip(self._row_formats, self._stretches, strict=True)
            ]
        )

    def _add_text(self, *, text: str) -> None:
        # Doubled for each of the two formats the text goes through.
        self._pieces.append(text.replace("%", "%%%%"))

    def _end_stretch(self) -> None:
        self._stretches.append(_Stretch(text_format="".join(self._pieces).encode(), columns=self._columns, rows=self._rows))
        self._pieces = []
        self._columns = array("i")
        self._rows = array("i")

    def _add_operand(self, *, operand: str) -> None:
        """Cut an operand as openpyxl's `Translator.translate_range` reads one: a sheet's title, then a range, a cell or a name."""
        sheet_title, reference = cast("tuple[str, str]", Translator.strip_ws_name(operand))  # pyright: ignore[reportUnknownMemberType]
        cell = Translator.CELL_REF_RE.match(reference)
        if cell is None and ":" not in reference:
            # A name, which openpyxl writes without the sheet's title before it.
            self._add_text(text=reference)
            return
        self._add_text(text=sheet_title)
        if cell is not None:
            self._add_column(column=cell.group(1))
            self._add_row(row=cell.group(2))
        elif (row_range := Translator.ROW_RANGE_RE.match(reference)) is not None:
            self._add_row(row=row_range.group(1))
            self._add_text(text=":")
            self._add_row(row=row_range.group(2))
        elif (column_range := Translator.COL_RANGE_RE.match(reference)) is not None:
            self._add_column(column=column_range.group(1))
            self._add_text(text=":")
            self._add_column(column=column_range.group(2))
        else:
            for index, piece in enumerate(reference.split(":")):
                if index:
                    self._add_text(text=":")
                self._add_operand(operand=piece)

    def _add_column(self, *, column: str) -> None:
        if column.startswith("$"):
            self._add_text(text=column)
            return
        self._pieces.append("%s")
        self._columns.append(column_index_from_string(column))

    def _add_row(self, *, row: str) -> None:
        if row.startswith("$"):
            self._add_text(text=row)
            return
        self._pieces.append("%%d")
        self._rows.append(int(row))


def _moved_column(*, column: int, offset: int) -> str:
    try:
        return get_column_letter(column + offset)
    except ValueError as exc:
        msg = "Formula out of range"
        raise TranslatorError(msg) from exc
