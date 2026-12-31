"""The shared range finder: the sheet range's rules, a worksheet's one Table, and named ranges, on workbooks built in code."""

import sys
import time
from types import FrameType
from typing import Any

import pytest
from openpyxl.styles import Font
from openpyxl.worksheet.table import Table
from openpyxl.worksheet.worksheet import Worksheet

from pipelex.cogt.doc_gen import sheet_range as sheet_range_module
from pipelex.cogt.doc_gen.sheet_range import (
    RegionKind,
    SheetRange,
    SheetRegion,
    TotalsPlacement,
    cell_address,
    find_sheet_range,
    resolve_named_range,
    resolve_sheet_range,
    table_region,
)
from pipelex.tools.tabular.exceptions import TableRangeUnclearError, TableSelectionError
from tests.helpers.xlsx_workbooks import (
    add_table,
    empty_workbook,
    formula_workbook,
    sheet_workbook,
    value_workbook,
    with_cached_values,
    with_defined_name,
    workbook_bytes,
)

SUBJECT = "the workbook given for input 'expenses'"

# The standard's example: a title over a blank row, the header in row 3, two data rows, and a totals line.
EXAMPLE_CELLS: dict[str, Any] = {
    "A1": "March expenses",
    "A3": "Date",
    "B3": "Merchant",
    "C3": "Amount",
    "D3": "Category",
    "A4": "2026-03-02",
    "B4": "Rail Co",
    "C4": 84.5,
    "D4": "travel",
    "A5": "2026-03-03",
    "B5": "Cafe Nord",
    "C5": 12,
    "D5": "meals",
    "C6": "=SUM(C4:C5)",
}

# A header in A1 and three data rows.
PLAIN_CELLS: dict[str, Any] = {
    "A1": "item",
    "B1": "amount",
    "A2": "Paper",
    "B2": 2,
    "A3": "Ink",
    "B3": 3,
    "A4": "Pens",
    "B4": 4,
}


def _find_in(xlsx_bytes: bytes, *, header_row: int | None = None) -> SheetRegion:
    return find_sheet_range(
        worksheet=formula_workbook(xlsx_bytes).worksheets[0],
        value_worksheet=value_workbook(xlsx_bytes).worksheets[0],
        header_row=header_row,
        subject=SUBJECT,
    )


def _find_within_steps(*, worksheet: Worksheet, max_steps: int) -> SheetRegion:
    """The range of a worksheet, failing as soon as the finder has run more than `max_steps` lines of Python.

    The lines run, those of openpyxl and each turn of a loop or a comprehension included, measure the finder's cost the
    same on every machine, where a wall-clock budget fails on a loaded one.
    """
    steps = 0

    def count_step(_frame: FrameType, event: str, _arg: Any) -> Any:
        nonlocal steps
        if event == "line":
            steps += 1
            if steps > max_steps:
                pytest.fail(f"The range finder ran more than {max_steps} lines of Python")
        return count_step

    previous_trace = sys.gettrace()
    sys.settrace(count_step)
    try:
        return find_sheet_range(worksheet=worksheet, value_worksheet=worksheet, header_row=None, subject=SUBJECT)
    finally:
        sys.settrace(previous_trace)


def _find(cells: dict[str, Any], *, header_row: int | None = None, cached_values: dict[str, Any] | None = None, **sheet_fields: Any) -> SheetRegion:
    xlsx_bytes = sheet_workbook(cells=cells, **sheet_fields)
    if cached_values:
        xlsx_bytes = with_cached_values(xlsx_bytes=xlsx_bytes, cached_values=cached_values)
    return _find_in(xlsx_bytes, header_row=header_row)


def _refusal(
    cells: dict[str, Any], *, header_row: int | None = None, cached_values: dict[str, Any] | None = None, **sheet_fields: Any
) -> TableRangeUnclearError:
    with pytest.raises(TableRangeUnclearError) as exc_info:
        _find(cells, header_row=header_row, cached_values=cached_values, **sheet_fields)
    return exc_info.value


def _resolve(xlsx_bytes: bytes, *, sheet_range: SheetRange) -> SheetRegion:
    return resolve_sheet_range(
        workbook=formula_workbook(xlsx_bytes), value_workbook=value_workbook(xlsx_bytes), sheet_range=sheet_range, subject=SUBJECT
    )


