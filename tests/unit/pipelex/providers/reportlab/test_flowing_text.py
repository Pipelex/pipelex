"""A long text prints as ReportLab prints it, its lines broken once instead of once for every page."""

import random
from typing import Any

import pytest
from pytest_mock import MockerFixture
from reportlab.lib.styles import ParagraphStyle  # type: ignore[import-untyped]
from reportlab.platypus import Paragraph, Preformatted  # type: ignore[import-untyped]

from pipelex.providers.reportlab import flowing_text
from pipelex.providers.reportlab.flowing_text import FlowingParagraph, FlowingPreformatted

STYLE = ParagraphStyle("test", fontName="Helvetica", fontSize=9, leading=12, splitLongWords=1, allowWidows=1, allowOrphans=0)
WIDTH = 200.0
# A table asks to split a cell at a width that counts the cell's padding.
SPLIT_WIDTH = WIDTH + 8
PLAIN_PIECES = ["the", "brown", "fox,", "x" * 90, "co\u00adoperation", "no\u00a0break"]
STYLED_PIECES = [*PLAIN_PIECES, "<br/>", "<br/><br/>", "<b>bold</b>", "<i>two words</i>", f"<b>{'y' * 70}</b>"]


def _lines(paragraph: Any) -> list[str]:
    broken = paragraph.blPara
    if broken.kind == 0:
        return ["".join(" ".join(words).split()) for _, words in broken.lines]
    return ["".join("".join(word.text for word in line.words).split()) for line in broken.lines]


def _pages(flowable: Any, *, heights: list[float]) -> list[Any]:
    """What prints on each page of these heights, the last one holding the rest: its height, and its lines."""
    pages: list[Any] = []
    for height in heights:
        flowable.wrap(WIDTH, height)
        parts = flowable.split(SPLIT_WIDTH, height)
        if len(parts) < 2:
            pages.append(len(parts))
            continue
        page, flowable = parts
        pages.append((page.wrap(WIDTH, height), _lines(page) if isinstance(page, Paragraph) else list(page.lines)))
    pages.append((flowable.wrap(WIDTH, 10_000), _lines(flowable) if isinstance(flowable, Paragraph) else list(flowable.lines)))
    return pages


class TestFlowingText:
    @pytest.mark.parametrize("pieces", [PLAIN_PIECES, STYLED_PIECES], ids=["plain", "styled"])
    @pytest.mark.parametrize("run_words", [1, 7, 2_000])
    def test_a_paragraph_prints_the_lines_reportlab_prints(self, mocker: MockerFixture, pieces: list[str], run_words: int) -> None:
        mocker.patch.object(flowing_text, "_ONE_GO_CHARACTERS", 0)
        mocker.patch.object(flowing_text, "_RUN_WORDS", run_words)
        generator = random.Random(20_261_228)
        for _ in range(150):
            text = " ".join(generator.choice(pieces) for _ in range(generator.randint(1, 80)))
            heights = [generator.choice([5.0, 12.0, 30.0, 60.0, 100.0]) for _ in range(6)]
            assert _pages(FlowingParagraph(text, STYLE), heights=heights) == _pages(Paragraph(text, STYLE), heights=heights), text

    def test_a_code_block_prints_the_lines_reportlab_prints(self) -> None:
        generator = random.Random(20_261_228)
        lines = ["code", "", "  ", "    indented", "z" * 50, "call(first, second.third) " * 4, "code" + " " * 90]
        for _ in range(300):
            code = "\n".join(generator.choice(lines) for _ in range(generator.randint(1, 40)))
            heights = [generator.choice([5.0, 12.0, 30.0, 60.0, 100.0]) for _ in range(6)]
            expected = Preformatted(code, STYLE, maxLineLength=20, newLineChars="")
            assert _pages(FlowingPreformatted(code, STYLE, max_line_length=20), heights=heights) == _pages(expected, heights=heights), code

    @pytest.mark.parametrize("text", ["word " * 20_000, "<b>bold</b> word<br/>" * 5_000], ids=["plain", "styled"])
    def test_a_long_paragraph_is_broken_into_lines_once(self, mocker: MockerFixture, text: str) -> None:
        flowable: Any = FlowingParagraph(text, STYLE)
        flowable.wrap(WIDTH, 120)
        break_lines = mocker.spy(FlowingParagraph, "breakLines")
        nb_pages = 0
        while len(parts := flowable.split(SPLIT_WIDTH, 120)) == 2:
            nb_pages += 1
            _, flowable = parts
            flowable.wrap(WIDTH, 120)
        assert nb_pages > 100
        # Only the last few lines, which ReportLab splits itself, may be broken again.
        assert break_lines.call_count <= 1

    def test_what_is_left_of_a_paragraph_is_broken_again_at_another_width(self) -> None:
        for text in ("word " * 300, "<b>bold</b> word<br/>" * 100):
            _, rest = FlowingParagraph(text, STYLE).split(WIDTH, 60)
            _, expected_rest = Paragraph(text, STYLE).split(WIDTH, 60)
            assert rest.wrap(WIDTH / 2, 10_000) == expected_rest.wrap(WIDTH / 2, 10_000)
            assert _lines(rest) == _lines(expected_rest)

    def test_a_paragraph_with_no_width_answers_as_reportlab_does(self) -> None:
        assert FlowingParagraph("word", STYLE).wrap(0, 100) == Paragraph("word", STYLE).wrap(0, 100)
        assert FlowingParagraph("word", STYLE).split(0, 100) == Paragraph("word", STYLE).split(0, 100) == []
