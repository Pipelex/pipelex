"""The reader's own load of a workbook: it reads as openpyxl's does, and what it expands to is held to the reading limits."""

import io
import re
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import openpyxl
import pytest
from mthds.protocol.problem.registry import InputTooLargeUnit
from openpyxl.formula.translate import Translator, TranslatorError
from openpyxl.styles import stylesheet
from openpyxl.styles.numbers import BUILTIN_FORMATS, is_date_format, is_timedelta_format
from openpyxl.worksheet.worksheet import Worksheet
from pytest_mock import MockerFixture

from pipelex.cogt.doc_gen.sheet_range import SheetRange
from pipelex.cogt.doc_gen.template_input_format import office_format_of_zip
from pipelex.config import TABLE_READING_FALLBACK
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.work_policy import WorkMeasure, WorkPlace
from pipelex.tools.tabular import xlsx_loader
from pipelex.tools.tabular.exceptions import CsvReadError, TableTooLargeError
from pipelex.tools.tabular.filled_formula import FilledFormula
from pipelex.tools.tabular.table_reading_config import TableReadingConfig
from pipelex.tools.tabular.table_records import RawTable, TableBinding
from pipelex.tools.tabular.table_selector import TableSelector
from pipelex.tools.tabular.xlsx_codec import is_xlsx_archive, read_xlsx_raw_table
from pipelex.tools.tabular.xlsx_loader import load_bounded_workbook
from tests.helpers.recording_work_policy import recording_work_policy
from tests.helpers.xlsx_workbooks import sheet_workbook, single_table_workbook, with_part_rewritten
from tests.unit.pipelex.tools.tabular.test_formula_operands import FORMULAS
from tests.unit.pipelex.tools.tabular.test_xlsx_ordinary_workbooks import SUBJECT, decorated_workbook

FIRST_SHEET = "xl/worksheets/sheet1.xml"
SAVED_WORKBOOKS = sorted(Path("tests/data/workbooks").glob("*/*.xlsx"))

NUMBER_FORMATS = [
    *BUILTIN_FORMATS.values(),
    "[$-40C]d\\ mmmm\\ yyyy;@",
    '#,##0.00\\ [$€-40C];[Red]"-"#,##0.00',
    "[hh]:mm:ss",
    "[mm]:ss.00",
    "[ss]",
    '0" days"',
    '0.0"[h]"',
    "0\\d",
    "\\[0\\]",
    "\\[yyyy",
    '0"["',
    "[Red]yyyy;[Blue]0",
    "0;yyyy",
    "[[Red]d",
    "",
]

MOVED_REFERENCES = [
    "B2",
    "$B2",
    "B$2",
    "$B$2",
    "b2",
    "2:4",
    "$2:4",
    "B:D",
    "$B:D",
    "B2:C$9",
    "B2:C3:D4",
    "Sales!B2",
    "'Sales in %'!B:D",
    "'It''s Q1'!$B2",
    "[1]Sheet1!B2",
    "Total",
    "Sales!Total",
]


def _load(*, raw_bytes: bytes, data_only: bool, writes_shared_formulas: bool = True) -> openpyxl.Workbook:
    return load_bounded_workbook(
        raw_bytes=raw_bytes, data_only=data_only, writes_shared_formulas=writes_shared_formulas, limits=TABLE_READING_FALLBACK, subject=SUBJECT
    )


def _content(*, workbook: openpyxl.Workbook) -> dict[str, Any]:
    """All the spreadsheet reader and its range finder read of a workbook."""
    return {
        "names": {name: defined_name.attr_text for name, defined_name in workbook.defined_names.items()},
        "sheets": workbook.sheetnames,
        "worksheets": [
            {
                "title": worksheet.title,
                "state": worksheet.sheet_state,
                "cells": {
                    cell.coordinate: (getattr(cell.value, "text", cell.value), cell.data_type)
                    for row in worksheet.iter_rows()
                    for cell in row
                    if cell.value is not None
                },
                "merges": sorted(str(merged_range) for merged_range in worksheet.merged_cells.ranges),
                "tables": {table.displayName: table.ref for table in worksheet.tables.values()},
                "filter": worksheet.auto_filter.ref,
                "names": {name: defined_name.attr_text for name, defined_name in worksheet.defined_names.items()},
            }
            for worksheet in workbook.worksheets
        ],
    }


