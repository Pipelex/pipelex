"""Opens a workbook for the spreadsheet reader: openpyxl's own load, held to `[runtime.table_reading]` while it expands the file.

A few bytes of a workbook can stand for many cells or much text: a merged range, a link over a range, a formula shared by
the cells it fills, a part several others name. openpyxl writes them all out as it loads, so the limits are applied here,
before each expansion, and what the reader has no use for is not loaded: pictures, charts, comments, pivot tables, links
to other workbooks, print areas and print titles. What is loaded reads as openpyxl reads it.

This module needs `openpyxl`, which the optional `tabular` extra installs: `pipelex.tools.tabular.xlsx_codec`, its one user,
imports it only where it is installed.
"""

import io
import zipfile
from functools import cached_property
from typing import IO, TYPE_CHECKING, Any, cast

from mthds.protocol.problem.registry import InputTooLargeUnit
from openpyxl.packaging.relationship import RelationshipList, get_dependents, get_rels_path  # pyright: ignore[reportUnknownVariableType]
from openpyxl.reader.excel import ExcelReader
from openpyxl.styles.numbers import BUILTIN_FORMATS, NumberFormatList, is_date_format, is_timedelta_format
from openpyxl.utils.cell import coordinate_to_tuple, get_column_letter, range_boundaries
from openpyxl.worksheet._reader import FORMULA_TAG, WorkSheetParser, WorksheetReader  # ruff: ignore[import-private-name]
from openpyxl.worksheet.table import Table
from openpyxl.xml.constants import ARC_STYLE
from openpyxl.xml.functions import fromstring, localname, tostring
from typing_extensions import override

from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work
from pipelex.tools.tabular.exceptions import CsvReadError, TableTooLargeError
from pipelex.tools.tabular.filled_formula import FilledFormula
from pipelex.tools.tabular.table_reading_config import TableReadingConfig
from pipelex.tools.tabular.table_records import sentence_subject

if TYPE_CHECKING:
    from openpyxl.workbook.workbook import Workbook
    from openpyxl.worksheet.worksheet import Worksheet

# The reserved names the reader has no use for, which openpyxl searches by patterns whose cost is the square of a name's length.
_PRINT_NAMES = frozenset({"Print_Area", "Print_Titles"})

# The number formats that stand for a file's own ones: a duration's, a date's, and any other number's.
_DURATION_FORMAT = "[h]:mm:ss"
_DATE_FORMAT = "yyyy-mm-dd"

# How much more formula text a workbook fills its cells with between two questions to the work policy.
_FORMULA_BYTES_BETWEEN_QUESTIONS = 100_000


def load_bounded_workbook(*, raw_bytes: bytes, data_only: bool, writes_shared_formulas: bool, limits: TableReadingConfig, subject: str) -> "Workbook":
    """Open a workbook's bytes as `openpyxl.load_workbook` does, refusing one that expands past the limits.

    Args:
        raw_bytes: The workbook's bytes, whose parts the caller has checked against `max_workbook_uncompressed_bytes`.
        data_only: Whether a formula cell reads as the value the file stores for it, rather than as its formula.
        writes_shared_formulas: Whether a cell sharing another's formula gets that formula's text, moved to the cell. Without
            it, the cell is a formula cell whose text is `=` alone.
        limits: How many cells, and how much text, the workbook may expand to.
        subject: How messages name the workbook.

    Raises:
        CsvReadError: Two sheets of the workbook are the same part of its file.
        TableTooLargeError: The merged and linked ranges cover more cells than `max_table_cells`, or the shared formulas
            hold more text, once written in each cell, than `max_workbook_uncompressed_bytes`.
        WorkRefusedError: The work policy refuses the text of the shared formulas.
        ValueError, KeyError, OSError, SyntaxError, zipfile.BadZipFile: What openpyxl raises on a file it cannot open.
    """
    expansion = _Expansion(limits=limits, subject=subject)
    reader = _BoundedExcelReader(
        raw_bytes=raw_bytes, data_only=data_only, writes_shared_formulas=writes_shared_formulas, expansion=expansion, subject=subject
    )
    reader.read()
    expansion.ask_for_all_formulas()
    return reader.wb


