"""The library check of a `PipeDocGen` update: some list of records of the step's data carries the fields it matches by.

Under `table_fill = "update"`, a list of records the step's data holds may fill a Table of the template, which the engine
finds by the list's name. Which list fills which Table is known only once the template is read, so the load cannot hold a
given list to the fields `match_on` or `match_row` names: it refuses the step only when no list carries every one of
them with a kind that can match a row, since then no Table could be updated. A Table filled from a list lacking the
fields, or holding one of a kind that cannot match, is the engine's to refuse, at its template check and at the fill
(`RenderJob`). The lists are
those where a Table can be filled from: an input that is a list of records, and a list of records a structured input
holds in a field, at any depth through structures. A list inside a list fills no Table, so the records of a list are not
searched further.
"""

from collections.abc import Iterable
from typing import NamedTuple

from pipelex.cogt.doc_gen.input_shape import InputShape, InputShapeKind
from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work


class DataPath(NamedTuple):
    """The path of a value in a step's data, its input's name first, such as `report.line_items`.

    It holds its last name and the path above it, so the values below one structure share the names leading to them, and a
    path is written out only where a refusal names it.
    """

    name: str
    parent: "DataPath | None"
    length: int
    """How many characters it takes written out."""

    @classmethod
    def of_input(cls, *, input_name: str) -> "DataPath":
        return cls(name=input_name, parent=None, length=len(input_name))

    def of_field(self, *, field_name: str) -> "DataPath":
        return DataPath(name=field_name, parent=self, length=self.length + 1 + len(field_name))

    def written(self) -> str:
        names: list[str] = []
        path: DataPath | None = self
        while path is not None:
            names.append(path.name)
            path = path.parent
        return ".".join(reversed(names))

    def is_written_as(self, *, text: str) -> bool:
        """Whether `text` is this path."""
        return len(text) == self.length and self._starts(text=text)

    def leads_to(self, *, text: str) -> bool:
        """Whether `text` is this path or the path of a value below it."""
        return (len(text) == self.length or text[self.length : self.length + 1] == ".") and self._starts(text=text)

    def _starts(self, *, text: str) -> bool:
        path: DataPath | None = self
        while path is not None:
            start = path.length - len(path.name)
            if not text.startswith(path.name, start) or (start and text[start - 1] != "."):
                return False
            path = path.parent
        return True


class RecordList(NamedTuple):
    """A list of records in a step's data, which a Table of its template may be filled from."""

    path: DataPath

    fields: dict[str, InputShape]
    """The shape of each field of its records, by name."""


class RecordLists(NamedTuple):
    """The lists of records a step's data holds, and the paths of the values whose shape is not declared."""

    lists: list[RecordList]
    undeclared_paths: list[DataPath]
    """Values that may hold a list of records unseen, such as a JSON input: a check cannot tell what they hold."""


def _holds_one_value(*, kind: InputShapeKind) -> bool:
    """Whether a field of this kind holds one value a cell can equal, as a key field must; `ANY` cannot be told, so it passes."""
    match kind:
        case (
            InputShapeKind.TEXT
            | InputShapeKind.MARKDOWN
            | InputShapeKind.HTML
            | InputShapeKind.NUMBER
            | InputShapeKind.BOOLEAN
            | InputShapeKind.DATE
            | InputShapeKind.DATETIME
            | InputShapeKind.TIME
            | InputShapeKind.ANY
        ):
            return True
        case InputShapeKind.STRUCTURE | InputShapeKind.LIST | InputShapeKind.IMAGE | InputShapeKind.DOCUMENT:
            return False


def _holds_a_position(*, kind: InputShapeKind) -> bool:
    """Whether a field of this kind can hold a row's position, an integer; `ANY` cannot be told, so it passes."""
    match kind:
        case InputShapeKind.NUMBER | InputShapeKind.ANY:
            return True
        case (
            InputShapeKind.TEXT
            | InputShapeKind.MARKDOWN
            | InputShapeKind.HTML
            | InputShapeKind.BOOLEAN
            | InputShapeKind.DATE
            | InputShapeKind.DATETIME
            | InputShapeKind.TIME
            | InputShapeKind.STRUCTURE
            | InputShapeKind.LIST
            | InputShapeKind.IMAGE
            | InputShapeKind.DOCUMENT
        ):
            return False


def record_lists(*, input_shapes: dict[str, InputShape]) -> RecordLists:
    """The lists of records a step's data holds, by their path, in the order its inputs and fields are declared."""
    found = RecordLists(lists=[], undeclared_paths=[])
    for input_name, shape in input_shapes.items():
        _collect(shape=shape, path=DataPath.of_input(input_name=input_name), found=found)
    return found


