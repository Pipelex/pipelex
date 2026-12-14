"""A batch's branch leaves out the constraints on the files the other items hold, and no other constraint."""

import pytest
from pytest_mock import MockerFixture

from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.pipe_controllers.batch import branch_file_constraints
from pipelex.pipe_controllers.batch.branch_file_constraints import BranchFileConstraints
from pipelex.system.entry_file_reads import entry_file_url_digest
from pipelex.system.fetched_file_constraints import FetchedFileConstraint

FIRST_URL = "https://example.com/first.csv"
SECOND_URL = "https://example.com/second.csv"
REFERENCE_URL = "https://example.com/reference.csv"


def _constraint(*, url: str, pipe_code: str = "read_every_table", slot_name: str = "tables") -> FetchedFileConstraint:
    return FetchedFileConstraint(
        url_digest=entry_file_url_digest(url=url),
        pipe_code=pipe_code,
        slot_name=slot_name,
        mime_type_path="mime_type",
        formats=("csv",),
        concept_ref="native.Document",
        is_callers=True,
    )


ON_FIRST = _constraint(url=FIRST_URL)
ON_SECOND = _constraint(url=SECOND_URL)
ON_REFERENCE = _constraint(url=REFERENCE_URL, pipe_code="check_tables", slot_name="reference")


class TestBranchFileConstraints:
    def test_each_branch_of_a_wide_batch_carries_its_own_item_s_constraints_and_the_shared_ones(self):
        urls = [f"https://example.com/table-{index}.csv" for index in range(300)]
        enclosing = [_constraint(url=url, pipe_code="check_tables") for url in urls]
        own = [_constraint(url=url) for url in urls]
        branches = BranchFileConstraints.make(
            constraints=(*enclosing, ON_REFERENCE, *own),
            items=[DocumentContent(url=url) for url in urls],
            shared_contents=[TextContent(text="kitchen")],
        )
        for index in range(len(urls)):
            # In the order they are in force, the outermost pipe's first.
            assert branches.for_branch(branch_index=index) == (enclosing[index], ON_REFERENCE, own[index])

    def test_a_file_two_items_hold_is_held_to_its_slots_in_both(self):
        items = [DocumentContent(url=FIRST_URL), DocumentContent(url=SECOND_URL), DocumentContent(url=FIRST_URL)]
        branches = BranchFileConstraints.make(constraints=(ON_FIRST, ON_SECOND), items=items, shared_contents=[])
        assert [branches.for_branch(branch_index=index) for index in range(3)] == [(ON_FIRST,), (ON_SECOND,), (ON_FIRST,)]

    @pytest.mark.parametrize(
        ("shared_content", "expected_of_first", "expected_of_second"),
        [
            pytest.param(DocumentContent(url=SECOND_URL), (ON_FIRST, ON_SECOND), (ON_SECOND,), id="another-item-s-file"),
            pytest.param(
                ListContent[DocumentContent](items=[DocumentContent(url=FIRST_URL), DocumentContent(url=SECOND_URL)]),
                (ON_FIRST, ON_SECOND),
                (ON_FIRST, ON_SECOND),
                id="the-batched-list",
            ),
        ],
    )
    def test_a_file_every_branch_is_given_is_held_to_its_slots_in_every_branch(
        self,
        shared_content: StuffContent,
        expected_of_first: tuple[FetchedFileConstraint, ...],
        expected_of_second: tuple[FetchedFileConstraint, ...],
    ):
        items = [DocumentContent(url=FIRST_URL), DocumentContent(url=SECOND_URL)]
        branches = BranchFileConstraints.make(constraints=(ON_FIRST, ON_SECOND), items=items, shared_contents=[shared_content])
        assert branches.for_branch(branch_index=0) == expected_of_first
        assert branches.for_branch(branch_index=1) == expected_of_second

    def test_a_lone_surrogate_beside_an_address_or_inside_one_stops_nothing(self):
        """A text may hold half a character, as a model's output or a caller's JSON can; no text is read for addresses."""
        items = [
            DocumentContent(url=FIRST_URL, title="\ud800"),
            TextContent(text=f"\ud800 {SECOND_URL}"),
            DocumentContent(url="https://example.com/\ud800"),
        ]
        branches = BranchFileConstraints.make(
            constraints=(ON_FIRST, ON_SECOND), items=items, shared_contents=[TextContent(text=f"\ud800 {FIRST_URL}")]
        )
        assert [branches.for_branch(branch_index=index) for index in range(3)] == [(ON_FIRST, ON_SECOND), (ON_SECOND,), (ON_SECOND,)]

    def test_a_batch_held_to_no_format_walks_no_value(self, mocker: MockerFixture):
        walk = mocker.spy(branch_file_constraints, "iter_every_file_content")
        branches = BranchFileConstraints.make(
            constraints=(), items=[DocumentContent(url=FIRST_URL)], shared_contents=[DocumentContent(url=REFERENCE_URL)]
        )
        assert branches.for_branch(branch_index=0) == ()
        assert walk.call_count == 0