class _Expansion:
    """What a load has expanded so far: the cells of merged and linked ranges, and the text of shared formulas."""

    def __init__(self, *, limits: TableReadingConfig, subject: str) -> None:
        self._limits = limits
        self._subject = subject
        self._nb_cells = 0
        self._nb_formula_bytes = 0
        self._next_question_bytes = 0

    def add_cells(self, *, nb_cells: int) -> None:
        self._nb_cells += nb_cells
        if self._nb_cells > self._limits.max_table_cells:
            msg = (
                f"The merged cells and the links of {self._subject} cover {self._nb_cells} cells, more than the {self._limits.max_table_cells} "
                "a table is read with ([runtime.table_reading] max_table_cells): merge or link only the cells that hold data."
            )
            raise TableTooLargeError(msg, limit=self._limits.max_table_cells, size=self._nb_cells, unit=InputTooLargeUnit.CELLS)

    def ask_for_formula(self, *, nb_bytes: int) -> None:
        """Ask the work policy, every so much text, whether a formula of about `nb_bytes` bytes may be written in one more cell.

        Raises:
            WorkRefusedError: The work policy refuses the formulas written so far with this one.
        """
        nb_formula_bytes = self._nb_formula_bytes + nb_bytes
        if nb_formula_bytes >= self._next_question_bytes:
            check_work(place=WorkPlace.FILLED_FORMULAS, amounts={WorkMeasure.BYTES: nb_formula_bytes})
            self._next_question_bytes = nb_formula_bytes + _FORMULA_BYTES_BETWEEN_QUESTIONS

    def ask_for_all_formulas(self) -> None:
        """Ask the work policy about the formulas written in all, once the last one is.

        Raises:
            WorkRefusedError: The work policy refuses them.
        """
        if self._nb_formula_bytes:
            check_work(place=WorkPlace.FILLED_FORMULAS, amounts={WorkMeasure.BYTES: self._nb_formula_bytes})

    def add_formula(self, *, nb_bytes: int) -> None:
        self._nb_formula_bytes += nb_bytes
        max_bytes = self._limits.max_workbook_uncompressed_bytes
        if self._nb_formula_bytes > max_bytes:
            msg = (
                f"{sentence_subject(subject=self._subject)} fills formulas across cells, which hold {self._nb_formula_bytes} bytes or more once "
                f"written in each cell, more than the {max_bytes} a workbook is read with ([runtime.table_reading] max_workbook_uncompressed_bytes)."
            )
            raise TableTooLargeError(msg, limit=max_bytes, size=self._nb_formula_bytes, unit=InputTooLargeUnit.BYTES)


class _WorkbookPackage:
    """The archive a workbook's reader has opened, whose styles are read with a plain number format in place of each of the file's own."""

    def __init__(self, *, archive: zipfile.ZipFile) -> None:
        self._archive = archive
        self.filename = archive.filename

    # openpyxl calls these two with the part's name alone, by position.
    def read(self, name: str) -> bytes:  # kw-only: ignore
        content = self._archive.read(name)
        return _with_plain_number_formats(styles=content) if name == ARC_STYLE else content

    def open(self, name: str) -> IO[bytes]:  # kw-only: ignore
        return self._archive.open(name)

    def close(self) -> None:
        self._archive.close()


def _with_plain_number_formats(*, styles: bytes) -> bytes:
    """A workbook's styles, each number format of its own replaced by a short one telling the same kind of value.

    openpyxl searches the whole format again for each cell style using it, and the reader needs only what the search
    tells: whether a number is a date or a duration.
    """
    # openpyxl's types do not describe the elements its own functions parse, nor the bytes `tostring` returns.
    stylesheet = cast("Any", fromstring(styles))
    for position, child in enumerate(list(stylesheet)):
        if localname(child) != "numFmts":
            continue
        number_formats = cast("Any", NumberFormatList.from_tree(child))
        for number_format in number_formats.numFmt:
            number_format.formatCode = _plain_number_format(format_code=number_format.formatCode)
        stylesheet[position] = number_formats.to_tree("numFmts")
    return cast("bytes", tostring(stylesheet))


def _plain_number_format(*, format_code: str) -> str:
    # openpyxl looks for a date's letters in the first section of the format alone, out of its texts and its brackets. A
    # bracket nothing closes makes it search to the end of the section, and is written as another mark, which tells the same.
    first_section = format_code.split(";", maxsplit=1)[0]
    closed_part, last_closing_bracket, open_part = first_section.rpartition("]")
    if not is_date_format(closed_part + last_closing_bracket + open_part.replace("[", "(")):
        return BUILTIN_FORMATS[0]
    return _DURATION_FORMAT if is_timedelta_format(format_code) else _DATE_FORMAT