class TestFindSheetRange:
    def test_a_header_in_a1_and_its_rows(self) -> None:
        region = _find(PLAIN_CELLS)

        assert region == SheetRegion(
            kind=RegionKind.SHEET_RANGE,
            name=None,
            sheet_title="Expenses",
            header_row=1,
            first_column=1,
            last_column=2,
            last_row=4,
            totals_row_count=0,
            prefilled_row_count=0,
            uncached_prefilled_row_count=0,
            totals_placement=TotalsPlacement.AFTER_DATA_ROWS,
        )
        assert list(region.data_rows) == [2, 3, 4]
        assert region.nb_cells == 8
        assert region.label == "the range on the sheet 'Expenses'"

    def test_the_header_row_named_skips_the_title_above_and_the_totals_line_is_not_a_data_row(self) -> None:
        region = _find(EXAMPLE_CELLS, header_row=3)

        assert (region.header_row, region.first_column, region.last_column) == (3, 1, 4)
        assert list(region.data_rows) == [4, 5]
        assert list(region.totals_rows) == [6]

    def test_a_header_elsewhere_on_the_sheet_is_found_as_the_first_row_holding_a_value(self) -> None:
        cells = {"C5": "item", "D5": "amount", "C6": "Paper", "D6": 2}

        region = _find(cells)

        assert (region.header_row, region.first_column, region.last_column, region.last_row) == (5, 3, 4, 6)

    def test_a_title_above_the_header_without_header_row_is_refused_suggesting_it(self) -> None:
        refusal = _refusal(EXAMPLE_CELLS)

        assert refusal.cell == "Expenses!A3"
        assert "below the blank row 2" in refusal.message
        assert "name its row with `header_row`" in refusal.message

    @pytest.mark.parametrize(
        ("extra_cells", "expected_cell", "expected_finding"),
        [
            pytest.param({"A6": "Late"}, "Expenses!A6", "below the blank row 5", id="a-row-after-a-blank-row"),
            pytest.param({"B9": "Checked by Ana"}, "Expenses!B9", "below the blank row 5", id="a-note-below"),
            pytest.param({"C3": "aside"}, "Expenses!C3", "in the column just right of the columns", id="a-value-beside-a-data-row"),
            pytest.param({"D1": "second", "E1": "block"}, "Expenses!D1", "a second block of columns", id="a-second-header-block"),
        ],
    )
    def test_a_range_its_rules_cannot_settle_is_refused_naming_the_cell(
        self, extra_cells: dict[str, Any], expected_cell: str, expected_finding: str
    ) -> None:
        refusal = _refusal({**PLAIN_CELLS, **extra_cells})

        assert refusal.sheet == "Expenses"
        assert refusal.cell == expected_cell
        assert expected_finding in refusal.message
        assert expected_cell in refusal.message
        assert "turn the range into an Excel Table" in refusal.message

    def test_a_blank_row_inside_the_data_is_refused_naming_the_row_after_it(self) -> None:
        cells = {**PLAIN_CELLS, "A3": None, "B3": None}

        refusal = _refusal(cells)

        assert refusal.cell == "Expenses!A4"
        assert "below the blank row 3" in refusal.message

    def test_a_value_left_of_the_columns_is_a_column_with_no_header(self) -> None:
        cells = {"B1": "item", "C1": "amount", "B2": "Paper", "C2": 2, "A2": "aside"}

        refusal = _refusal(cells)

        assert refusal.cell == "Expenses!A2"
        assert "just left of the columns Expenses!B1:C1" in refusal.message

    def test_a_value_beside_the_totals_line_is_a_column_with_no_header(self) -> None:
        refusal = _refusal({**EXAMPLE_CELLS, "E6": "total"}, header_row=3)

        assert refusal.cell == "Expenses!E6"

    def test_values_past_the_empty_column_beside_the_range_are_left_alone(self) -> None:
        region = _find({**PLAIN_CELLS, "D2": "elsewhere", "D9": "note"})

        assert (region.last_column, region.last_row) == (2, 4)

    def test_values_above_the_header_row_named_are_not_part_of_the_range(self) -> None:
        region = _find({**PLAIN_CELLS, "A1": "Title", "B1": None, "C1": "aside", "A2": "item", "B2": "amount"}, header_row=2)

        assert (region.header_row, region.last_row) == (2, 4)

    @pytest.mark.parametrize(
        ("merged", "expected_cell"),
        [
            pytest.param("A1:B1", "Expenses!A1", id="two-headers-merged"),
            pytest.param("B1:C1", "Expenses!B1", id="the-last-header-merged-rightwards"),
            pytest.param("B1:B2", "Expenses!B1", id="a-header-merged-down"),
        ],
    )
    def test_a_header_cell_belonging_to_a_merged_range_is_refused_naming_it(self, merged: str, expected_cell: str) -> None:
        refusal = _refusal(PLAIN_CELLS, merged=(merged,))

        assert refusal.cell == expected_cell
        assert f"The header cell {expected_cell}" in refusal.message
        assert f"the merged cells Expenses!{merged}" in refusal.message

    def test_the_standard_s_merge_of_the_last_header_is_refused(self) -> None:
        """A horizontal merge on the last header, D3:E3, holds D3, a header cell of the range."""
        refusal = _refusal(EXAMPLE_CELLS, header_row=3, merged=("D3:E3",))

        assert refusal.cell == "Expenses!D3"

    def test_a_blank_merge_past_the_empty_column_on_the_header_row_is_read_fine(self) -> None:
        region = _find(PLAIN_CELLS, merged=("F1:G1",))

        assert (region.first_column, region.last_column, region.last_row) == (1, 2, 4)

    def test_a_merge_holding_a_value_further_along_the_header_row_is_a_second_block(self) -> None:
        refusal = _refusal({**PLAIN_CELLS, "F1": "Notes"}, merged=("F1:G1",))

        assert refusal.cell == "Expenses!F1"
        assert "a second block of columns" in refusal.message

    @pytest.mark.parametrize(
        "totals_formula",
        [
            pytest.param("=SUM(B2:B3)", id="sum"),
            pytest.param("=SUBTOTAL(109,$B$2:$B$3)", id="subtotal-absolute"),
            pytest.param("=SUM(Expenses!B2:B3)", id="same-sheet-qualified"),
            pytest.param("=SUM( B2 : B3 )", id="spaced"),
            pytest.param("=AVERAGE(B2:B3)", id="average"),
            pytest.param("=_xlfn.AGGREGATE(9,6,B2:B3)", id="aggregate"),
            pytest.param("=SUM($B$2:$B$3)", id="absolute"),
            pytest.param("=SUM(Expenses!$B$2:$B$3)", id="same-sheet-qualified-absolute"),
            pytest.param("=SUM('Expenses'!B2:B3)", id="same-sheet-quoted"),
            pytest.param("=sum(b2:b3)", id="lower-case"),
        ],
    )
    def test_a_formula_totalling_its_column_above_is_a_totals_line(self, totals_formula: str) -> None:
        cells = {**PLAIN_CELLS, "A4": "Total", "B4": totals_formula}

        region = _find(cells)

        assert list(region.data_rows) == [2, 3]
        assert region.totals_row_count == 1

    @pytest.mark.parametrize(
        "last_row_formula",
        [
            pytest.param("=B2+B3", id="a-running-balance-written-without-a-colon"),
            pytest.param("=SUM(Other!B2:B3)", id="another-sheet"),
            pytest.param("=SUM(B:B)", id="a-whole-column"),
            pytest.param("=SUM(B2:B2)", id="not-through-the-row-above"),
            pytest.param("=SUM(A2:A3)", id="another-column"),
            pytest.param("=SUM(B2:B3)*1", id="more-than-the-aggregate"),
            pytest.param("=SUM(B2:B3)+B2", id="the-aggregate-plus-a-cell"),
            pytest.param('=SUMIF(B2:B3,">1")', id="another-function"),
        ],
    )
    def test_any_other_formula_on_the_last_row_leaves_it_a_data_row(self, last_row_formula: str) -> None:
        region = _find({**PLAIN_CELLS, "B4": last_row_formula})

        assert list(region.data_rows) == [2, 3, 4]
        assert region.totals_row_count == 0

    def test_a_totals_line_typed_as_values_is_a_data_row(self) -> None:
        region = _find({**PLAIN_CELLS, "A4": "Total", "B4": 5})

        assert region.totals_row_count == 0

    def test_the_row_under_the_header_is_never_a_totals_line(self) -> None:
        region = _find({"A1": "item", "B1": "amount", "A2": "Total", "B2": "=SUM(B1:B1)"})

        assert list(region.data_rows) == [2]
        assert region.totals_row_count == 0

    def test_a_data_row_s_formula_with_no_cached_value_is_a_cell_of_its_row(self) -> None:
        """A workbook saved by openpyxl caches no formula's value: the row is a data row by its other cells."""
        region = _find({"A1": "item", "B1": "total", "A2": "Paper", "B2": "=1+1", "A3": "Ink", "B3": "=2+2"})

        assert (region.last_row, region.prefilled_row_count) == (3, 0)

    def test_rows_pre_filled_with_formulas_down_to_row_500_are_not_rows_of_the_range(self) -> None:
        cells: dict[str, Any] = {"A1": "item", "B1": "quantity", "C1": "price", "D1": "amount"}
        cells |= {"A2": "Paper", "B2": 2, "C2": 3.5, "A3": "Ink", "B3": 1, "C3": 12}
        cells |= {f"D{row}": f'=IF(A{row}="","",B{row}*C{row})' for row in range(2, 501)}

        region = _find(cells)

        assert list(region.data_rows) == [2, 3]
        assert region.totals_row_count == 0
        assert list(region.prefilled_rows) == list(range(4, 501))
        assert region.nb_cells == 12

    def test_a_totals_line_holding_only_its_formula_follows_the_data_rows_and_pre_filled_rows_follow_it(self) -> None:
        cells: dict[str, Any] = {"A1": "item", "B1": "amount", "C1": "double", "A2": "Paper", "B2": 2, "A3": "Ink", "B3": 3}
        cells |= {"C2": "=B2*2", "C3": "=B3*2", "B4": "=SUM(B2:B3)"}
        cells |= {f"C{row}": f'=IF(B{row}="","",B{row}*2)' for row in range(5, 9)}

        region = _find(cells)

        assert list(region.data_rows) == [2, 3]
        assert list(region.totals_rows) == [4]
        assert list(region.prefilled_rows) == [5, 6, 7, 8]

    @pytest.mark.parametrize("label", [None, "Total"], ids=["unlabelled", "labelled"])
    def test_a_total_under_the_pre_filled_rows_is_the_totals_line_after_them(self, label: str | None) -> None:
        """A row totalling its column from the first data row, after the pre-filled rows, is the range's totals line."""
        cells: dict[str, Any] = {"A1": "item", "B1": "amount", "A2": "Paper", "B2": 2, "A6": label}
        cells |= {f"B{row}": f'=IF(A{row}="","",1)' for row in range(3, 6)}
        cells["B6"] = "=SUM(B2:B5)"

        region = _find(cells, cached_values={"B3": "", "B4": "", "B5": "", "B6": 2})

        assert list(region.data_rows) == [2]
        assert list(region.prefilled_rows) == [3, 4, 5]
        assert list(region.totals_rows) == [6]
        assert region.totals_placement == TotalsPlacement.AFTER_PREFILLED_ROWS
        assert (region.last_sheet_row, region.uncached_prefilled_row_count, region.nb_cells) == (6, 0, 4)

    def test_a_value_beside_a_pre_filled_row_is_left_alone(self) -> None:
        """A pre-filled row is not a row of the range: a value beside it is no column with no header."""
        cells: dict[str, Any] = {"A1": "item", "B1": "amount", "A2": "Paper", "B2": 2, "B3": '=IF(A3="","",1)', "C3": "aside"}

        region = _find(cells)

        assert list(region.prefilled_rows) == [3]

    def test_data_below_pre_filled_rows_is_refused(self) -> None:
        cells: dict[str, Any] = {"A1": "item", "B1": "amount", "A2": "Paper", "B2": 2}
        cells |= {f"B{row}": f'=IF(A{row}="","",1)' for row in range(3, 10)}
        cells["A12"] = "Checked"

        refusal = _refusal(cells)

        assert refusal.cell == "Expenses!A12"
        assert "below row 3, which holds formulas and no data," in refusal.message

    def test_a_cell_merged_down_from_a_data_row_does_not_end_the_rows(self) -> None:
        cells = {"A1": "item", "B1": "amount", "A2": "Paper", "B2": 2, "A4": "Ink", "B4": 3}

        region = _find(cells, merged=("B2:B3",))

        assert list(region.data_rows) == [2, 3, 4]

    def test_a_merge_down_from_a_cell_holding_no_data_ends_the_rows(self) -> None:
        refusal = _refusal({"A1": "item", "B1": "amount", "A2": "Paper", "A4": "Ink"}, merged=("B2:B3",))

        assert refusal.cell == "Expenses!A4"

    @pytest.mark.parametrize(
        ("merged", "extra_cells", "expected_cell"),
        [
            pytest.param("A2:B2", {}, "Expenses!A2", id="the-only-row"),
            pytest.param("A3:B3", {"B2": "Ink", "C2": 3}, "Expenses!A3", id="the-row-after-the-data"),
            pytest.param("A2:B2", {"C2": 2}, "Expenses!A2", id="a-data-row"),
            pytest.param("C2:D2", {"B2": "Ink"}, "Expenses!C2", id="out-past-the-right-edge"),
        ],
    )
    def test_a_merge_crossing_the_columns_edge_is_refused_naming_it(self, merged: str, extra_cells: dict[str, Any], expected_cell: str) -> None:
        """Headers B1:C1, and a merge carrying a value into a header column from one with no header, or out of one."""
        anchor = merged.split(":", maxsplit=1)[0]
        cells = {"B1": "item", "C1": "amount", anchor: "Paper", **extra_cells}

        refusal = _refusal(cells, merged=(merged,))

        assert refusal.cell == expected_cell
        assert f"merges the cells Expenses!{merged} across the edge of the columns Expenses!B1:C1" in refusal.message
        assert "Paper" not in refusal.message

    def test_a_merge_wholly_inside_the_columns_keeps_the_merge_rules(self) -> None:
        cells = {"A1": "category", "B1": "item", "A2": "Office", "B2": "Paper", "B3": "Ink", "A4": "Travel", "B4": "Rail"}

        region = _find(cells, merged=("A2:A3",))

        assert list(region.data_rows) == [2, 3, 4]

    def test_a_computed_sheet_whose_formulas_store_their_values_reads_its_rows(self) -> None:
        """A sheet whose every row is formulas, as a view onto another sheet, holds data when the formulas store values."""
        cells = {"A1": "item", "B1": "amount", "A2": "=Source!A2", "B2": "=Source!B2", "A3": "=Source!A3", "B3": "=Source!B3"}

        region = _find(cells, cached_values={"A2": "Paper", "B2": 2, "A3": "Ink", "B3": 3})

        assert list(region.data_rows) == [2, 3]
        assert (region.prefilled_row_count, region.uncached_prefilled_row_count) == (0, 0)

    def test_a_running_balance_storing_its_value_is_a_data_row(self) -> None:
        cells = {"A1": "item", "B1": "amount", "C1": "balance", "A2": "Paper", "B2": 2, "C2": "=B2", "C3": "=C2+B3"}

        region = _find(cells, cached_values={"C2": 2, "C3": 2})

        assert list(region.data_rows) == [2, 3]

    def test_a_pre_fill_storing_empty_texts_is_still_pre_filled(self) -> None:
        cells: dict[str, Any] = {"A1": "item", "B1": "amount", "A2": "Paper", "B2": '=IF(A2="","",1)'}
        cells |= {f"B{row}": f'=IF(A{row}="","",1)' for row in range(3, 6)}

        region = _find(cells, cached_values={"B2": 1, "B3": "", "B4": "", "B5": ""})

        assert list(region.data_rows) == [2]
        assert list(region.prefilled_rows) == [3, 4, 5]
        assert region.uncached_prefilled_row_count == 0

    def test_formula_rows_storing_no_value_are_counted_as_uncached(self) -> None:
        """A workbook saved without its calculated values: rows of formulas may hold data, and are counted, not read."""
        cells = {"A1": "item", "B1": "amount", "A2": "=Source!A2", "B2": "=Source!B2", "A3": "=Source!A3", "B3": "=Source!B3"}

        region = _find(cells)

        assert list(region.data_rows) == []
        assert (region.prefilled_row_count, region.uncached_prefilled_row_count) == (2, 2)

    def test_a_pre_filled_row_mixing_an_empty_text_and_a_formula_storing_nothing_is_counted_as_uncached(self) -> None:
        """A formula storing no value beside ones storing an empty text may still calculate data."""
        cells: dict[str, Any] = {"A1": "item", "B1": "amount", "C1": "double", "A2": "Paper", "B2": 2, "C2": 4}
        cells |= {"A3": '=IF(D3="","",D3)', "B3": '=IF(D3="","",1)', "C3": "=B3*2"}

        region = _find(cells, cached_values={"A3": "", "B3": ""})

        assert list(region.prefilled_rows) == [3]
        assert region.uncached_prefilled_row_count == 1

    def test_a_header_formula_storing_no_value_is_refused_naming_its_cell(self) -> None:
        refusal = _refusal({"A1": "item", "B1": '=LOWER("AMOUNT")', "A2": "Paper", "B2": 2})

        assert refusal.cell == "Expenses!B1"
        assert "saved without its calculated values" in refusal.message
        assert "Open the workbook in Excel or LibreOffice and save it" in refusal.message

    def test_a_header_formula_storing_its_value_is_a_header(self) -> None:
        region = _find({"A1": "item", "B1": '=LOWER("AMOUNT")', "A2": "Paper", "B2": 2}, cached_values={"B1": "amount"})

        assert (region.last_column, region.last_row) == (2, 2)

    def test_a_filter_on_the_range_agrees(self) -> None:
        region = _find(PLAIN_CELLS, filter_ref="A1:B4")

        assert region.last_row == 4

    def test_a_filter_naming_no_range_of_cells_is_refused(self) -> None:
        """Openpyxl accepts a filter reference ending on a column with no row, which names no range of cells."""
        refusal = _refusal(PLAIN_CELLS, filter_ref="A1:C")

        assert refusal.sheet == "Expenses"
        assert "The filter of the sheet 'Expenses'" in refusal.message
        assert "covers no range of cells" in refusal.message

    @pytest.mark.parametrize("filter_ref", ["A2:B4", "A1:C4", "B1:B4"], ids=["below-the-header", "wider", "narrower"])
    def test_a_filter_that_disagrees_is_refused(self, filter_ref: str) -> None:
        refusal = _refusal(PLAIN_CELLS, filter_ref=filter_ref)

        assert f"covers {filter_ref}" in refusal.message

    def test_a_header_only_range_has_no_data_row(self) -> None:
        region = _find({"A1": "item", "B1": "amount"})

        assert list(region.data_rows) == []
        assert region.last_row == region.header_row == 1

    def test_an_empty_sheet_is_refused(self) -> None:
        refusal = _refusal({})

        assert "holds no value" in refusal.message
        assert refusal.cell is None

    def test_a_header_row_naming_an_empty_row_is_refused(self) -> None:
        refusal = _refusal(PLAIN_CELLS, header_row=7)

        assert "Row 7 of the sheet 'Expenses'" in refusal.message
        assert "holds no value" in refusal.message

    def test_formatted_empty_cells_below_the_data_hold_no_value(self) -> None:
        workbook = formula_workbook(sheet_workbook(cells=PLAIN_CELLS))
        worksheet = workbook.worksheets[0]
        for row in range(5, 40):
            worksheet.cell(row=row, column=1).font = Font(bold=True)
            worksheet.cell(row=row, column=2, value="")

        region = find_sheet_range(worksheet=worksheet, value_worksheet=worksheet, header_row=None, subject=SUBJECT)

        assert region.last_row == 4

    def test_a_sheet_whose_stored_cells_reach_the_last_row_costs_its_stored_cells(self) -> None:
        workbook = formula_workbook(sheet_workbook(cells=PLAIN_CELLS))
        worksheet = workbook.worksheets[0]
        worksheet.cell(row=1_048_576, column=2).font = Font(bold=True)
        assert worksheet.max_row == 1_048_576

        region = _find_within_steps(worksheet=worksheet, max_steps=10_000)

        assert region.last_row == 4

    def test_a_value_on_the_last_row_of_the_sheet_is_below_the_data(self) -> None:
        workbook = formula_workbook(sheet_workbook(cells=PLAIN_CELLS))
        worksheet = workbook.worksheets[0]
        worksheet.cell(row=1_048_576, column=1, value="note")

        with pytest.raises(TableRangeUnclearError) as exc_info:
            find_sheet_range(worksheet=worksheet, value_worksheet=worksheet, header_row=None, subject=SUBJECT)

        assert exc_info.value.cell == "Expenses!A1048576"

    def test_no_message_quotes_a_cell_s_value(self) -> None:
        refusal = _refusal({**PLAIN_CELLS, "B9": "Confidential salary note"})

        assert "Confidential" not in refusal.message

    def test_a_sheet_title_needing_quotes_is_quoted_in_addresses(self) -> None:
        assert cell_address(sheet_title="March 2026", row=12, column=3) == "'March 2026'!C12"
        assert cell_address(sheet_title="O'Neil", row=1, column=1) == "'O''Neil'!A1"
        assert cell_address(sheet_title="Expenses", row=1, column=1) == "Expenses!A1"