def _with_sheet_elements(*, raw_bytes: bytes, elements: str) -> bytes:
    """The workbook with `elements` written after the first sheet's rows."""
    return with_part_rewritten(
        xlsx_bytes=raw_bytes, part_name=FIRST_SHEET, rewrite=lambda content: content.replace(b"</sheetData>", b"</sheetData>" + elements.encode())
    )


def _with_filled_formula(*, raw_bytes: bytes, formula: str, nb_cells: int) -> bytes:
    """The workbook whose cells G20 and down hold one formula, filled down from the first."""
    cells = f'<row r="20"><c r="G20"><f t="shared" ref="G20:G{19 + nb_cells}" si="0">{formula}</f><v>1</v></c></row>'
    cells += "".join(f'<row r="{row}"><c r="G{row}"><f t="shared" si="0"/><v>1</v></c></row>' for row in range(21, 20 + nb_cells))
    return with_part_rewritten(
        xlsx_bytes=raw_bytes, part_name=FIRST_SHEET, rewrite=lambda content: content.replace(b"</sheetData>", cells.encode() + b"</sheetData>")
    )


def _read(*, raw_bytes: bytes, limits: TableReadingConfig, table_selector: TableSelector | None = None) -> RawTable:
    return read_xlsx_raw_table(
        raw_bytes=raw_bytes, table_selector=table_selector or TableSelector(), binding=TableBinding.STEP, limits=limits, subject=SUBJECT
    )


def _declared_size(*, raw_bytes: bytes) -> int:
    return sum(info.file_size for info in zipfile.ZipFile(io.BytesIO(raw_bytes)).infolist())


