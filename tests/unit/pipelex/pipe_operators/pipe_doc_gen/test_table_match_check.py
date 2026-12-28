import pytest

from pipelex.cogt.doc_gen.input_shape import InputShape, InputShapeKind
from pipelex.pipe_operators.doc_gen.table_match_check import RecordLists, record_lists, table_match_fields_refusal
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.work_policy import WorkMeasure, WorkPlace
from tests.helpers.recording_work_policy import recording_work_policy


def _list_of_records(**kinds: InputShapeKind) -> InputShape:
    fields = {field_name: InputShape(kind=kind) for field_name, kind in kinds.items()}
    return InputShape(kind=InputShapeKind.LIST, item=InputShape(kind=InputShapeKind.STRUCTURE, fields=fields))


def _found_in_a_report() -> RecordLists:
    """A report whose `annex` holds two lists of records and a value of no declared shape."""
    annex = InputShape(
        kind=InputShapeKind.STRUCTURE,
        fields={
            "expenses": _list_of_records(merchant=InputShapeKind.TEXT),
            "photos": _list_of_records(code=InputShapeKind.IMAGE),
            "extra": InputShape(kind=InputShapeKind.ANY),
        },
    )
    return record_lists(input_shapes={"report": InputShape(kind=InputShapeKind.STRUCTURE, fields={"annex": annex})})


class TestTableMatchCheck:
    EXPENSES_FINDING = "the records of 'report.annex.expenses' have no field 'code' to match a row's key by (their fields: 'merchant')"
    PHOTOS_FINDING = "the key field 'code' of the records of 'report.annex.photos' holds a image, not one value a cell can hold"

    def test_the_lists_below_one_structure_share_the_path_leading_to_them(self) -> None:
        found = _found_in_a_report()

        expenses, photos = found.lists
        assert (expenses.path.written(), photos.path.written()) == ("report.annex.expenses", "report.annex.photos")
        assert expenses.path.parent is photos.path.parent

    def test_a_refusal_names_every_list_and_states_its_text_to_the_work_policy(self) -> None:
        found = RecordLists(lists=_found_in_a_report().lists, undeclared_paths=[])
        findings = f"{self.EXPENSES_FINDING}; {self.PHOTOS_FINDING}"

        with recording_work_policy() as policy:
            refusal = table_match_fields_refusal(found=found, match_on=["code"], match_row=None)

        assert refusal is not None
        assert refusal[0] == "match_on"
        assert refusal[1].endswith(f"so no Table could be updated: {findings}")
        stated = policy.amounts_at(place=WorkPlace.INPUT_SHAPES, measure=WorkMeasure.CHARACTERS)
        assert stated == [len(self.EXPENSES_FINDING), len(findings)]

        with recording_work_policy(limits={WorkPlace.INPUT_SHAPES: len(self.EXPENSES_FINDING)}), pytest.raises(WorkRefusedError):
            table_match_fields_refusal(found=found, match_on=["code"], match_row=None)

    def test_a_step_that_passes_writes_no_path(self) -> None:
        with recording_work_policy() as policy:
            assert table_match_fields_refusal(found=_found_in_a_report(), match_on=["code"], match_row=None) is None
        assert policy.requests == []

    @pytest.mark.parametrize(
        ("text", "is_path", "is_led_to"),
        [
            ("report.annex.extra", True, True),
            ("report.annex.extra.lines", False, True),
            ("report.annex.extras", False, False),
            ("report.annex", False, False),
            ("report.index.extra", False, False),
            ("report_annex.extra", False, False),
        ],
    )
    def test_a_path_is_compared_with_a_written_one(self, text: str, is_path: bool, is_led_to: bool) -> None:
        (path,) = _found_in_a_report().undeclared_paths

        assert path.is_written_as(text=text) is is_path
        assert path.leads_to(text=text) is is_led_to
