from typing import Any, ClassVar, Self

from mthds.protocol.problem.registry import CoreCode, InputTooLargeUnit
from typing_extensions import override

from pipelex.errors.error_code_declaration import ErrorCodeDeclaration, ErrorCodeSet
from pipelex.errors.problem import ProblemLocation, make_location
from pipelex.system.exceptions import ToolError

# The configuration a table read refused by the content generator names: the plugins that provide the orchestrator.
TABLE_READER_COMPONENT = "runtime.plugins"


class CsvError(ToolError):
    """Base for CSV codec errors, also raised directly.

    CSV problems are mostly caller-fixable input issues (a missing/unreadable file, a header
    that does not match the row concept, a cell that cannot be coerced), so the default is
    ``input.invalid``. Writing a table the CLI's ``--save-csv`` asked for is
    ``request.invalid``, and a delimiter or a row the codec was handed by its own caller is
    ``runtime.unexpected``. A table input refused before the codec reads it says what happened instead: a URL that
    does not parse is ``input.file_unreadable``, a URL that is not a local path, which this runtime does not read a
    table from, ``request.unsupported``, and a concept with no structure class to read rows into
    ``method.concept_invalid``.

    The codec reads a file and does not know the run input it was given as: the site that does names it with
    :meth:`with_input`, which gives the problem its ``location.input`` and, for a code declaring it, its ``input``.
    """

    error_code: ClassVar[ErrorCodeDeclaration] = ErrorCodeSet(
        default=CoreCode.INPUT_INVALID,
        others=(
            CoreCode.REQUEST_INVALID,
            CoreCode.RUNTIME_UNEXPECTED,
            CoreCode.INPUT_FILE_UNREADABLE,
            CoreCode.REQUEST_UNSUPPORTED,
            CoreCode.METHOD_CONCEPT_INVALID,
        ),
    )

    def __init__(self, message: str):
        super().__init__(message)
        # The run input the table was given as, which the site that knows it gives.
        self.input_name: str | None = None

    def with_input(self, *, input_name: str | None) -> Self:
        """Name the run input the table was given as, where the site raising or catching the error knows it.

        Returns:
            This error, so that the site can raise it.
        """
        self.input_name = input_name
        return self

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"input": self.input_name}

    @override
    def problem_location(self) -> ProblemLocation | None:
        return make_location(input_name=self.input_name)


class CsvReadError(CsvError):
    """Raised when a CSV file cannot be opened, decoded, or parsed.

    Wraps the raw ``OSError`` (missing file, bad path), ``UnicodeDecodeError`` (wrong
    encoding), and ``csv.Error`` (malformed quoting) at the codec boundary so no raw
    third-party exception escapes into core/runner.
    """

    error_code = CoreCode.INPUT_FILE_UNREADABLE


class CsvFlatnessError(CsvError):
    """Raised when a concept used with CSV is not flat.

    A CSV row concept must have scalar fields only (``text``/``integer``/``number``/
    ``boolean``/``date`` plus optionals and ``Literal``/choice-constrained scalars).
    A nested/list/dict/concept-typed/``Union``/``Any`` field is rejected, naming the
    offending field and telling the author to project to a flat concept first.
    """

    error_code = CoreCode.INPUT_INVALID


class CsvColumnError(CsvError):
    """Raised when CSV headers do not line up with the row concept's fields.

    Covers an unexpected extra column, a missing required column, and duplicate or
    blank header cells. A missing *optional* column is NOT an error: a nullable field
    is set to ``None`` for all rows, while a non-nullable field with a default keeps
    that default.
    """

    error_code = CoreCode.INPUT_INVALID


class CsvCoercionError(CsvError):
    """Raised when a CSV cell value cannot be coerced to its declared field type.

    Carries the 1-based row/column, the concept, and the field so the author can find
    the offending cell.
    """

    error_code = CoreCode.INPUT_INVALID


class TableSelectionError(CsvError):
    """Raised when the table a step reads cannot be chosen in the file it was given.

    A workbook holding no Table or named range of the name the step gives, or, when the step names none, a workbook
    holding several Tables or none; a workbook holding no worksheet of the name a sheet range gives, or, when it names
    none, several worksheets, and a worksheet holding several Tables; a name defined more than once; and a CSV file given
    to a step that names a Table or a sheet range, which a CSV file has none of. The refusal names what the workbook
    holds, so the caller can fix the file or the author the step.
    """

    error_code = CoreCode.INPUT_INVALID


class TableRangeUnclearError(CsvError):
    """Raised when the rows a step names in a workbook do not form one range whose extent is certain.

    A sheet range whose header row, columns or end the rules of `pipelex.cogt.doc_gen.sheet_range` cannot settle, such as
    a value below the blank row that ends the data or a merged header cell, and a named range that refers to anything but
    one rectangular range of cells. The input's fault, ``input.invalid``: the file is the caller's to fix, or to turn into
    an Excel Table. The refusal names the sheet and the cell by its address, never a cell's value, which is the run's data.
    """

    error_code = CoreCode.INPUT_INVALID

    def __init__(self, message: str, *, sheet: str | None, cell: str | None):
        super().__init__(message)
        # The worksheet the range lies on, when one is known, and the cell, by its address on that sheet, that made the
        # range unclear, when one cell did.
        self.sheet = sheet
        self.cell = cell


class TableFileTypeUnsupportedError(CsvError):
    """Raised when the file a step reads a table from is neither an Excel workbook (`.xlsx`) nor a CSV file.

    The format is judged from the file's bytes first, then from its media type, then from its name. The input's fault,
    ``input.file_type_unsupported``: the step reads tables, while the file changes from run to run.
    """

    error_code = CoreCode.INPUT_FILE_TYPE_UNSUPPORTED


class TableReaderMisconfiguredError(ToolError):
    """Raised by a content generator that cannot read a table from a document, which a `PipeStructure` step asked for.

    A fault of the deployment, ``runtime.misconfigured``: the orchestrator's content generator predates the table read,
    and the plugin providing it must be updated.
    """

    error_code = CoreCode.RUNTIME_MISCONFIGURED

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"component": TABLE_READER_COMPONENT}


class TableTooLargeError(CsvError):
    """Raised when a spreadsheet is larger than the runtime reads, before its cells are read.

    ``input.too_large``, the input's fault, with ``limit`` and ``size`` in the ``unit`` the bound counts: ``bytes`` for a
    workbook whose parts, decompressed, or whose formulas filled across cells, once written in each, would pass
    ``[runtime.table_reading] max_workbook_uncompressed_bytes``, and ``cells`` for a region, or for merged and linked ranges,
    spanning more cells than ``max_table_cells``. A region's are counted as the standard counts them: its header row and
    data rows times its columns. A CSV file is counted as it is parsed and refused at the first record past the bound, so
    its ``size`` is the cells counted so far, already past ``limit``.
    """

    error_code = CoreCode.INPUT_TOO_LARGE

    def __init__(self, message: str, *, limit: int, size: int, unit: InputTooLargeUnit):
        super().__init__(message)
        # The bound the spreadsheet passed, and how far it went past it, both counted in `unit`.
        self.limit = limit
        self.size = size
        self.unit = unit

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"input": self.input_name, "limit": self.limit, "size": self.size, "unit": self.unit}


class UnreadableFormulaError(ValueError):
    """A formula no spreadsheet writes: a text, a sheet title or a bracket nothing closes, or an unknown error code."""
