"""What an ordinary workbook reads as, whatever else its sheets carry: merges, links, formulas, print settings, formats, pictures."""

import io
from datetime import datetime, timedelta
from typing import Any, cast

from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.comments import Comment
from openpyxl.drawing.image import Image
from openpyxl.formatting import rule as formatting_rule
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.hyperlink import Hyperlink
from openpyxl.worksheet.table import Table
from PIL import Image as PillowImage

from pipelex.cogt.doc_gen.sheet_range import SheetRange
from pipelex.config import TABLE_READING_FALLBACK
from pipelex.tools.tabular.table_records import RawTable, TableBinding
from pipelex.tools.tabular.table_selector import TableSelector
from pipelex.tools.tabular.xlsx_codec import read_xlsx_raw_table
from tests.helpers.xlsx_workbooks import sheet_workbook, with_part_rewritten, workbook_bytes

SUBJECT = "the workbook given for input 'budget'"


def _read(*, raw_bytes: bytes, table_selector: TableSelector) -> RawTable:
    return read_xlsx_raw_table(
        raw_bytes=raw_bytes, table_selector=table_selector, binding=TableBinding.STEP, limits=TABLE_READING_FALLBACK, subject=SUBJECT
    )


def _picture() -> Image:
    buffer = io.BytesIO()
    PillowImage.new("RGB", (4, 4), color="navy").save(buffer, "PNG")
    buffer.seek(0)
    return Image(buffer)


def decorated_workbook(*, has_table: bool) -> bytes:
    """An expense sheet carrying what office workbooks carry, and beside it a chart sheet and a sheet with the same picture."""
    workbook = Workbook()
    # openpyxl's types leave out most of what a sheet shows beside its cells.
    worksheet = cast("Any", workbook.active)
    worksheet.title = "Expenses"
    worksheet.append(["item", "amount", "spent_on", "spent_for", "ratio", "receipt", "note"])
    worksheet.append(["Paper", 12.5, datetime(2026, 3, 4), timedelta(hours=30), 0.25, "receipt 1", "first of two"])
    worksheet.append(["Ink", 3, datetime(2026, 3, 5, 10, 30), timedelta(minutes=5), 0.5, None, None])
    worksheet.append(["Pens", 7, datetime(2026, 3, 6), timedelta(hours=1), 1, None, "last"])
    for row in range(2, 5):
        worksheet.cell(row=row, column=2).number_format = '#,##0.00\\ [$€-40C];[Red]"-"#,##0.00\\ [$€-40C]'
        worksheet.cell(row=row, column=3).number_format = '[$-40C]d\\ mmmm\\ yyyy;@"[days"'
        worksheet.cell(row=row, column=4).number_format = "[hh]:mm:ss"
        worksheet.cell(row=row, column=5).number_format = '0%" [of days"'
    worksheet.merge_cells("G2:G3")
    worksheet["F2"].hyperlink = "https://example.com/receipts/1"
    # A link on a cell holding no text shows its address, and a link may cover several cells.
    worksheet["F3"].hyperlink = Hyperlink(ref="F3", target="https://example.com/receipts/2")
    worksheet["F4"].hyperlink = Hyperlink(ref="F4", location="Notes!A1")
    worksheet["A2"].comment = Comment("Checked", "Accounting")
    worksheet["J9"].comment = Comment("Beside the table", "Accounting")
    worksheet.print_area = "A1:G4"
    worksheet.print_title_rows = "1:1"
    worksheet.print_title_cols = "A:A"
    worksheet.conditional_formatting.add("B2:B4", cast("Any", formatting_rule).CellIsRule(operator="greaterThan", formula=["10"]))
    validation = cast("Any", DataValidation(type="list", formula1='"Paper,Ink,Pens"'))
    validation.add("A2:A4")
    worksheet.add_data_validation(validation)
    worksheet.add_image(_picture(), "I2")
    chart = cast("Any", BarChart())
    chart.add_data(Reference(worksheet, min_col=2, min_row=1, max_row=4), titles_from_data=True)
    worksheet.add_chart(chart, "I8")
    if has_table:
        worksheet.add_table(Table(displayName="Expenses", ref="A1:G4"))
    sheet_chart = cast("Any", BarChart())
    sheet_chart.add_data(Reference(worksheet, min_col=2, min_row=1, max_row=4), titles_from_data=True)
    cast("Any", workbook.create_chartsheet(title="Chart")).add_chart(sheet_chart)
    notes = workbook.create_sheet(title="Notes")
    notes["A1"] = "Nothing to read here"
    notes.add_image(_picture(), "B2")
    notes.print_area = ["A1:B2", "D1:E2"]
    return workbook_bytes(workbook)