# A header in A1, two data rows, and a totals line in row 4 storing its sum, as Excel saves it.
TOTALLED_CELLS: dict[str, Any] = {
    "A1": "item",
    "B1": "amount",
    "A2": "Paper",
    "B2": 2,
    "A3": "Ink",
    "B3": 3,
    "A4": "Total",
    "B4": "=SUM(B2:B3)",
}
TOTALLED_VALUES: dict[str, Any] = {"B4": 5}


class TestTotalsLineAndFooter:
    def test_a_note_right_after_a_totals_line_storing_its_sum_is_refused_as_below_it(self) -> None:
        refusal = _refusal({**TOTALLED_CELLS, "A5": "Approved by"}, cached_values=TOTALLED_VALUES)

        assert refusal.cell == "Expenses!A5"
        assert refusal.message == (
            "The sheet 'Expenses' of the workbook given for input 'expenses' holds a value in Expenses!A5, below the totals line on "
            "row 4, which Expenses!B4 (`=SUM(B2:B3)`) makes a totals line of the range under the header Expenses!A1:B1. It reads "
            "as a note, which a blank row above it does not set apart: move that cell out of the columns, clear it, or turn the "
            "range into an Excel Table (Insert > Table)."
        )

    def test_a_note_below_a_blank_row_after_the_totals_line_is_refused_too(self) -> None:
        refusal = _refusal({**TOTALLED_CELLS, "A6": "Approved by"}, cached_values=TOTALLED_VALUES)

        assert refusal.cell == "Expenses!A6"
        assert "below the totals line on row 4" in refusal.message
        assert "which a blank row above it does not set apart" in refusal.message

    def test_a_note_out_of_the_columns_below_the_totals_line_is_another_part_of_the_sheet(self) -> None:
        region = _find({**TOTALLED_CELLS, "C5": "Approved by", "E9": "Signed"}, cached_values=TOTALLED_VALUES)

        assert list(region.data_rows) == [2, 3]
        assert list(region.totals_rows) == [4]

    def test_a_note_right_after_an_uncached_total_is_refused_as_below_it(self) -> None:
        refusal = _refusal({**TOTALLED_CELLS, "A4": None, "A5": "Approved by"})

        assert refusal.cell == "Expenses!A5"
        assert "below the totals line on row 4" in refusal.message

    @pytest.mark.parametrize(
        "vat_formula",
        [
            pytest.param("=B4*0.2", id="relative"),
            pytest.param("=$B$4*0.2", id="absolute"),
            pytest.param("=ROUND(Expenses!B4*0.2,2)", id="same-sheet-qualified"),
        ],
    )
    def test_a_vat_line_after_the_totals_line_is_a_footer_row(self, vat_formula: str) -> None:
        region = _find({**TOTALLED_CELLS, "A5": "VAT", "B5": vat_formula}, cached_values={**TOTALLED_VALUES, "B5": 1})

        assert list(region.data_rows) == [2, 3]
        assert list(region.totals_rows) == [4, 5]
        assert (region.totals_row_count, region.last_sheet_row, region.nb_cells) == (2, 5, 6)

    def test_a_vat_line_and_a_grand_total_are_footer_rows(self) -> None:
        cells = {**TOTALLED_CELLS, "A5": "VAT", "B5": "=B4*0.2", "A6": "Grand total", "B6": "=B4+B5"}

        region = _find(cells, cached_values={**TOTALLED_VALUES, "B5": 1, "B6": 6})

        assert list(region.data_rows) == [2, 3]
        assert list(region.totals_rows) == [4, 5, 6]

    def test_a_footer_formula_in_another_column_of_the_range_refers_to_the_totals_line(self) -> None:
        cells = {**TOTALLED_CELLS, "C1": "note", "C2": "a", "C3": "b", "C5": '=IF(B4>4,"over","")', "A5": "Check"}

        region = _find(cells, cached_values={**TOTALLED_VALUES, "C5": "over"})

        assert list(region.totals_rows) == [4, 5]

    def test_a_labelled_vat_line_storing_no_value_is_a_footer_row_not_a_pre_filled_row(self) -> None:
        region = _find({**TOTALLED_CELLS, "A5": "VAT", "B5": "=B4*0.2"}, cached_values=TOTALLED_VALUES)

        assert list(region.totals_rows) == [4, 5]
        assert region.prefilled_row_count == 0

    @pytest.mark.parametrize(
        ("extra_cells", "expected_cell", "expected_finding"),
        [
            pytest.param({"B5": "=B4*0.2"}, "Expenses!B5", "below the totals line on row 4", id="an-unlabelled-vat-line"),
            pytest.param(
                {"A5": "VAT", "B5": "=B4*0.2", "A6": "Approved by"},
                "Expenses!A6",
                "below the totals line on row 4",
                id="a-note-after-the-footer-rows",
            ),
            # A number typed in the row, even beside a formula over the totals line, makes it a row of data.
            pytest.param({"A5": 0.2, "B5": "=B4*A5"}, "Expenses!A5", "below the totals line on row 4", id="a-footer-row-holding-a-typed-rate"),
            pytest.param(
                {"A5": "VAT", "B5": "=B4*0.2", "C5": "20%"},
                "Expenses!C5",
                "in the column just right of the columns",
                id="a-value-beside-a-footer-row",
            ),
        ],
    )
    def test_a_row_after_the_totals_line_that_is_no_footer_row_is_refused(
        self, extra_cells: dict[str, Any], expected_cell: str, expected_finding: str
    ) -> None:
        refusal = _refusal({**TOTALLED_CELLS, **extra_cells}, cached_values={**TOTALLED_VALUES, "B5": 1})

        assert refusal.cell == expected_cell
        assert expected_finding in refusal.message

    @pytest.mark.parametrize(
        "following_formula",
        [
            pytest.param("=B3*2", id="a-data-row"),
            pytest.param("=SUM(B2:B4)", id="the-data-rows-and-the-total"),
            pytest.param("=Other!B4*0.2", id="another-sheet"),
            pytest.param("=D4*0.2", id="outside-the-columns"),
        ],
    )
    def test_a_row_whose_formula_refers_to_no_totals_row_alone_is_refused(self, following_formula: str) -> None:
        cells = {**TOTALLED_CELLS, "A5": "Extra", "B5": following_formula}

        refusal = _refusal(cells, cached_values={**TOTALLED_VALUES, "B5": 1})

        assert refusal.cell == "Expenses!A5"

    def test_a_subtotal_inside_the_rows_ends_the_data_rows_and_the_rows_after_it_are_refused(self) -> None:
        cells = {**TOTALLED_CELLS, "A5": "Pens", "B5": 4}

        refusal = _refusal(cells, cached_values=TOTALLED_VALUES)

        assert refusal.cell == "Expenses!A5"
        assert "below the totals line on row 4, which Expenses!B4 (`=SUM(B2:B3)`) makes a totals line" in refusal.message
        assert "The range ends at that subtotal, and the records after it cannot be read" in refusal.message
        assert "remove the subtotal row or move it below the records" in refusal.message
        assert "Pens" not in refusal.message

    def test_records_of_formulas_only_after_a_subtotal_are_refused_not_footer_rows(self) -> None:
        """Rows mirrored from another sheet, with a running balance referring to the subtotal on row 10."""
        cells: dict[str, Any] = {"A1": "date", "B1": "item", "C1": "amount", "D1": "balance"}
        cached: dict[str, Any] = {}
        for row in [*range(2, 10), *range(11, 21)]:
            cells |= {f"A{row}": f"=Source!A{row}", f"B{row}": f"=Source!B{row}", f"C{row}": f"=Source!C{row}"}
            cells[f"D{row}"] = f"=D{row - 1}+C{row}" if row > 2 else f"=C{row}"
            cached |= {f"A{row}": f"2026-01-{row:02d}", f"B{row}": f"item{row}", f"C{row}": row, f"D{row}": row}
        cells |= {"A10": "Subtotal", "C10": "=SUM(C2:C9)", "D10": "=D9"}
        cached |= {"C10": 44, "D10": 44}

        refusal = _refusal(cells, cached_values=cached, other_sheets=("Source",))

        assert refusal.cell == "Expenses!A11"
        assert "which Expenses!C10 (`=SUM(C2:C9)`) makes a totals line" in refusal.message
        assert "The range ends at that subtotal" in refusal.message

    @pytest.mark.parametrize(
        ("column", "formula_template"),
        [
            pytest.param("A", "=MAX($A$2:A{above})+1", id="numbering"),
            pytest.param("D", "=SUM($D$2:D{above})+C{row}", id="running-sum-plus-the-row"),
            pytest.param("D", "=SUM($D$2:D{above})", id="plain-cumulative-sum"),
        ],
    )
    def test_a_column_filled_down_over_the_rows_above_reads_every_record(self, column: str, formula_template: str) -> None:
        cells: dict[str, Any] = {"A1": "no", "B1": "item", "C1": "amount", "D1": "cumul"}
        cached: dict[str, Any] = {}
        for row in range(2, 8):
            cells |= {f"A{row}": row - 1, f"B{row}": f"item{row}", f"C{row}": row * 10, f"D{row}": row}
        for row in range(3, 8):
            cells[f"{column}{row}"] = formula_template.format(row=row, above=row - 1)
            cached[f"{column}{row}"] = 100 + row

        region = _find(cells, cached_values=cached)

        assert list(region.data_rows) == [2, 3, 4, 5, 6, 7]
        assert region.totals_row_count == 0

    def test_a_total_after_five_records_is_a_totals_line(self) -> None:
        cells: dict[str, Any] = {"A1": "item", "B1": "qty", "C1": "price", "D1": "amount"}
        for row in range(2, 7):
            cells |= {f"A{row}": f"item{row}", f"B{row}": row, f"C{row}": 2, f"D{row}": f"=B{row}*C{row}"}
        cells |= {"A7": "Total", "D7": "=SUM(D2:D6)"}

        region = _find(cells, cached_values={**{f"D{row}": row * 2 for row in range(2, 7)}, "D7": 40})

        assert list(region.data_rows) == [2, 3, 4, 5, 6]
        assert list(region.totals_rows) == [7]

    def test_two_stacked_totals_end_the_data_at_the_first(self) -> None:
        """Two totals are no cumulative column: the first is the totals line, and the second, holding no label, is refused."""
        refusal = _refusal({**TOTALLED_CELLS, "B5": "=SUM(B2:B4)"}, cached_values={**TOTALLED_VALUES, "B5": 10})

        assert refusal.cell == "Expenses!B5"

    @staticmethod
    def _find_with_total(*, totals_formula: str) -> SheetRegion:
        """The range of a header, two data rows and `totals_formula` in B4, written straight onto the worksheet."""
        worksheet = formula_workbook(sheet_workbook(cells={"A1": "item", "B1": "amount", "A2": "Paper", "B2": 2, "A3": "Ink", "B3": 3})).worksheets[0]
        worksheet.cell(row=4, column=2, value=totals_formula)
        return find_sheet_range(worksheet=worksheet, value_worksheet=worksheet, header_row=None, subject=SUBJECT)

    def test_a_long_run_of_spaces_in_a_formula_that_totals_nothing_costs_its_length(self) -> None:
        """A cell holds 32,767 characters at most, which openpyxl truncates to: the formula stays under it, its end kept."""
        started = time.perf_counter()
        region = self._find_with_total(totals_formula="=SUM(" + " " * 32_000 + "B2:B3x)")

        assert time.perf_counter() - started < 0.5
        assert region.totals_row_count == 0

    def test_the_aggregate_pattern_fails_a_long_run_of_spaces_in_linear_time(self) -> None:
        formula = "=SUM(" + " " * 100_000 + "A1:A2x)"

        started = time.perf_counter()
        totals = sheet_range_module._aggregates_column(  # ruff: ignore[private-member-access] # pyright: ignore[reportPrivateUsage]
            formula=formula, sheet_title="Expenses", column=1, first_row=1, last_row=2
        )

        assert time.perf_counter() - started < 0.1
        assert not totals

    def test_spaces_around_a_total_s_range_are_read(self) -> None:
        region = self._find_with_total(totals_formula="= SUM(" + " " * 1_000 + "B2 : B3" + " " * 1_000 + ") ")

        assert list(region.totals_rows) == [4]

    def test_a_wide_sparse_header_costs_the_cells_the_sheet_stores(self) -> None:
        workbook = formula_workbook(sheet_workbook(cells={"A1": "item"}))
        worksheet = workbook.worksheets[0]
        for column in range(2, 16_385):
            worksheet.cell(row=1, column=column, value=f"h{column}")
        for row in range(2, 5_002):
            worksheet.cell(row=row, column=1, value=row)

        # The sheet stores 21,384 cells, and the grid they span holds over 80 million.
        region = _find_within_steps(worksheet=worksheet, max_steps=1_000_000)

        assert (region.last_column, region.last_row) == (16_384, 5_001)

    def test_a_data_row_whose_running_balance_refers_to_a_subtotal_is_refused_not_a_footer_row(self) -> None:
        cells: dict[str, Any] = {"A1": "item", "B1": "qty", "C1": "price", "D1": "balance"}
        cells |= {"A2": "Pens", "B2": 2, "C2": 5, "D2": "=C2", "A3": "Ink", "B3": 1, "C3": 7, "D3": "=D2+C3"}
        cells |= {"A4": "Subtotal", "D4": "=SUM(D2:D3)", "A5": "Paper", "B5": 3, "C5": 2, "D5": "=D4+C5"}

        refusal = _refusal(cells, cached_values={"D2": 5, "D3": 12, "D4": 17, "D5": 19})

        assert refusal.cell == "Expenses!A5"
        assert "below the totals line on row 4" in refusal.message

    def test_a_running_balance_going_on_for_rows_after_a_subtotal_is_refused(self) -> None:
        cells: dict[str, Any] = {"A1": "item", "B1": "price", "C1": "balance", "A2": "Pens", "B2": 5, "C2": "=B2", "A3": "Ink", "B3": 7}
        cells |= {"C3": "=C2+B3", "A4": "Subtotal", "C4": "=SUM(C2:C3)"}
        cells |= {f"A{row}": f"Item {row}" for row in range(5, 25)}
        cells |= {f"B{row}": row for row in range(5, 25)}
        cells |= {f"C{row}": f"=C{row - 1}+B{row}" for row in range(5, 25)}

        refusal = _refusal(cells)

        assert refusal.cell == "Expenses!A5"

    def test_a_totals_line_and_its_footer_after_the_pre_filled_rows(self) -> None:
        cells: dict[str, Any] = {"A1": "item", "B1": "amount", "A2": "Paper", "B2": 2}
        cells |= {f"B{row}": f'=IF(A{row}="","",1)' for row in range(3, 6)}
        cells |= {"A6": "Total", "B6": "=SUM(B2:B5)", "A7": "VAT", "B7": "=B6*0.2"}

        region = _find(cells, cached_values={"B3": "", "B4": "", "B5": "", "B6": 2, "B7": 0.4})

        assert list(region.data_rows) == [2]
        assert list(region.prefilled_rows) == [3, 4, 5]
        assert list(region.totals_rows) == [6, 7]
        assert region.totals_placement == TotalsPlacement.AFTER_PREFILLED_ROWS
        assert region.last_sheet_row == 7

    def test_pre_filled_rows_after_the_totals_line_and_its_footer(self) -> None:
        cells: dict[str, Any] = {**TOTALLED_CELLS, "A5": "VAT", "B5": "=B4*0.2"}
        cells |= {f"B{row}": f'=IF(A{row}="","",1)' for row in range(6, 9)}

        region = _find(cells, cached_values={**TOTALLED_VALUES, "B5": 1, "B6": "", "B7": "", "B8": ""})

        assert list(region.totals_rows) == [4, 5]
        assert list(region.prefilled_rows) == [6, 7, 8]

    def test_a_total_over_a_single_data_row_is_a_data_row(self) -> None:
        cells = {"A1": "item", "B1": "amount", "A2": "Paper", "B2": 2, "A3": "Sub", "B3": "=SUM(B2:B2)"}

        region = _find(cells, cached_values={"B3": 2})

        assert list(region.data_rows) == [2, 3]
        assert region.totals_row_count == 0


