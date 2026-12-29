"""What compiling a `pattern` states to the work policy, and when."""

import pytest
from pytest_mock import MockerFixture

from pipelex.language import contract_facts
from pipelex.language.contract_facts import (
    _CACHE_MISS,  # pyright: ignore[reportPrivateUsage]
    _COMPILE_VERDICTS,  # pyright: ignore[reportPrivateUsage]
    _COMPILED_PATTERNS,  # pyright: ignore[reportPrivateUsage]
    ContractFactKey,
    adding_up_pattern_compiles,
    constraint_break_message,
    malformed_fact_message,
    pattern_compile_characters,
    pattern_compile_error,
    search_pattern,
)
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.work_policy import WorkMeasure, WorkPlace, scoped_run_work_policy
from tests.helpers.recording_work_policy import REFUSAL, RecordingWorkPolicy, recording_work_policy

_PATTERN = "^(?:ab)+$"
_CHARACTERS = 9


def _asked(*, policy: RecordingWorkPolicy) -> list[tuple[int, int]]:
    """The patterns and the characters each question stated, in order."""
    return [
        (request.amounts[WorkMeasure.ITEMS], request.amounts[WorkMeasure.CHARACTERS])
        for request in policy.requests
        if request.place == WorkPlace.PATTERN_COMPILE
    ]


@pytest.fixture(autouse=True)
def _nothing_compiled_before() -> None:  # pyright: ignore[reportUnusedFunction]
    _COMPILE_VERDICTS.clear()  # pyright: ignore[reportPrivateUsage]
    _COMPILED_PATTERNS.clear()  # pyright: ignore[reportPrivateUsage]


