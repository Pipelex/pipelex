"""How many comparisons one character of a text takes in the search for a pattern, stated to the work policy with the text's length."""

import sys
from typing import Any

import pytest
import regex
from pytest_mock import MockerFixture

from pipelex.language import contract_facts
from pipelex.language.contract_facts import (
    _COMPILE_VERDICTS,  # pyright: ignore[reportPrivateUsage]
    _MEMBER_COMPARISONS_IGNORING_CASE,  # pyright: ignore[reportPrivateUsage]
    ContractFactKey,
    constraint_break_message,
    pattern_compile_error,
    pattern_test_comparisons,
)
from pipelex.system.work_policy import WorkMeasure, WorkPlace
from tests.helpers.recording_work_policy import REFUSAL, recording_work_policy

_LETTERS = "bcdfghjklm"
_PATTERN = f"a[{_LETTERS}]*"
_FACTS: dict[str, Any] = {ContractFactKey.PATTERN: _PATTERN}


def _matched_characters(*, pattern: str, text: str) -> list[str]:
    engine: Any = regex
    matched: list[str] = engine.findall(pattern, text)
    return matched


class TestPatternTestComparisons:
    @pytest.mark.parametrize(
        ("pattern", "comparisons"),
        [
            pytest.param("", 1, id="nothing"),
            pytest.param("a", 1, id="one_place"),
            pytest.param("abc", 2, id="two_widest_places"),
            pytest.param("[xyz]", 3, id="listed_characters"),
            pytest.param("[^xyz]", 4, id="a_negated_class"),
            pytest.param("[^-xyz]", 5, id="a_negated_class_listing_a_hyphen_first"),
            pytest.param("[xxx]", 3, id="a_character_listed_again"),
            pytest.param("[]x]", 2, id="a_bracket_listed_first"),
            pytest.param("[a-z]", 6, id="a_range"),
            pytest.param("[a-z-]", 7, id="a_hyphen_listed_last"),
            pytest.param(r"[\]\-x]", 3, id="escaped_characters"),
            pytest.param(r"[\u4e00-\u9fff\x41]", 7, id="characters_written_by_their_code"),
            pytest.param(r"\d", 14, id="a_class_escape"),
            pytest.param(r"[\w-]", 15, id="a_class_escape_in_a_class"),
            pytest.param("[[:digit:]x]", 15, id="a_posix_class"),
            pytest.param("[xyz]*[uvw]", 6, id="a_repeat_and_what_follows_it"),
            pytest.param("[xyz]*[uvw]a[rs]", 6, id="the_widest_places_of_a_sequence"),
            pytest.param("(?:[xyz])*", 3, id="a_group"),
            pytest.param("x|y|z", 3, id="branches_of_one_character"),
            pytest.param("(?:x|(?:y|z))", 3, id="branches_in_branches"),
            pytest.param("(?:[xyz]|[uv])", 5, id="branches_of_one_class"),
            pytest.param("(?:x{0}y|x{0}z)", 4, id="branches_that_may_come_down_to_one_character"),
            pytest.param("yes|no", 2, id="branches_of_several_characters"),
            pytest.param("yes|no|maybe|yet", 3, id="the_characters_a_match_may_start_with"),
            pytest.param(r"\b[xyz]a|\b[uvw]a|\b[rst]a", 9, id="the_classes_a_match_may_start_with"),
            pytest.param("x?[uvw]a|(?:y*|[rs]{0,2})z", 8, id="what_an_optional_start_is_followed_by"),
            pytest.param("(?=[xyz])[uvw]{,3}a|b{0}c", 9, id="what_a_look_around_or_a_count_of_none_is_followed_by"),
            pytest.param("(?:[xyz]{e<=0}|[uvw]{e<=0})", 6, id="a_constraint_the_engine_drops"),
            pytest.param("(?x)(?:[xyz]{ e <= 0 }|[uvw])", 6, id="a_verbose_constraint_the_engine_drops"),
            pytest.param("a[xyz]b|a[uvw]b", 4, id="classes_past_the_start"),
            pytest.param("(?i)[xyz]", 12, id="case_ignored"),
            pytest.param("(?i:x)[a-z]", 12, id="case_ignored_in_a_group"),
            pytest.param(r"(?i)\d", 30, id="case_ignored_by_a_class_escape"),
            pytest.param("(?s)[xyz]", 3, id="another_flag"),
            pytest.param("(?x)[xyz] # not (?i)\n", 3, id="a_flag_in_a_comment"),
            pytest.param(r"[(?i)]\(?i", 5, id="a_flag_spelled_in_characters"),
            pytest.param("x(?#[uvw]|[xyz])", 1, id="a_comment"),
            pytest.param("(?x)[xyz] # or [uvw]|[rst]\n", 3, id="a_verbose_comment"),
            pytest.param("x*baaaa", 5, id="a_repeated_character"),
            pytest.param("x*cababab", 4, id="a_repeated_part"),
            pytest.param("aaaa[xyz]", 7, id="a_repeated_character_and_a_class"),
            pytest.param("(?:ba(?:a)){1}(?#z)(a)|b", 6, id="a_repeated_character_across_groups"),
            pytest.param("a(?:){2}aa", 4, id="a_repeated_character_around_a_repeat_of_nothing"),
            pytest.param(r"a\x61\u0061\141[a][a-a]", 12, id="a_repeated_character_written_in_different_ways"),
            pytest.param("(?i)aAaA", 20, id="a_repeated_character_in_either_case"),
            pytest.param("(?i)" + r"i\u0130" * 2, 20, id="a_repeated_character_with_a_dot_above"),
            pytest.param("(?i)" + r"I\u0130" * 2, 20, id="characters_related_through_another"),
            pytest.param(r"i\u0130" * 2, 3, id="a_character_with_a_dot_above_where_case_counts"),
            pytest.param("aa[xy]aa", 4, id="repeated_characters_on_either_side_of_a_class"),
            pytest.param("aa|aa", 3, id="repeated_characters_in_two_branches"),
            pytest.param("a.a.a", 2, id="characters_between_any_characters"),
        ],
    )
    def test_a_pattern_counts_its_widest_places(self, pattern: str, comparisons: int) -> None:
        assert pattern_compile_error(pattern=pattern) is None
        assert pattern_test_comparisons(pattern=pattern).per_character == comparisons

    def test_characters_the_engine_takes_for_one_another_count_as_one_repeated(self) -> None:
        """The engine itself says which characters it relates while ignoring case, so another version of its tables is read too."""
        weight = _MEMBER_COMPARISONS_IGNORING_CASE.character
        every_character = "".join(chr(code_point) for code_point in range(sys.maxunicode + 1) if not 0xD800 <= code_point <= 0xDFFF)
        cased = "".join(_matched_characters(pattern=r"[\p{Cased}\p{Changes_When_Casemapped}\p{Changes_When_Casefolded}]", text=every_character))
        related = {character: _matched_characters(pattern=f"(?i){character}", text=cased) for character in cased}
        assert "\u0130" in related["i"]
        assert max(len(others) for others in related.values()) <= weight
        counted_apart = [
            (character, other)
            for character, others in related.items()
            for other in others
            if other != character and pattern_test_comparisons(pattern=f"(?i){character}{other}").per_character != 3 * weight
        ]
        assert counted_apart == []

    @pytest.mark.parametrize("prefix", ["", "(?i)"])
    @pytest.mark.parametrize(
        "pattern",
        [
            "^[a-z0-9]+(?:-[a-z0-9]+)*$",
            r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$",
            "^[A-Za-zÀ-ÖØ-öø-ÿ' .-]+$",
            r"^[\w\s.,;:!?'()/-]+$",
            "^(?:draft|final|archived)$",
            "^-----BEGIN [A-Z ]+-----$",
            r"^https?://www\.",
        ],
    )
    def test_an_ordinary_pattern_counts_few_comparisons(self, prefix: str, pattern: str) -> None:
        comparisons = pattern_test_comparisons(pattern=prefix + pattern)
        assert comparisons.per_character < 150
        assert comparisons.preparation < 150

    def test_only_a_long_run_that_repeats_itself_counts_a_long_preparation(self) -> None:
        sentence = "The supplier delivers the goods within thirty days of the order and invoices them at the agreed price. " * 2
        assert pattern_test_comparisons(pattern=sentence).preparation < 10_000
        assert pattern_test_comparisons(pattern="b" + "a" * 1_000).preparation > 15_000_000
        assert pattern_test_comparisons(pattern="[ab]" * 1_000).preparation == 0

    def test_the_policy_is_told_the_preparation_whatever_the_text(self) -> None:
        pattern = "b" + "a" * 100
        comparisons = pattern_test_comparisons(pattern=pattern)
        with recording_work_policy() as policy:
            assert constraint_break_message(value="abc", facts={ContractFactKey.PATTERN: pattern}) is not None
        stated = policy.amounts_at(place=WorkPlace.PATTERN_SEARCH, measure=WorkMeasure.COMPARISONS)
        assert stated == [3 * comparisons.per_character + comparisons.preparation]
        assert comparisons.preparation > 0

    def test_the_policy_is_asked_about_the_text_and_the_pattern_together(self) -> None:
        with recording_work_policy() as policy:
            assert constraint_break_message(value="abcd", facts=_FACTS) is None
        assert policy.amounts_at(place=WorkPlace.PATTERN_SEARCH, measure=WorkMeasure.CHARACTERS) == [4]
        assert policy.amounts_at(place=WorkPlace.PATTERN_SEARCH, measure=WorkMeasure.COMPARISONS) == [4 * (len(_LETTERS) + 1)]

    def test_a_search_the_policy_refuses_is_not_made(self, mocker: MockerFixture) -> None:
        search_spy = mocker.spy(contract_facts, "search_pattern")
        limits = {WorkPlace.PATTERN_SEARCH: 4 * (len(_LETTERS) + 1)}
        with recording_work_policy(limits=limits, limited_measure=WorkMeasure.COMPARISONS):
            assert constraint_break_message(value="abcd", facts=_FACTS) is None
            message = constraint_break_message(value="abcdf", facts=_FACTS)
        assert message is not None
        assert message.endswith(f"{REFUSAL.reason} {REFUSAL.advice}")
        assert search_spy.call_count == 1

    def test_a_pattern_is_read_once_for_all_the_texts_searched(self, mocker: MockerFixture) -> None:
        _COMPILE_VERDICTS.clear()
        read_spy = mocker.spy(contract_facts, "pattern_test_comparisons")
        for text in ("ab", "abc", "abcd"):
            assert constraint_break_message(value=text, facts=_FACTS) is None
        assert read_spy.call_count == 1
