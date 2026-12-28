from __future__ import annotations

from contextlib import nullcontext
from typing import TYPE_CHECKING

import pytest
from mthds.protocol.problem.registry import CoreCode

from pipelex.cogt.doc_gen import layout_builder
from pipelex.cogt.doc_gen.exceptions import DocGenLayoutTooLargeError
from pipelex.cogt.doc_gen.layout_builder import build_layout_document
from pipelex.config import DOC_GEN_LIMITS_FALLBACK
from pipelex.core.stuffs.markdown_content import MarkdownContent
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.errors.problem import ProblemView
from tests.helpers.markdown_documents import fenced_manifests

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

    from pipelex.core.stuffs.stuff_content import StuffContent


class _Tagged(StructuredContent):
    tags: list[str]


class _Pair(StructuredContent):
    first: StructuredContent | TextContent
    second: StructuredContent | TextContent


class _Line(StructuredContent):
    label: str


class _Sheet(StructuredContent):
    lines: list[_Line]


class _TableBook(StructuredContent):
    sheets: list[_Sheet]


def _value_shared_by_both_fields(*, depth: int) -> StructuredContent:
    """A structure whose two fields hold the same value, `depth` levels deep, as construct steps copying one input build it."""
    value: StructuredContent | TextContent = TextContent(text="A short note.")
    for _ in range(depth):
        value = _Pair(first=value, second=value)
    assert isinstance(value, StructuredContent)
    return value