class _BoundedExcelReader(ExcelReader):
    """openpyxl's reader, which loads the cells, the Tables and the names of a workbook, and nothing a sheet shows beside them."""

    def __init__(self, *, raw_bytes: bytes, data_only: bool, writes_shared_formulas: bool, expansion: _Expansion, subject: str) -> None:
        super().__init__(io.BytesIO(raw_bytes), data_only=data_only, keep_links=False)
        # openpyxl's types ask for a `ZipFile`, of which its reader calls these methods alone.
        self.archive = cast("Any", _WorkbookPackage(archive=self.archive))
        self._writes_shared_formulas = writes_shared_formulas
        self._expansion = expansion
        self._subject = subject

    @override
    def read_workbook(self) -> None:
        super().read_workbook()
        # openpyxl's types leave out this attribute of its parser.
        defined_names = cast("Any", self.parser).defined_names
        defined_names.definedName = [defined_name for defined_name in defined_names.definedName if defined_name.is_reserved not in _PRINT_NAMES]

    @override
    def read_worksheets(self) -> None:
        """Load each sheet once: its cells and its Tables, a chart sheet keeping only its place among the sheets.

        Raises:
            CsvReadError: Two sheets are the same part of the file, which no spreadsheet program writes.
        """
        part_names = frozenset(self.valid_files)
        read_part_names: set[str] = set()
        for sheet, relationship in self.parser.find_sheets():
            part_name = str(relationship.Target)
            if part_name not in part_names:
                continue
            if part_name in read_part_names:
                msg = f"Could not open {self._subject} as an Excel workbook (.xlsx): two of its sheets are the same part of the file."
                raise CsvReadError(msg)
            read_part_names.add(part_name)
            if "chartsheet" in relationship.Type:
                self.wb.create_chartsheet(sheet.name)
                continue
            worksheet = self.wb.create_sheet(sheet.name)
            relationships_part_name = str(get_rels_path(part_name))  # pyright: ignore[reportUnknownArgumentType]
            relationships = get_dependents(self.archive, relationships_part_name) if relationships_part_name in part_names else RelationshipList()
            # Where openpyxl's own reader of the sheet looks up the links and the Tables the sheet names.
            worksheet._rels = relationships  # pyright: ignore[reportPrivateUsage]  # ruff: ignore[private-member-access]
            with self.archive.open(part_name) as source:
                worksheet_reader = _BoundedWorksheetReader(
                    worksheet=worksheet,
                    source=source,
                    shared_strings=self.shared_strings,
                    data_only=self.data_only,
                    writes_shared_formulas=self._writes_shared_formulas,
                    expansion=self._expansion,
                )
                worksheet_reader.bind_all()
            for table_part_name in worksheet_reader.tables:
                worksheet.add_table(Table.from_tree(cast("Any", fromstring(self.archive.read(table_part_name)))))
            worksheet.sheet_state = sheet.state