class TestXlsxOrdinaryWorkbooks:
    def test_a_table_reads_the_same_whatever_its_workbook_carries(self) -> None:
        raw_table = _read(raw_bytes=decorated_workbook(has_table=True), table_selector=TableSelector())

        assert raw_table.header == ["item", "amount", "spent_on", "spent_for", "ratio", "receipt", "note"]
        assert [row.cells for row in raw_table.rows] == [
            ["Paper", 12.5, datetime(2026, 3, 4), "1 day, 6:00:00", 0.25, "receipt 1", "first of two"],
            ["Ink", 3, datetime(2026, 3, 5, 10, 30), "0:05:00", 0.5, "https://example.com/receipts/2", "first of two"],
            ["Pens", 7, datetime(2026, 3, 6), "1:00:00", 1, "Notes!A1", "last"],
        ]
        assert raw_table.uncached_formula_columns == frozenset()

    def test_a_sheet_range_reads_the_same_whatever_its_workbook_carries(self) -> None:
        raw_table = _read(raw_bytes=decorated_workbook(has_table=False), table_selector=TableSelector(sheet_range=SheetRange(sheet="Expenses")))

        assert [row.cells[0] for row in raw_table.rows] == ["Paper", "Ink", "Pens"]
        assert [row.cells[-1] for row in raw_table.rows] == ["first of two", "first of two", "last"]

    def test_a_link_over_several_cells_gives_each_empty_one_its_address(self) -> None:
        raw_bytes = with_part_rewritten(
            xlsx_bytes=sheet_workbook(cells={"A1": "item", "B1": "receipt", "A2": "Paper", "A3": "Ink", "B3": "receipt 2", "A4": "Pens"}),
            part_name="xl/worksheets/sheet1.xml",
            rewrite=lambda content: content.replace(
                b"</sheetData>", b'</sheetData><hyperlinks><hyperlink ref="B2:B4" location="Notes!A1"/></hyperlinks>'
            ),
        )

        raw_table = _read(raw_bytes=raw_bytes, table_selector=TableSelector(sheet_range=SheetRange()))

        assert [row.cells for row in raw_table.rows] == [["Paper", "Notes!A1"], ["Ink", "receipt 2"], ["Pens", "Notes!A1"]]

    def test_formulas_sharing_one_text_read_as_the_cells_they_are(self) -> None:
        """Excel stores a formula filled across cells once, the others naming it: totals and running balances included."""
        cells = {
            "A1": "item", "B1": "net", "C1": "gross", "D1": "tax",
            "A2": "Paper", "B2": 10, "A3": "Ink", "B3": 20, "A4": "Pens", "B4": 30,
            "A5": "Total", "A6": "With shipping",
        }  # fmt: skip
        shared_cells = {
            "C2": ("B2*(1+'Rates, 2026'!$A$1)", 0, 11),
            "C3": (None, 0, 22),
            "C4": (None, 0, 33),
            # The cells holding these two texts lie past the range, whose totals line only the cells naming them can tell.
            "F5": ("SUM(F2:F4)", 1, 0),
            "B5": (None, 1, 60),
            "C5": (None, 1, 66),
            "F6": ("F5+5", 2, 5),
            "B6": (None, 2, 65),
            "C6": (None, 2, 71),
        }

        def rewrite(content: bytes) -> bytes:
            text = content.decode("utf-8")
            for address, (formula, shared_index, stored_value) in shared_cells.items():
                reference = f' ref="{address}:F6"' if formula else ""
                cell = f'<c r="{address}"><f t="shared"{reference} si="{shared_index}">{formula or ""}</f><v>{stored_value}</v></c>'
                row_number = address[1:]
                head, row_start, tail = text.partition(f'<row r="{row_number}"')
                row_content, row_end, rest = tail.partition("</row>")
                text = head + row_start + row_content + cell + row_end + rest
            return text.encode("utf-8")

        raw_bytes = with_part_rewritten(
            xlsx_bytes=sheet_workbook(cells=cells, other_sheets=("Rates, 2026",)), part_name="xl/worksheets/sheet1.xml", rewrite=rewrite
        )

        raw_table = _read(raw_bytes=raw_bytes, table_selector=TableSelector(sheet_range=SheetRange(sheet="Expenses")))

        # The totals line and the line under it, which their shared formulas tell, are no data rows.
        assert raw_table.header == ["item", "net", "gross", "tax"]
        assert [row.cells for row in raw_table.rows] == [["Paper", 10, 11, None], ["Ink", 20, 22, None], ["Pens", 30, 33, None]]