class TestLayoutBuilderLimits:
    def test_a_value_shared_by_many_fields_is_refused_quickly_naming_its_input(self, mocker: MockerFixture) -> None:
        """A value shared by both fields at every level would lay out over a hundred thousand copies: the walk stops at the
        cell limit, so the refusal comes after a few hundred values whatever the depth. The work is counted, not timed, so
        the test holds on a slow machine.
        """
        limits = DOC_GEN_LIMITS_FALLBACK.model_copy(update={"max_layout_cells": 1000})
        walked_values = mocker.spy(layout_builder, "_blocks_for_value")
        with pytest.raises(DocGenLayoutTooLargeError) as exc_info:
            build_layout_document(title="Report", named_contents=[("report", _value_shared_by_both_fields(depth=16))], limits=limits)
        assert walked_values.call_count <= 1000
        caller = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert caller.code == CoreCode.INPUT_TOO_LARGE
        assert caller.params is not None
        wire = caller.params.as_wire()
        assert wire["input"] == "report"
        assert wire["unit"] == "cells"
        assert wire["limit"] == 1000
        # Refused at the first block past the limit: one heading or one field past it, never the rest of the value.
        assert 1000 < wire["size"] <= 1002

    def test_a_shared_value_within_the_limits_is_laid_out_in_every_field(self) -> None:
        document = build_layout_document(title="Report", named_contents=[("report", _value_shared_by_both_fields(depth=3))])
        assert document.model_dump_json().count("A short note.") == 8

    def test_text_past_the_limit_is_refused_naming_the_input_laying_it_out(self) -> None:
        limits = DOC_GEN_LIMITS_FALLBACK.model_copy(update={"max_layout_text_bytes": 1000})
        named_contents: list[tuple[str, StuffContent]] = [("summary", TextContent(text="Short.")), ("details", TextContent(text="word " * 300))]
        with pytest.raises(DocGenLayoutTooLargeError, match="'details'") as exc_info:
            build_layout_document(title="Report", named_contents=named_contents, limits=limits)
        assert exc_info.value.problem_params() == {"input": "details", "limit": 1000, "size": exc_info.value.size, "unit": "bytes"}

    def test_the_path_each_table_keeps_counts_as_text(self) -> None:
        """A long input name is written again in the path of every table under it, so each path counts toward the text limit."""
        name = "invoice_" + "x" * 1000
        report = _TableBook(sheets=[_Sheet(lines=[_Line(label="a")]) for _ in range(50)])
        laid_out = build_layout_document(title="Report", named_contents=[(name, report)])
        assert f'"path":"{name}.sheets.49.lines"' in laid_out.model_dump_json()

        limits = DOC_GEN_LIMITS_FALLBACK.model_copy(update={"max_layout_text_bytes": 20_000})
        with pytest.raises(DocGenLayoutTooLargeError):
            build_layout_document(title="Report", named_contents=[(name, report)], limits=limits)
        short_named = build_layout_document(title="Report", named_contents=[("invoice", report)], limits=limits)
        assert '"path":"invoice.sheets.49.lines"' in short_named.model_dump_json()

    def test_a_markdown_table_counts_every_cell_its_rows_are_padded_to(self) -> None:
        """A table's short rows parse as wide as its header, so a few bytes of Markdown can make many cells."""
        header = "|" + "|".join(f" c{index} " for index in range(20)) + "|"
        delimiter = "|" + "|".join(" --- " for _ in range(20)) + "|"
        wide_table = "\n".join([header, delimiter, *(["| x |"] * 50)])
        limits = DOC_GEN_LIMITS_FALLBACK.model_copy(update={"max_layout_cells": 1000})
        with pytest.raises(DocGenLayoutTooLargeError, match="1,000 cells"):
            build_layout_document(title="Notes", named_contents=[("notes", MarkdownContent(text=wide_table))], limits=limits)

    @pytest.mark.parametrize(
        ("manifest_count", "is_accepted"), [pytest.param(500, True, id="counted"), pytest.param(700, False, id="too_long_to_count")]
    )
    def test_a_code_block_counts_no_cells_in_a_text_short_enough_to_be_counted(self, manifest_count: int, is_accepted: bool) -> None:
        """Past the length whose cells are counted, the layout is bounded from the lines, in no more time than reading them."""
        named_contents: list[tuple[str, StuffContent]] = [("report", MarkdownContent(text=fenced_manifests(count=manifest_count)))]
        with nullcontext() if is_accepted else pytest.raises(DocGenLayoutTooLargeError):
            build_layout_document(title="Report", named_contents=named_contents, limits=DOC_GEN_LIMITS_FALLBACK)

    def test_a_text_whose_lines_fit_the_limit_is_not_parsed(self, mocker: MockerFixture) -> None:
        """A layout is built in workflow code on a hosted plane, which a long parse would hold."""
        count_spy = mocker.spy(layout_builder, "table_cells_bound")
        notes = "| a | b |\n|---|---|\n| 1 | 2 |\n\n" + "- A point.\n" * 5_000
        build_layout_document(title="Notes", named_contents=[("notes", MarkdownContent(text=notes))], limits=DOC_GEN_LIMITS_FALLBACK)
        assert count_spy.call_count == 0

    def test_without_given_limits_the_process_limits_apply(self, mocker: MockerFixture) -> None:
        mocker.patch.object(layout_builder, "doc_gen_limits", return_value=DOC_GEN_LIMITS_FALLBACK.model_copy(update={"max_layout_cells": 3}))
        with pytest.raises(DocGenLayoutTooLargeError, match="3 cells"):
            build_layout_document(title="Report", named_contents=[("report", _value_shared_by_both_fields(depth=2))])

    def test_a_long_list_of_words_is_refused_before_it_is_joined_into_one_field(self) -> None:
        """Each item is counted as it is joined, so the refusal comes at the limit, not after the whole list is joined."""
        limits = DOC_GEN_LIMITS_FALLBACK.model_copy(update={"max_layout_text_bytes": 1000})
        tagged = _Tagged(tags=["x" * 100] * 1000)
        with pytest.raises(DocGenLayoutTooLargeError, match="1,000 bytes") as exc_info:
            build_layout_document(title="Tags", named_contents=[("tagged", tagged)], limits=limits)
        assert exc_info.value.size <= 1000 + 100