class _BoundedWorksheetReader(WorksheetReader):
    """openpyxl's reader of one sheet, which counts the cells of a merged or linked range before making them."""

    def __init__(
        self,
        *,
        worksheet: "Worksheet",
        source: Any,
        shared_strings: list[str],
        data_only: bool,
        writes_shared_formulas: bool,
        expansion: _Expansion,
    ) -> None:
        super().__init__(worksheet, source, shared_strings, data_only, rich_text=False)
        self._expansion = expansion
        self.parser = _BoundedSheetParser(
            source=source,
            shared_strings=shared_strings,
            data_only=data_only,
            epoch=self.parser.epoch,
            date_formats=self.parser.date_formats,
            timedelta_formats=self.parser.timedelta_formats,
            writes_shared_formulas=writes_shared_formulas,
            expansion=expansion,
        )

    @override
    def bind_merged_cells(self) -> None:
        if self.parser.merged_cells:
            for merged_range in self.parser.merged_cells.mergeCell:
                self._expansion.add_cells(nb_cells=merged_range.size["rows"] * merged_range.size["columns"])
        super().bind_merged_cells()

    @override
    def bind_hyperlinks(self) -> None:
        links = self.parser.hyperlinks.hyperlink
        if any(":" in link.ref for link in links):
            self._bound_linked_ranges(links=links)
        super().bind_hyperlinks()

    def _bound_linked_ranges(self, *, links: Any) -> None:
        """Count the cells of each linked range, and write whole columns and rows as the cells they reach.

        openpyxl takes whole columns down to the sheet's last row, and whole rows across to its last column, searching the
        sheet's cells for it at each link. It is searched for once here, then follows the cells each link adds to the sheet.

        Raises:
            TableTooLargeError: The merged and linked ranges cover more cells than the limit.
            ValueError: A link's reference is no cell nor range.
        """
        last_row, last_column = self.ws.max_row, self.ws.max_column
        for link in links:
            min_column, min_row, max_column, max_row = range_boundaries(link.ref)
            first_cell = (min_row or 1, min_column or 1)
            last_cell = (max_row or last_row, max_column or last_column)
            nb_rows = max(last_cell[0] - first_cell[0] + 1, 0)
            nb_columns = max(last_cell[1] - first_cell[1] + 1, 0)
            if ":" in link.ref:
                # openpyxl goes through each row even where the last column is written first and the row holds no cell.
                self._expansion.add_cells(nb_cells=nb_rows * max(nb_columns, 1))
                link.ref = f"{get_column_letter(first_cell[1])}{first_cell[0]}:{get_column_letter(last_cell[1])}{last_cell[0]}"
            if nb_rows and nb_columns:
                last_row, last_column = max(last_row, last_cell[0]), max(last_column, last_cell[1])


class _SharedFormula:
    """A formula several cells share: its text and the cell that states it."""

    def __init__(self, *, text: str, row: int, column: int) -> None:
        self.text = text
        self.row = row
        self.column = column
        # The formula ready to be written in other cells, once one of them asks for it.
        self.filled_formula: FilledFormula | None = None

    @cached_property
    def nb_bytes(self) -> int:
        """The size of the text, measured once, when the first of the other cells asks for it."""
        return _nb_bytes_of(text=self.text)


class _BoundedSheetParser(WorkSheetParser):
    """openpyxl's parser of a sheet, which counts the text of a formula several cells share as it writes it in each."""

    def __init__(
        self,
        *,
        source: Any,
        shared_strings: list[str],
        data_only: bool,
        epoch: Any,
        date_formats: Any,
        timedelta_formats: Any,
        writes_shared_formulas: bool,
        expansion: _Expansion,
    ) -> None:
        super().__init__(source, shared_strings, data_only, epoch, date_formats, timedelta_formats)
        self._writes_shared_formulas = writes_shared_formulas
        self._expansion = expansion
        # Each formula cells share, by the index they name it with.
        self._shared_formulas: dict[str | None, _SharedFormula] = {}
        # The formulas written in several cells, by their text: each is read once, however many others are written between its cells.
        self._filled_formulas: dict[str, FilledFormula] = {}

    @override
    def parse_formula(self, element: Any) -> Any:
        formula = element.find(FORMULA_TAG)
        if formula.get("t") != "shared":
            return super().parse_formula(element)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        address = element.get("r")
        row, column = coordinate_to_tuple(address) if address else (self.row_counter, self.col_counter)
        shared_index = formula.get("si")
        shared = self._shared_formulas.get(shared_index)
        if shared is None:
            text = f"={formula.text or ''}"
            if text != "=":
                self._shared_formulas[shared_index] = _SharedFormula(text=text, row=row, column=column)
            return text
        if not self._writes_shared_formulas:
            return "="
        self._expansion.ask_for_formula(nb_bytes=shared.nb_bytes)
        if shared.filled_formula is None:
            shared.filled_formula = self._filled_formula_of(formula=shared.text)
        moved_text = shared.filled_formula.moved(row_offset=row - shared.row, column_offset=column - shared.column)
        self._expansion.add_formula(nb_bytes=_nb_bytes_of(text=moved_text))
        return moved_text

    def _filled_formula_of(self, *, formula: str) -> FilledFormula:
        """The formula ready to be written in other cells, kept for the next cells of the sheet it fills."""
        filled_formula = self._filled_formulas.get(formula)
        if filled_formula is None:
            filled_formula = self._filled_formulas[formula] = FilledFormula(formula=formula)
        return filled_formula


def _nb_bytes_of(*, text: str) -> int:
    return len(text) if text.isascii() else len(text.encode())