class TestPatternCompileWork:
    @pytest.mark.parametrize(
        ("pattern", "characters"),
        [
            pytest.param("abcdef", 6, id="its_length"),
            pytest.param("[a-z]", 5, id="a_class_as_written"),
            pytest.param("a{3}", 5, id="a_copy_for_each_repeat_and_one_for_the_further_ones"),
            pytest.param("a{3,9}", 6, id="its_length_when_it_holds_less"),
            pytest.param("abcd{1}", 7, id="a_count_of_one_repeats_nothing"),
            pytest.param("(?:abcdefghijklmnop){01}", 24, id="a_count_of_one_written_with_a_zero"),
            pytest.param("(?:abcdefghijklmnop){1,01}", 26, id="a_range_of_one"),
            pytest.param("(?x)(?:abcdefghijklmnop){ 1 }", 29, id="a_verbose_count_of_one"),
            pytest.param("(?:abcdefghijklmnop){1,}", 35, id="an_open_count_of_one"),
            pytest.param("(?:abcdefgh)+", 19, id="two_copies_of_an_open_repeat"),
            pytest.param("(?:abcdefgh)++", 20, id="a_possessive_repeat"),
            pytest.param("(?:abcdefgh)*", 13, id="one_copy_when_none_is_asked_for"),
            pytest.param("(?:(?:abcdefgh)+)+", 41, id="copies_of_copies"),
            pytest.param("(?:(?:abcdefgh){2}){2}", 88, id="counts_multiplied"),
            pytest.param("(?:abcdefgh){e<=0}+", 19, id="a_constraint_the_engine_drops"),
            pytest.param("(?x)(?:abcdefgh) + # letters", 28, id="a_verbose_pattern"),
        ],
    )
    def test_the_characters_of_a_pattern_are_those_the_engine_writes_out(self, pattern: str, characters: int) -> None:
        assert pattern_compile_characters(pattern=pattern) == characters

    def test_groups_written_out_by_the_thousand_count_for_more_than_themselves(self) -> None:
        """A pattern with a few groups counts next to nothing more, and one writing out thousands counts their square."""
        assert pattern_compile_characters(pattern="(ab){10}") == 34
        assert pattern_compile_characters(pattern="(ab){1000}") > 5 * 1000

    @pytest.mark.parametrize(
        "pattern",
        [
            "^[A-Z]{2}[0-9]{2}(?: ?[A-Z0-9]{4}){2,7}$",
            "^(?:(?:25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])[.]){3}[0-9]{1,3}$",
            r"^[A-Za-z0-9._%+-]+@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}$",
            "^(?:[a-z]+(?:-[a-z]+)*)(?:,(?:[a-z]+(?:-[a-z]+)*)){0,20}$",
        ],
    )
    def test_an_ordinary_pattern_counts_a_few_hundred_characters(self, pattern: str) -> None:
        assert len(pattern) <= pattern_compile_characters(pattern=pattern) < 400

    def test_the_policy_is_asked_before_the_engine_compiles_the_pattern(self, mocker: MockerFixture) -> None:
        engine_compile = mocker.spy(contract_facts.regex, "compile")
        with recording_work_policy(limits={WorkPlace.PATTERN_COMPILE: _CHARACTERS - 1}), pytest.raises(WorkRefusedError) as exc_info:
            pattern_compile_error(pattern=_PATTERN)
        assert (exc_info.value.place, exc_info.value.reason) == (WorkPlace.PATTERN_COMPILE, REFUSAL.reason)
        engine_compile.assert_not_called()
        with recording_work_policy(limits={WorkPlace.PATTERN_COMPILE: _CHARACTERS}) as policy:
            assert pattern_compile_error(pattern=_PATTERN) is None
        engine_compile.assert_called_once()
        assert _asked(policy=policy) == [(1, _CHARACTERS)]

    def test_a_pattern_compiled_before_is_asked_about_all_the_same(self) -> None:
        """The answer never depends on what the process compiled before, to judge a pattern or to search with it."""
        assert pattern_compile_error(pattern=_PATTERN) is None
        assert search_pattern(text="abab", pattern=_PATTERN) is True
        with recording_work_policy(limits={WorkPlace.PATTERN_COMPILE: _CHARACTERS - 1}) as policy:
            with pytest.raises(WorkRefusedError):
                malformed_fact_message(key=ContractFactKey.PATTERN, value=_PATTERN)
            with pytest.raises(WorkRefusedError):
                constraint_break_message(value="abab", facts={ContractFactKey.PATTERN: _PATTERN})
        assert _asked(policy=policy) == [(1, _CHARACTERS)] * 2

    def test_a_refusal_is_not_kept(self) -> None:
        with recording_work_policy(limits={WorkPlace.PATTERN_COMPILE: 1}), pytest.raises(WorkRefusedError):
            pattern_compile_error(pattern=_PATTERN)
        assert pattern_compile_error(pattern=_PATTERN) is None

    @pytest.mark.parametrize("pattern", ["[a-z", "a{20000}", "a" * 5000])
    def test_a_pattern_the_language_refuses_asks_nothing(self, pattern: str) -> None:
        with recording_work_policy(limits={WorkPlace.PATTERN_COMPILE: 1}) as policy:
            assert pattern_compile_error(pattern=pattern) is not None
            assert pattern_compile_error(pattern=pattern) is not None
        assert _asked(policy=policy) == []

    def test_the_patterns_of_a_block_are_added_up_each_counted_once(self) -> None:
        with recording_work_policy(limits={WorkPlace.PATTERN_COMPILE: 20}) as policy, adding_up_pattern_compiles():
            for pattern in ("^[a-z]$", "^[0-9]$", "^[a-z]$"):
                assert pattern_compile_error(pattern=pattern) is None
            with adding_up_pattern_compiles(), pytest.raises(WorkRefusedError):
                pattern_compile_error(pattern="^[A-Z]$")
            # What was refused is not part of the total.
            assert pattern_compile_error(pattern="^abc$") is None
        assert _asked(policy=policy) == [(1, 7), (2, 14), (3, 21), (3, 19)]

    def test_workflow_code_asks_the_policy_of_its_run_alone(self, mocker: MockerFixture) -> None:
        mocker.patch("pipelex.system.work_policy.get_workflow_execution", return_value=mocker.MagicMock())
        run_policy = RecordingWorkPolicy(limits={})
        with recording_work_policy(limits={WorkPlace.PATTERN_COMPILE: 1}) as process_policy:
            assert pattern_compile_error(pattern=_PATTERN) is None
            with scoped_run_work_policy(policy=run_policy):
                assert pattern_compile_error(pattern=_PATTERN) is None
        assert _asked(policy=run_policy) == [(1, _CHARACTERS)]
        assert process_policy.requests == []

    def test_a_kept_pattern_counts_the_copies_its_repeats_make(self) -> None:
        """Two patterns of the same length: the copy an open repeat makes of its group counts against the bound of the cache."""
        assert search_pattern(text="ab", pattern="(?:abcdefgh)*") is True
        one_copy = _COMPILED_PATTERNS.size  # pyright: ignore[reportPrivateUsage]
        _COMPILED_PATTERNS.clear()  # pyright: ignore[reportPrivateUsage]
        assert search_pattern(text="abcdefgh", pattern="(?:abcdefgh)+") is True
        assert _COMPILED_PATTERNS.size > 1.2 * one_copy  # pyright: ignore[reportPrivateUsage]

    def test_a_long_pattern_is_kept_for_the_next_search(self) -> None:
        """A pattern is charged what it holds once compiled, so one whose written-out length is large and whose compiled form
        is small stays kept, and the next search does not compile it again.
        """
        pattern = "(?:" * 5 + "(?:abcdefghij){900}" + ")+" * 5
        assert search_pattern(text="abc", pattern=pattern) is False
        assert _COMPILED_PATTERNS.get(key=pattern) is not _CACHE_MISS  # pyright: ignore[reportPrivateUsage]