class TestResolveSheetRange:
    def test_the_only_worksheet_is_read_when_no_sheet_is_named(self) -> None:
        region = _resolve(sheet_workbook(cells=PLAIN_CELLS), sheet_range=SheetRange())

        assert region.sheet_title == "Expenses"

    def test_the_sheet_is_named_ignoring_case(self) -> None:
        region = _resolve(sheet_workbook(cells=PLAIN_CELLS, other_sheets=("Notes",)), sheet_range=SheetRange(sheet="EXPENSES"))

        assert region.sheet_title == "Expenses"

    @pytest.mark.parametrize(
        ("sheet", "expected_message"),
        [
            pytest.param(None, r"holds several worksheets \('Expenses', 'Notes'\) and the sheet range names none", id="several-none-named"),
            pytest.param("Budget", r"holds no worksheet named 'Budget'; its worksheets: 'Expenses', 'Notes'", id="missing"),
        ],
    )
    def test_a_worksheet_that_cannot_be_chosen_is_refused(self, sheet: str | None, expected_message: str) -> None:
        with pytest.raises(TableSelectionError, match=expected_message):
            _resolve(sheet_workbook(cells=PLAIN_CELLS, other_sheets=("Notes",)), sheet_range=SheetRange(sheet=sheet))

    def test_a_chart_sheet_is_not_a_worksheet(self) -> None:
        workbook = formula_workbook(sheet_workbook(cells=PLAIN_CELLS))
        workbook.create_chartsheet(title="Chart")

        region = resolve_sheet_range(workbook=workbook, value_workbook=workbook, sheet_range=SheetRange(), subject=SUBJECT)

        assert region.sheet_title == "Expenses"

    def test_a_worksheet_holding_one_table_reads_as_that_table(self) -> None:
        workbook = empty_workbook()
        add_table(
            workbook=workbook, sheet_title="Sheet1", table_name="Expenses", header=["item"], rows=[["Paper"], ["Ink"]], top_row=2, totals_row=["2"]
        )

        for header_row in (None, 2):
            region = _resolve(workbook_bytes(workbook), sheet_range=SheetRange(header_row=header_row))
            assert (region.kind, region.name, region.header_row, region.last_row, region.totals_row_count) == (RegionKind.TABLE, "Expenses", 2, 4, 1)

    def test_a_header_row_other_than_the_table_s_is_refused(self) -> None:
        workbook = empty_workbook()
        add_table(workbook=workbook, sheet_title="Sheet1", table_name="Expenses", header=["item"], rows=[["Paper"]], top_row=2)

        with pytest.raises(TableRangeUnclearError, match="whose header is row 2, and the sheet range's `header_row` names row 3") as exc_info:
            _resolve(workbook_bytes(workbook), sheet_range=SheetRange(header_row=3))
        assert exc_info.value.cell == "Sheet1!A2"

    def test_a_worksheet_holding_several_tables_is_refused_naming_them(self) -> None:
        workbook = empty_workbook()
        add_table(workbook=workbook, sheet_title="Sheet1", table_name="Expenses", header=["item"], rows=[["Paper"]])
        add_table(workbook=workbook, sheet_title="Sheet1", table_name="Income", header=["source"], rows=[["Sales"]], left_column=3)

        with pytest.raises(TableSelectionError, match=r"holds several Excel Tables \('Expenses', 'Income'\)"):
            _resolve(workbook_bytes(workbook), sheet_range=SheetRange())


