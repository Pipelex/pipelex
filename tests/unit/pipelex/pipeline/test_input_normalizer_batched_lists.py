"""Whether the step of a batch is certain to run with a file: every list the batches around it go through holds an item."""

import itertools
from typing import Any

from pydantic import Field
from pytest_mock import MockerFixture

from pipelex.core.concepts.file_format_sites import FILE_LIST_ITEM_SEGMENT, UNTRACKED_LIST, FileFormatReceiver, FileFormatSites
from pipelex.core.memory.absence import AbsenceKind, AbsenceRecord
from pipelex.core.stuffs.gap_content import GapContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.pipeline import input_normalizer

_ITEM = FILE_LIST_ITEM_SEGMENT
_NO_SITES = FileFormatSites(root_formats=None, root_fields=None)


class _Case(StructuredContent):
    files: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class _Folder(StructuredContent):
    tags: list[str] = Field(default_factory=list)


class _FiledCase(StructuredContent):
    folders: list[_Folder] = Field(default_factory=list[_Folder])


def _entry_contents() -> dict[str, Any]:
    cases = [_Case(files=["one.pdf", "two.pdf"], notes=[]), _Case(files=[], notes=["read"]), _Case(files=["three.pdf"], notes=["read"])]
    return {"cases": ListContent[_Case](items=cases), "nothing": ListContent[_Case](items=[])}


def _receiver(*, consumed_path: tuple[str, ...], batched_lists: tuple[tuple[str, ...], ...]) -> FileFormatReceiver:
    return FileFormatReceiver(consumed_path=consumed_path, sites=_NO_SITES, pipe_code="read_file", batched_lists=batched_lists)


def _reaches(
    *, mocker: MockerFixture, receiver: FileFormatReceiver, paths: list[tuple[str | int, ...]], entry_contents: dict[str, Any] | None = None
) -> list[bool]:
    """The answer for each file, all of them asked of one preparation."""
    context = mocker.MagicMock(entry_contents=entry_contents or _entry_contents(), batched_lists_holding_items={})
    receiver_reaches_file = input_normalizer._receiver_reaches_file  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
    return [receiver_reaches_file(receiver=receiver, file_input_path=path, context=context) for path in paths]


class TestInputNormalizerBatchedLists:
    def test_the_list_of_the_file_s_own_item_decides(self, mocker: MockerFixture) -> None:
        """Batched over the cases, then over each case's notes: only the case holding the file is looked at."""
        receiver = _receiver(consumed_path=("cases", _ITEM, "files", _ITEM), batched_lists=(("cases",), ("cases", _ITEM, "notes")))

        answers = _reaches(mocker=mocker, receiver=receiver, paths=[("cases", 0, "files", 0), ("cases", 0, "files", 1), ("cases", 2, "files", 0)])

        assert answers == [False, False, True]

    def test_a_list_apart_from_the_file_decides_by_any_of_its_items(self, mocker: MockerFixture) -> None:
        """A file every branch shares is received as soon as one of the lists gone through holds an item."""
        for batched_lists, expected in (
            ((("cases",),), True),
            ((("cases", _ITEM, "notes"),), True),
            ((("nothing",),), False),
            ((("nothing", _ITEM, "notes"),), False),
            ((("cases",), ("nothing",)), False),
            ((("absent",),), False),
            ((UNTRACKED_LIST,), False),
            ((), True),
        ):
            assert _reaches(mocker=mocker, receiver=_receiver(consumed_path=("form",), batched_lists=batched_lists), paths=[("form",)]) == [expected]

    def test_a_list_whose_every_item_is_missing_runs_nothing(self, mocker: MockerFixture) -> None:
        gap = GapContent(record=AbsenceRecord(variable_name="cases", kind=AbsenceKind.NOT_PROVIDED, reason="left out"))
        receiver = _receiver(consumed_path=("form",), batched_lists=(("cases",),))
        for items, expected in (([gap, gap], False), ([gap, _Case()], True)):
            entry_contents = {"cases": ListContent[Any](items=items)}

            assert _reaches(mocker=mocker, receiver=receiver, paths=[("form",)], entry_contents=entry_contents) == [expected]

    def test_two_batches_over_one_list_leave_the_step_to_judge(self, mocker: MockerFixture) -> None:
        receiver = _receiver(consumed_path=("cases", _ITEM, "files", _ITEM), batched_lists=(("cases",), ("cases",), ("cases", _ITEM, "files")))

        assert _reaches(mocker=mocker, receiver=receiver, paths=[("cases", 0, "files", 0)]) == [False]

    def test_an_answer_does_not_depend_on_the_files_asked_about_before(self, mocker: MockerFixture) -> None:
        paths: list[tuple[str | int, ...]] = [("cases", 0, "files", 0), ("cases", 0, "files", 1), ("cases", 2, "files", 0)]
        lists: list[tuple[str, ...]] = [("cases",), ("cases", _ITEM, "files"), ("cases", _ITEM, "notes"), ("nothing",)]
        for batched_lists in itertools.product(lists, repeat=2):
            receiver = _receiver(consumed_path=("cases", _ITEM, "files", _ITEM), batched_lists=batched_lists)
            alone = [_reaches(mocker=mocker, receiver=receiver, paths=[path])[0] for path in paths]

            assert _reaches(mocker=mocker, receiver=receiver, paths=paths) == alone
            assert _reaches(mocker=mocker, receiver=receiver, paths=paths[::-1]) == alone[::-1]

    def test_a_list_is_gone_through_once_for_all_the_files_it_decides(self, mocker: MockerFixture) -> None:
        spy = mocker.spy(input_normalizer, "_batched_lists_holding_items")
        receiver = _receiver(consumed_path=("forms", _ITEM), batched_lists=(("cases", _ITEM, "notes"),))

        assert _reaches(mocker=mocker, receiver=receiver, paths=[("forms", position) for position in range(50)]) == [True] * 50
        assert spy.call_count == 1

    def test_the_lists_of_the_files_own_items_are_gone_through_once(self, mocker: MockerFixture) -> None:
        """Files each held by an item of a list gathered across the cases: each one's own list decides, and one reading serves them all."""
        spy = mocker.spy(input_normalizer, "_batched_lists_holding_items")
        folders = [_Folder(tags=["read"] if position % 3 else []) for position in range(30)]
        entry_contents = {
            "cases": ListContent[_FiledCase](items=[_FiledCase(folders=folders), _FiledCase(), _FiledCase(folders=[_Folder(tags=["read"])])])
        }
        receiver = _receiver(
            consumed_path=("cases", _ITEM, "folders", _ITEM, "document"),
            batched_lists=(("cases", _ITEM, "folders"), ("cases", _ITEM, "folders", _ITEM, "tags")),
        )
        paths: list[tuple[str | int, ...]] = [("cases", 0, "folders", position, "document") for position in range(30)]

        answers = _reaches(mocker=mocker, receiver=receiver, paths=paths, entry_contents=entry_contents)

        # The first folder of the last case has a tag, so a branch runs with a first folder.
        assert answers == [position == 0 or position % 3 != 0 for position in range(30)]
        assert spy.call_count == len(receiver.batched_lists)