class TestXlsxLoader:
    @pytest.mark.parametrize("data_only", [True, False])
    @pytest.mark.parametrize("path", SAVED_WORKBOOKS, ids=lambda path: f"{path.parent.name}-{path.stem}")
    def test_a_workbook_saved_by_an_office_program_loads_as_openpyxl_loads_it(self, path: Path, data_only: bool) -> None:
        raw_bytes = path.read_bytes()
        loaded = _load(raw_bytes=raw_bytes, data_only=data_only)
        assert _content(workbook=loaded) == _content(workbook=openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=data_only))

    @pytest.mark.parametrize("data_only", [True, False])
    def test_a_workbook_carrying_pictures_links_and_print_settings_loads_as_openpyxl_loads_it(self, data_only: bool) -> None:
        raw_bytes = decorated_workbook(has_table=True)
        loaded = _load(raw_bytes=raw_bytes, data_only=data_only)
        assert _content(workbook=loaded) == _content(workbook=openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=data_only))

    @pytest.mark.parametrize("formula", [formula for formula in FORMULAS if len(formula) > 1 and "\n" not in formula])
    def test_a_filled_formula_is_moved_as_openpyxl_moves_it(self, formula: str) -> None:
        escaped = formula.removeprefix("=").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        workbook = _load(raw_bytes=_with_filled_formula(raw_bytes=sheet_workbook(cells={"A1": "item"}), formula=escaped, nb_cells=3), data_only=False)

        moved = workbook.worksheets[0]["G22"]

        assert moved.data_type == "f"
        assert moved.value == cast("Any", Translator(formula, origin="G20")).translate_formula("G22")

    @pytest.mark.parametrize("reference", MOVED_REFERENCES)
    @pytest.mark.parametrize(("row_offset", "column_offset"), [(0, 0), (4, 0), (0, 27), (3, 2), (-1, 0), (0, -1), (0, 16_383)])
    def test_a_reference_is_moved_as_openpyxl_moves_it(self, reference: str, row_offset: int, column_offset: int) -> None:
        def moved_or_refused(move: Callable[[], str]) -> str:
            try:
                return move()
            except TranslatorError:
                return "out of the sheet"

        filled_formula = FilledFormula(formula=f"=1+{reference}")
        # Written for another cell first, as a formula filled across several is.
        assert filled_formula.moved(row_offset=1, column_offset=1).startswith("=1+")
        assert moved_or_refused(lambda: filled_formula.moved(row_offset=row_offset, column_offset=column_offset)) == moved_or_refused(
            lambda: f"=1+{Translator.translate_range(reference, row_offset, column_offset)}"  # pyright: ignore[reportUnknownMemberType]
        )

    def test_a_formula_is_read_once_for_all_the_cells_it_fills(self, mocker: MockerFixture) -> None:
        prepare = mocker.patch.object(xlsx_loader, "FilledFormula", side_effect=FilledFormula)
        workbook = _load(
            raw_bytes=_with_filled_formula(raw_bytes=sheet_workbook(cells={"A1": "item"}), formula="B20*2", nb_cells=50), data_only=False
        )

        assert workbook.worksheets[0]["G69"].value == "=B69*2"
        prepare.assert_called_once_with(formula="=B20*2")

    def test_the_work_policy_is_asked_as_a_formula_is_filled(self) -> None:
        formula = "SUM(" + ",".join(f"B{row}" for row in range(1, 2_001)) + ")"
        raw_bytes = _with_filled_formula(raw_bytes=sheet_workbook(cells={"A1": "item"}), formula=formula, nb_cells=100)

        with recording_work_policy(limits={WorkPlace.FILLED_FORMULAS: 500_000}, limited_measure=WorkMeasure.BYTES) as policy:
            worksheet = _load(
                raw_bytes=_with_filled_formula(raw_bytes=sheet_workbook(cells={"A1": "item"}), formula=formula, nb_cells=3), data_only=False
            ).worksheets[0]
            nb_written_bytes = sum(len(str(worksheet[address].value)) for address in ("G21", "G22"))
            assert policy.amounts_at(place=WorkPlace.FILLED_FORMULAS, measure=WorkMeasure.BYTES) == [len(formula) + 1, nb_written_bytes]
            with pytest.raises(WorkRefusedError):
                _load(raw_bytes=raw_bytes, data_only=False)

        amounts = policy.amounts_at(place=WorkPlace.FILLED_FORMULAS, measure=WorkMeasure.BYTES)[2:]
        assert amounts == sorted(amounts)
        assert 500_000 < amounts[-1] < 500_000 + 200_000

    def test_the_work_policy_is_asked_about_the_entries_of_an_archive_before_it_is_opened(self, mocker: MockerFixture) -> None:
        raw_bytes = single_table_workbook(header=["item"], rows=[["Rent"]])
        nb_entries = len(zipfile.ZipFile(io.BytesIO(raw_bytes)).namelist())
        open_archive = mocker.spy(zipfile, "ZipFile")

        with recording_work_policy(limits={WorkPlace.ARCHIVE_ENTRIES: nb_entries - 1}, limited_measure=WorkMeasure.ITEMS) as policy:
            with pytest.raises(WorkRefusedError):
                is_xlsx_archive(raw_bytes=raw_bytes)
            with pytest.raises(WorkRefusedError):
                _read(raw_bytes=raw_bytes, limits=TABLE_READING_FALLBACK)
            with pytest.raises(WorkRefusedError):
                office_format_of_zip(data=raw_bytes)

        open_archive.assert_not_called()
        assert policy.amounts_at(place=WorkPlace.ARCHIVE_ENTRIES, measure=WorkMeasure.ITEMS) == [nb_entries] * 3

    def test_a_filled_formula_can_be_left_unwritten(self) -> None:
        raw_bytes = _with_filled_formula(raw_bytes=sheet_workbook(cells={"A1": "item"}), formula="A1+1", nb_cells=3)

        worksheet = _load(raw_bytes=raw_bytes, data_only=False, writes_shared_formulas=False).worksheets[0]

        assert [(worksheet[address].value, worksheet[address].data_type) for address in ("G20", "G21")] == [("=A1+1", "f"), ("=", "f")]

    @pytest.mark.parametrize(
        ("elements", "expected_size"),
        [
            pytest.param('<mergeCells><mergeCell ref="J1:J30"/><mergeCell ref="K1:K21"/></mergeCells>', 51, id="merged-cells"),
            pytest.param('<hyperlinks><hyperlink ref="J1:K30" location="A1"/></hyperlinks>', 60, id="linked-cells"),
            pytest.param(
                '<mergeCells><mergeCell ref="J1:J30"/></mergeCells><hyperlinks><hyperlink ref="K1:K30" location="A1"/></hyperlinks>',
                60,
                id="merged-and-linked-cells",
            ),
            pytest.param('<hyperlinks><hyperlink ref="A1:Z2" location="A1"/></hyperlinks>', 52, id="linked-rows-of-cells"),
        ],
    )
    def test_merged_and_linked_cells_past_the_cell_limit_are_refused_before_they_are_made(
        self, mocker: MockerFixture, elements: str, expected_size: int
    ) -> None:
        raw_bytes = _with_sheet_elements(raw_bytes=single_table_workbook(header=["item"], rows=[["Paper"]]), elements=elements)
        limits = TableReadingConfig(max_workbook_uncompressed_bytes=10_000_000, max_table_cells=50)
        merge = mocker.spy(Worksheet, "_clean_merge_range")
        link = mocker.spy(Worksheet, "__getitem__")

        with pytest.raises(TableTooLargeError, match=r"The merged cells and the links of the workbook given for input 'budget' cover") as exc_info:
            _read(raw_bytes=raw_bytes, limits=limits)

        assert exc_info.value.problem_params() == {"input": None, "limit": 50, "size": expected_size, "unit": InputTooLargeUnit.CELLS}
        assert link.call_count == 0
        assert merge.call_count == (1 if "hyperlinks" in elements and "mergeCells" in elements else 0)

    def test_merged_and_linked_cells_within_the_cell_limit_are_read(self) -> None:
        links = '<hyperlink ref="K1:K10" location="A1"/>' + "".join(f'<hyperlink ref="L{row}" location="A1"/>' for row in range(1, 40))
        raw_bytes = _with_sheet_elements(
            raw_bytes=single_table_workbook(header=["item"], rows=[["Paper"]]),
            elements=f'<mergeCells><mergeCell ref="J1:J40"/></mergeCells><hyperlinks>{links}</hyperlinks>',
        )

        raw_table = _read(raw_bytes=raw_bytes, limits=TableReadingConfig(max_workbook_uncompressed_bytes=10_000_000, max_table_cells=50))

        assert [row.cells for row in raw_table.rows] == [["Paper"]]

    @pytest.mark.parametrize("reference", ["J:K", "J:L", "5:200"])
    def test_a_link_over_whole_columns_or_rows_loads_as_openpyxl_loads_it(self, reference: str) -> None:
        raw_bytes = _with_sheet_elements(
            raw_bytes=single_table_workbook(header=["item"], rows=[["Paper"]]),
            elements=f'<hyperlinks><hyperlink ref="{reference}" location="Expenses!A1"/></hyperlinks>',
        )

        assert [row.cells for row in _read(raw_bytes=raw_bytes, limits=TABLE_READING_FALLBACK).rows] == [["Paper"]]
        loaded = _load(raw_bytes=raw_bytes, data_only=True)
        assert _content(workbook=loaded) == _content(workbook=openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True))

    @pytest.mark.parametrize("reference", ["J:J", "5:5"])
    def test_a_sheet_with_a_link_over_one_whole_column_or_row_is_read(self, reference: str) -> None:
        raw_bytes = _with_sheet_elements(
            raw_bytes=single_table_workbook(header=["item"], rows=[["Paper"]]),
            elements=f'<hyperlinks><hyperlink ref="{reference}" location="Expenses!A1"/></hyperlinks>',
        )

        assert [row.cells for row in _read(raw_bytes=raw_bytes, limits=TABLE_READING_FALLBACK).rows] == [["Paper"]]

    def test_the_cells_of_a_sheet_are_searched_once_for_its_extent_whatever_its_links(self, mocker: MockerFixture) -> None:
        links = "".join(f'<hyperlink ref="{row}:{row + 1}" location="A1"/>' for row in range(1, 40, 2))
        raw_bytes = _with_sheet_elements(raw_bytes=sheet_workbook(cells={"A1": "item"}), elements=f"<hyperlinks>{links}</hyperlinks>")
        search = mocker.patch.object(Worksheet, "max_column", new_callable=mocker.PropertyMock, return_value=1)

        _load(raw_bytes=raw_bytes, data_only=True)

        assert search.call_count == 1

    @pytest.mark.parametrize(
        ("links", "expected_size"),
        [
            pytest.param('<hyperlink ref="A40" location="A1"/><hyperlink ref="J:K" location="A1"/>', 80, id="columns-down-to-a-linked-cell"),
            pytest.param('<hyperlink ref="Z1" location="A1"/><hyperlink ref="5:7" location="A1"/>', 78, id="rows-across-to-a-linked-cell"),
        ],
    )
    def test_a_link_over_whole_columns_or_rows_counts_the_cells_the_sheet_has_by_then(self, links: str, expected_size: int) -> None:
        raw_bytes = _with_sheet_elements(
            raw_bytes=single_table_workbook(header=["item"], rows=[["Paper"]]), elements=f"<hyperlinks>{links}</hyperlinks>"
        )

        with pytest.raises(TableTooLargeError) as exc_info:
            _read(raw_bytes=raw_bytes, limits=TableReadingConfig(max_workbook_uncompressed_bytes=10_000_000, max_table_cells=50))

        assert exc_info.value.size == expected_size

    @pytest.mark.parametrize("reference", ["K1:J60", "K:J", "60:1", "K60:J1"])
    def test_a_link_whose_last_column_or_row_comes_first_loads_as_openpyxl_loads_it(self, reference: str) -> None:
        raw_bytes = _with_sheet_elements(
            raw_bytes=single_table_workbook(header=["item"], rows=[["Paper"]]),
            elements=f'<hyperlinks><hyperlink ref="{reference}" location="Expenses!A1"/></hyperlinks>',
        )

        loaded = _load(raw_bytes=raw_bytes, data_only=True)

        assert _content(workbook=loaded) == _content(workbook=openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True))

    def test_the_rows_of_a_link_whose_last_column_comes_first_are_counted(self) -> None:
        raw_bytes = _with_sheet_elements(
            raw_bytes=single_table_workbook(header=["item"], rows=[["Paper"]]),
            elements='<hyperlinks><hyperlink ref="K1:J60" location="A1"/></hyperlinks>',
        )

        with pytest.raises(TableTooLargeError) as exc_info:
            _read(raw_bytes=raw_bytes, limits=TableReadingConfig(max_workbook_uncompressed_bytes=10_000_000, max_table_cells=50))

        assert exc_info.value.size == 60

    def test_long_formulas_filled_side_by_side_are_each_read_once(self, mocker: MockerFixture) -> None:
        prepare = mocker.patch.object(xlsx_loader, "FilledFormula", side_effect=FilledFormula)
        texts = {"G": "SUM(" + "A1,A1," * 100_000 + "A1)", "H": "SUM(" + "B1,B1," * 100_000 + "B1)"}
        cells = "".join(
            f'<row r="{row}">'
            + "".join(f'<c r="{column}{row}"><f t="shared" si="{column}">{text if row == 20 else ""}</f></c>' for column, text in texts.items())
            + "</row>"
            for row in range(20, 24)
        )
        raw_bytes = with_part_rewritten(
            xlsx_bytes=sheet_workbook(cells={"A1": "item"}),
            part_name=FIRST_SHEET,
            rewrite=lambda content: content.replace(b"</sheetData>", cells.encode() + b"</sheetData>"),
        )

        worksheet = _load(raw_bytes=raw_bytes, data_only=False).worksheets[0]

        assert [str(worksheet[address].value)[-6:] for address in ("G23", "H23")] == ["A4,A4)", "B4,B4)"]
        assert prepare.call_count == 2

    def test_a_formula_is_measured_once_for_all_the_cells_it_fills(self, mocker: MockerFixture) -> None:
        measure = mocker.spy(xlsx_loader, "_nb_bytes_of")
        # openpyxl writes a name without the sheet's title before it, so the text written in each cell is the name alone.
        formula = f"'{'é' * 1_000}'!rate"

        with recording_work_policy() as policy:
            worksheet = _load(
                raw_bytes=_with_filled_formula(raw_bytes=sheet_workbook(cells={"A1": "item"}), formula=formula, nb_cells=50), data_only=False
            ).worksheets[0]

        assert worksheet["G69"].value == "=rate"
        assert [call.kwargs["text"] for call in measure.call_args_list] == [f"={formula}", *["=rate"] * 49]
        nb_formula_bytes = len(f"={formula}".encode())
        assert policy.amounts_at(place=WorkPlace.FILLED_FORMULAS, measure=WorkMeasure.BYTES) == [nb_formula_bytes, 49 * len("=rate")]

    def test_the_text_of_a_filled_formula_is_counted_in_bytes(self) -> None:
        raw_bytes = _with_filled_formula(
            raw_bytes=sheet_workbook(cells={"A1": "item", "A2": "Paper"}), formula=f'"{"é" * 1000}"&amp;A1', nb_cells=101
        )

        with pytest.raises(TableTooLargeError) as exc_info:
            _read(
                raw_bytes=raw_bytes,
                table_selector=TableSelector(sheet_range=SheetRange()),
                limits=TableReadingConfig(max_workbook_uncompressed_bytes=150_000, max_table_cells=50),
            )

        assert exc_info.value.unit == InputTooLargeUnit.BYTES

    def test_the_archive_of_a_workbook_is_opened_once_by_a_load(self, mocker: MockerFixture) -> None:
        raw_bytes = sheet_workbook(cells={"A1": "item"})
        open_archive = mocker.spy(zipfile.ZipFile, "__init__")

        _load(raw_bytes=raw_bytes, data_only=True)

        assert open_archive.call_count == 1

    def test_a_filled_formula_is_held_to_the_workbook_size_once_written_in_each_cell(self) -> None:
        cells = {"A1": "item", "B1": "amount", "A2": "Paper", "B2": 2}
        formula = "+".join(["A1"] * 200)
        raw_bytes = _with_filled_formula(raw_bytes=sheet_workbook(cells=cells), formula=formula, nb_cells=101)
        max_bytes = _declared_size(raw_bytes=raw_bytes)
        assert max_bytes < 100 * len(formula)
        table_selector = TableSelector(sheet_range=SheetRange())

        with pytest.raises(
            TableTooLargeError, match=r"fills formulas across cells, which hold \d+ bytes or more once written in each cell"
        ) as exc_info:
            _read(
                raw_bytes=raw_bytes,
                table_selector=table_selector,
                limits=TableReadingConfig(max_workbook_uncompressed_bytes=max_bytes, max_table_cells=50),
            )
        assert exc_info.value.unit == InputTooLargeUnit.BYTES
        assert exc_info.value.limit == max_bytes < exc_info.value.size

        limits = TableReadingConfig(max_workbook_uncompressed_bytes=1_000_000, max_table_cells=50)
        assert [row.cells for row in _read(raw_bytes=raw_bytes, table_selector=table_selector, limits=limits).rows] == [["Paper", 2]]

    def test_a_table_beside_a_long_filled_formula_is_read_and_its_uncached_formulas_told(self) -> None:
        """A Table's read asks only which cells hold a formula, so the text of none is written."""
        raw_bytes = _with_filled_formula(
            raw_bytes=single_table_workbook(header=["item", "amount"], rows=[["Paper", "=1+1"]]), formula="+".join(["A1"] * 200), nb_cells=101
        )
        limits = TableReadingConfig(max_workbook_uncompressed_bytes=_declared_size(raw_bytes=raw_bytes), max_table_cells=50)

        raw_table = _read(raw_bytes=raw_bytes, limits=limits)

        assert [row.cells for row in raw_table.rows] == [["Paper", None]]
        assert raw_table.uncached_formula_columns == frozenset({1})

    def test_a_workbook_whose_sheets_are_one_part_is_refused(self) -> None:
        def repeat_the_sheet(content: bytes) -> bytes:
            sheet = re.search(rb"<sheet [^>]*/>", content)
            assert sheet is not None
            return content.replace(sheet[0], sheet[0] + sheet[0].replace(b'name="Expenses"', b'name="Copy"'))

        raw_bytes = with_part_rewritten(xlsx_bytes=sheet_workbook(cells={"A1": "item"}), part_name="xl/workbook.xml", rewrite=repeat_the_sheet)

        with pytest.raises(CsvReadError, match=r"two of its sheets are the same part of the file"):
            _read(raw_bytes=raw_bytes, limits=TABLE_READING_FALLBACK, table_selector=TableSelector(sheet_range=SheetRange(sheet="Expenses")))

    def test_only_the_parts_the_reader_uses_are_opened(self, mocker: MockerFixture) -> None:
        raw_bytes = decorated_workbook(has_table=True)
        open_part = mocker.spy(zipfile.ZipFile, "open")

        _load(raw_bytes=raw_bytes, data_only=True)

        opened = [str(getattr(call.args[1], "filename", call.args[1])) for call in open_part.call_args_list]
        assert "xl/worksheets/sheet1.xml" in opened
        assert "xl/tables/table1.xml" in opened
        assert not [name for name in opened if re.search(r"media|drawing|chart|comment|externalLink|pivot", name)]
        assert len(opened) == len(set(opened))

    @pytest.mark.parametrize("format_code", NUMBER_FORMATS)
    def test_a_number_format_tells_the_same_kind_of_value_as_openpyxl_reads_in_it(self, mocker: MockerFixture, format_code: str) -> None:
        read_format = mocker.spy(stylesheet, "is_date_format")
        workbook = openpyxl.Workbook()
        worksheet = workbook.worksheets[0]
        worksheet["A1"] = 12
        worksheet["A1"].number_format = format_code or "General"
        buffer = io.BytesIO()
        workbook.save(buffer)

        cell = _load(raw_bytes=buffer.getvalue(), data_only=True).worksheets[0]["A1"]
        expected = openpyxl.load_workbook(io.BytesIO(buffer.getvalue()), data_only=True).worksheets[0]["A1"]

        assert (cell.value, cell.data_type) == (expected.value, expected.data_type)
        assert (cell.data_type == "d") == is_date_format(format_code)
        assert is_timedelta_format(cell.number_format) == (is_date_format(format_code) and is_timedelta_format(format_code))
        assert read_format.call_count

    def test_a_long_number_format_is_read_once_whatever_styles_use_it(self, mocker: MockerFixture) -> None:
        def write_styles(content: bytes) -> bytes:
            number_format = b'<numFmts count="1"><numFmt numFmtId="200" formatCode="' + b"0[" * 500 + b'yyyy"/></numFmts>'
            styles = b'<cellXfs count="3"><xf numFmtId="0"/><xf numFmtId="200"/><xf numFmtId="200"/></cellXfs>'
            content = re.sub(rb"<numFmts[^>]*/>", b"", content)
            content = re.sub(rb"<cellXfs.*?</cellXfs>", styles, content, flags=re.DOTALL)
            return re.sub(rb"(<styleSheet[^>]*>)", rb"\1" + number_format, content)

        raw_bytes = with_part_rewritten(
            xlsx_bytes=single_table_workbook(header=["item"], rows=[["Paper"]]), part_name="xl/styles.xml", rewrite=write_styles
        )
        read_format = mocker.spy(stylesheet, "is_date_format")

        _load(raw_bytes=raw_bytes, data_only=True)

        assert read_format.spy_return_list == [False, True, True]
        assert max(len(call.args[0]) for call in read_format.call_args_list) < 20

    @pytest.mark.parametrize(("name", "definition"), [("Print_Titles", "Expenses"), ("Print_Area", "Expenses"), ("Print_Titles", "Rows!$1:$1")])
    def test_print_names_change_nothing_to_the_rows_read(self, name: str, definition: str) -> None:
        def add_the_name(content: bytes) -> bytes:
            defined_name = f'<definedNames><definedName name="_xlnm.{name}" localSheetId="0">{definition}</definedName></definedNames>'
            return re.sub(rb"<definedNames\s*/>", b"", content).replace(b"</sheets>", b"</sheets>" + defined_name.encode())

        raw_bytes = with_part_rewritten(
            xlsx_bytes=single_table_workbook(header=["item"], rows=[["Paper"]]), part_name="xl/workbook.xml", rewrite=add_the_name
        )

        assert [row.cells for row in _read(raw_bytes=raw_bytes, limits=TABLE_READING_FALLBACK).rows] == [["Paper"]]

    def test_a_workbook_part_declaring_an_entity_is_refused_as_unreadable(self) -> None:
        raw_bytes = with_part_rewritten(
            xlsx_bytes=single_table_workbook(header=["item"], rows=[["Paper"]]),
            part_name=FIRST_SHEET,
            rewrite=lambda content: content.replace(b"<worksheet", b'<!DOCTYPE worksheet [<!ENTITY unit "each">]><worksheet', 1),
        )

        with pytest.raises(CsvReadError, match=r"^Could not open the workbook given for input 'budget' as an Excel workbook \(\.xlsx\): "):
            _read(raw_bytes=raw_bytes, limits=TABLE_READING_FALLBACK)