def _named(definition: str, *, name: str = "Expenses", sheet_title: str | None = None) -> bytes:
    return with_defined_name(xlsx_bytes=sheet_workbook(cells=PLAIN_CELLS), name=name, definition=definition, sheet_title=sheet_title)


class TestResolveNamedRange:
    @pytest.mark.parametrize("sheet_title", [None, "Expenses"], ids=["workbook-scope", "sheet-scope"])
    def test_a_name_referring_to_one_range_is_a_named_range(self, sheet_title: str | None) -> None:
        workbook = formula_workbook(_named("Expenses!$A$1:$B$3", sheet_title=sheet_title))

        region = resolve_named_range(workbook=workbook, name="EXPENSES", subject=SUBJECT)

        assert region == SheetRegion(
            kind=RegionKind.NAMED_RANGE,
            name="Expenses",
            sheet_title="Expenses",
            header_row=1,
            first_column=1,
            last_column=2,
            last_row=3,
            totals_row_count=0,
            prefilled_row_count=0,
            uncached_prefilled_row_count=0,
            totals_placement=TotalsPlacement.AFTER_DATA_ROWS,
        )

    def test_a_name_the_workbook_does_not_define_is_none(self) -> None:
        assert resolve_named_range(workbook=formula_workbook(_named("Expenses!$A$1:$B$3")), name="Income", subject=SUBJECT) is None

    @pytest.mark.parametrize(
        "name",
        ["_xlnm._FilterDatabase", "__Anonymous_Sheet_DB__0"],
        ids=["excel-built-in", "libreoffice-database-range"],
    )
    def test_a_name_the_program_keeps_for_itself_is_never_a_named_range(self, name: str) -> None:
        workbook = formula_workbook(_named("Expenses!$A$1:$B$4", name=name, sheet_title="Expenses"))

        assert resolve_named_range(workbook=workbook, name=name, subject=SUBJECT) is None

    @pytest.mark.parametrize(
        ("definition", "expected_reason"),
        [
            pytest.param("OFFSET(Expenses!$A$1,0,0,3,2)", "holds a formula or a value", id="formula"),
            pytest.param("0.2", "holds a formula or a value", id="constant"),
            pytest.param("Expenses!$A$1:$A$2,Expenses!$B$1:$B$2", "refers to several ranges", id="several-areas"),
            pytest.param("Expenses!$A:$B", "refers to whole columns or rows", id="whole-columns"),
            pytest.param("Expenses!#REF!", "refers to cells that no longer exist", id="deleted-cells"),
            pytest.param("Gone!$A$1:$B$2", "refers to the sheet 'Gone'", id="missing-sheet"),
            pytest.param("Expenses!$B$2", "refers to the one cell Expenses!B2, too small to hold a header and rows", id="one-cell"),
            pytest.param(
                "Expenses!$A$1048577:$A$1048578", r"refers to cells outside the sheet's grid, from row 1 to row 1048576", id="past-the-last-row"
            ),
            pytest.param("Expenses!$XFD$1:$XFE$2", "from column A to column XFD", id="past-the-last-column"),
            pytest.param("Expenses!$A$0:$B$3", "refers to cells outside the sheet's grid", id="row-zero"),
        ],
    )
    def test_a_name_that_is_not_a_named_range_is_refused(self, definition: str, expected_reason: str) -> None:
        with pytest.raises(TableRangeUnclearError, match=expected_reason):
            resolve_named_range(workbook=formula_workbook(_named(definition)), name="Expenses", subject=SUBJECT)

    def test_a_name_defined_more_than_once_is_refused(self) -> None:
        xlsx_bytes = with_defined_name(
            xlsx_bytes=_named("Expenses!$A$1:$B$3"), name="Expenses", definition="Expenses!$A$1:$B$4", sheet_title="Expenses"
        )

        with pytest.raises(TableSelectionError, match="defines the name 'Expenses' more than once, for the workbook, the sheet 'Expenses'"):
            resolve_named_range(workbook=formula_workbook(xlsx_bytes), name="expenses", subject=SUBJECT)