def _collect(*, shape: InputShape, path: DataPath, found: RecordLists) -> None:
    match shape.kind:
        case InputShapeKind.LIST:
            item = shape.item
            if item is None:
                found.undeclared_paths.append(path)
                return
            match item.kind:
                case InputShapeKind.STRUCTURE:
                    found.lists.append(RecordList(path=path, fields=item.fields))
                case InputShapeKind.ANY:
                    found.undeclared_paths.append(path)
                case (
                    InputShapeKind.TEXT
                    | InputShapeKind.MARKDOWN
                    | InputShapeKind.HTML
                    | InputShapeKind.NUMBER
                    | InputShapeKind.BOOLEAN
                    | InputShapeKind.DATE
                    | InputShapeKind.DATETIME
                    | InputShapeKind.TIME
                    | InputShapeKind.IMAGE
                    | InputShapeKind.DOCUMENT
                    | InputShapeKind.LIST
                ):
                    # Single values, files or lists of lists: nothing a Table's rows are filled from.
                    pass
        case InputShapeKind.STRUCTURE:
            for field_name, field_shape in shape.fields.items():
                _collect(shape=field_shape, path=path.of_field(field_name=field_name), found=found)
        case InputShapeKind.ANY:
            found.undeclared_paths.append(path)
        case (
            InputShapeKind.TEXT
            | InputShapeKind.MARKDOWN
            | InputShapeKind.HTML
            | InputShapeKind.NUMBER
            | InputShapeKind.BOOLEAN
            | InputShapeKind.DATE
            | InputShapeKind.DATETIME
            | InputShapeKind.TIME
            | InputShapeKind.IMAGE
            | InputShapeKind.DOCUMENT
        ):
            pass


def table_match_fields_refusal(*, found: RecordLists, match_on: list[str] | None, match_row: str | None) -> tuple[str, str] | None:
    """Why no Table of the step could be updated by the fields it matches records to rows by, with the blueprint field at fault, or None.

    A list of records qualifies when it carries every field the update matches by, each of a kind that can match a row:
    one value for each `match_on` field, an integer or number for the `match_row` field. Which list fills which Table is
    the engine's to know, so the step passes as soon as one list qualifies, whatever the others hold. It is refused when
    its data holds no list of records, or when no list qualifies; a value whose shape is not declared, such as a JSON
    input, may hold a list that qualifies, so it spares the step the second refusal.

    Returns:
        The blueprint field, `match_on` or `match_row`, and the finding: with one list, the clause naming the list, the
        field and why; with several, each list's clause joined, the blueprint field being the first list's.

    Raises:
        WorkRefusedError: The work policy refuses the text naming the lists (`joined_texts`).
    """
    match_field = "match_on" if match_on is not None else "match_row"
    if not found.lists and not found.undeclared_paths:
        return (
            match_field,
            (
                "'table_fill = \"update\"' writes the records of a list into the rows of the Table it fills, and none of "
                "the step's inputs holds a list of records: declare one, such as 'ExpenseCompletion[]'"
            ),
        )
    faults: list[_MatchFault] = []
    for record_list in found.lists:
        fault = _match_fault(fields=record_list.fields, match_on=match_on, match_row=match_row)
        if fault is None:
            return None
        faults.append(fault)
    if found.undeclared_paths:
        return None
    # Written only now that the step is refused: a clause names its list by its whole path.
    findings = joined_texts(
        texts=(_fault_finding(record_list=record_list, fault=fault) for record_list, fault in zip(found.lists, faults, strict=True)), separator="; "
    )
    if len(faults) == 1:
        return faults[0].match_field, findings
    return (
        faults[0].match_field,
        f"no list of records of the step's data carries every field the update matches rows by, so no Table could be updated: {findings}",
    )


def joined_texts(*, texts: Iterable[str], separator: str) -> str:
    """The texts of a refusal joined, their characters asked of the work policy as they add up, since each names a list by its path.

    Raises:
        WorkRefusedError: The policy refuses the characters the text would hold.
    """
    kept: list[str] = []
    characters = 0
    for text in texts:
        characters += len(text) + (len(separator) if kept else 0)
        check_work(place=WorkPlace.INPUT_SHAPES, amounts={WorkMeasure.CHARACTERS: characters})
        kept.append(text)
    return separator.join(kept)


class _MatchFault(NamedTuple):
    """Why a list of records cannot be matched to rows."""

    match_field: str
    """The blueprint field at fault, `match_on` or `match_row`."""
    field_name: str
    """The records' field it names."""
    kind: InputShapeKind | None
    """The kind that field has, which cannot match a row, or None when the records have no such field."""


def _match_fault(*, fields: dict[str, InputShape], match_on: list[str] | None, match_row: str | None) -> _MatchFault | None:
    """The first field the update matches by that a list's records lack, else the first of a kind that cannot match a row, else None."""
    for key_field in match_on or []:
        if key_field not in fields:
            return _MatchFault(match_field="match_on", field_name=key_field, kind=None)
    if match_row is not None and match_row not in fields:
        return _MatchFault(match_field="match_row", field_name=match_row, kind=None)
    for key_field in match_on or []:
        if not _holds_one_value(kind=fields[key_field].kind):
            return _MatchFault(match_field="match_on", field_name=key_field, kind=fields[key_field].kind)
    if match_row is not None and not _holds_a_position(kind=fields[match_row].kind):
        return _MatchFault(match_field="match_row", field_name=match_row, kind=fields[match_row].kind)
    return None


def _fault_finding(*, record_list: RecordList, fault: _MatchFault) -> str:
    """The clause of a refusal saying why a list of records cannot be matched to rows."""
    path = record_list.path.written()
    is_row = fault.match_field == "match_row"
    if fault.kind is None:
        available = ", ".join(f"'{field_name}'" for field_name in record_list.fields) or "none"
        if is_row:
            return f"the records of '{path}' have no field '{fault.field_name}' holding their row's position (their fields: {available})"
        return f"the records of '{path}' have no field '{fault.field_name}' to match a row's key by (their fields: {available})"
    if is_row:
        return f"the field '{fault.field_name}' of the records of '{path}' holds a row's position, so it must be an integer or a number field"
    return f"the key field '{fault.field_name}' of the records of '{path}' holds a {fault.kind}, not one value a cell can hold"