class TestNamedRangeSheetTitles:
    @pytest.mark.parametrize("sheet_title", ["Données", "数据", "Q1.2026"], ids=["accented", "cjk", "dotted"])
    def test_a_title_excel_writes_bare_is_read(self, sheet_title: str) -> None:
        xlsx_bytes = with_defined_name(
            xlsx_bytes=sheet_workbook(cells=PLAIN_CELLS, sheet_title=sheet_title), name="Lines", definition=f"{sheet_title}!$A$1:$B$3"
        )

        region = resolve_named_range(workbook=formula_workbook(xlsx_bytes), name="Lines", subject=SUBJECT)

        assert region is not None
        assert (region.sheet_title, region.last_row) == (sheet_title, 3)


class TestTableRegion:
    def test_a_table_with_no_header_row_is_an_unclear_range_naming_its_cells(self) -> None:
        worksheet = formula_workbook(sheet_workbook(cells=PLAIN_CELLS)).worksheets[0]

        with pytest.raises(TableRangeUnclearError, match=r"Table 'Lines' of .*, over Expenses!A1:B4, has no header row") as exc_info:
            table_region(worksheet=worksheet, table=Table(displayName="Lines", ref="A1:B4", headerRowCount=0), subject=SUBJECT)

        assert (exc_info.value.sheet, exc_info.value.cell) == ("Expenses", "Expenses!A1")

    @pytest.mark.parametrize("ref", ["A1048575:B1048578", "XFC1:XFE3", "A0:B3"], ids=["past-the-last-row", "past-the-last-column", "row-zero"])
    def test_a_table_outside_the_sheet_s_grid_is_an_unclear_range(self, ref: str) -> None:
        worksheet = formula_workbook(sheet_workbook(cells=PLAIN_CELLS)).worksheets[0]

        with pytest.raises(TableRangeUnclearError, match="covers cells outside the sheet's grid"):
            table_region(worksheet=worksheet, table=Table(displayName="Lines", ref=ref), subject=SUBJECT)
