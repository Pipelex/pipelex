import random
import re
import time
from typing import Any

import pytest
from polyfactory.value_generators.regex import RegexFactory
from pydantic import create_model
from pytest_mock import MockerFixture

from pipelex.cogt.content_generation.contract_fact_mocks import (
    MAX_MOCK_TEXT_LENGTH,
    MAX_PATTERN_DRAW_LENGTH,
    _ClassDrawingRegexFactory,  # pyright: ignore[reportPrivateUsage]
    mock_text,
)
from pipelex.cogt.content_generation.dry_run_factory import DryRunFactory
from pipelex.cogt.content_generation.mock_draws import scoped_mock_draws
from pipelex.config import get_config
from pipelex.core.concepts.contract_fact_projection import constrained_annotation
from pipelex.core.pipes.declared_item_count_scope import scoped_dry_run_mock_budget
from pipelex.core.pipes.exceptions import DryRunMockTextBudgetError
from pipelex.core.stuffs.number_content import NumberContent
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.language.contract_facts import constraint_break_message, pattern_compile_error
from tests.helpers.mock_scopes import separate_mock_scopes
from tests.helpers.pattern_search_clock import SearchClock, codes_ending_in_x

_BUILDS = 40


class TestContractFactMocks:
    @pytest.mark.parametrize(
        ("annotation", "facts", "states_schema", "optional"),
        [
            pytest.param(NumberContent, {"minimum": 0, "maximum": 10}, False, False, id="concept-number-range"),
            pytest.param(NumberContent, {"exclusive_minimum": 0, "exclusive_maximum": 1}, False, False, id="concept-number-open-range"),
            pytest.param(NumberContent, {"minimum": 1000}, False, True, id="concept-number-lower-bound-optional"),
            pytest.param(TextContent, {"pattern": "^PO-[0-9]{3}$"}, False, False, id="concept-text-pattern"),
            pytest.param(TextContent, {"format": "email", "max_length": 12}, False, False, id="concept-text-email-short"),
            pytest.param(str, {"format": "email"}, True, False, id="text-email"),
            pytest.param(str, {"format": "email", "max_length": 10}, True, False, id="text-email-max-length"),
            pytest.param(str, {"format": "email", "pattern": "@corp\\.com$"}, True, True, id="text-email-pattern-optional"),
            pytest.param(str, {"format": "uri", "max_length": 14}, True, False, id="text-uri-max-length"),
            pytest.param(TextContent, {"max_length": 3}, False, False, id="concept-text-max-length-below-the-plain-mock"),
            pytest.param(TextContent, {"pattern": "^[A-Z]", "min_length": 10}, False, False, id="concept-text-pattern-min-length"),
            pytest.param(str, {"pattern": "[0-9]$", "min_length": 12, "max_length": 12}, True, False, id="text-pattern-exact-length"),
            pytest.param(str, {"min_length": 50_000}, True, False, id="text-long-min-length"),
            pytest.param(
                NumberContent,
                {"minimum": 9007199254740993, "examples": [9007199254740993]},
                False,
                False,
                id="concept-number-integer-example-past-float-precision",
            ),
            pytest.param(
                NumberContent,
                {"minimum": 9007199254740993, "maximum": 9007199254740993},
                False,
                False,
                id="concept-number-one-integer-past-float-precision",
            ),
            pytest.param(NumberContent, {"exclusive_minimum": 9007199254740993}, False, False, id="concept-number-exclusive-integer-bound"),
            pytest.param(TextContent, {"pattern": "^(?>a|ab)c$"}, False, False, id="concept-text-atomic-group"),
            pytest.param(str, {"pattern": "^a++b$"}, True, False, id="text-possessive-repeat"),
            pytest.param(str, {"pattern": "^x(?>[0-9]{2})*+y$"}, True, False, id="text-atomic-and-possessive"),
            pytest.param(str, {"pattern": "^(a)?(?(1)b|c)$", "examples": ["ab"]}, True, False, id="text-conditional-with-example"),
        ],
    )
    def test_every_mock_honours_the_facts(self, annotation: Any, facts: dict[str, Any], states_schema: bool, optional: bool) -> None:
        """A dry-run mock of a concept-typed or format-asserting field satisfies every fact, build after build."""
        constrained = constrained_annotation(annotation=annotation, facts=facts, states_schema=states_schema)
        field_type: Any = constrained | None if optional else constrained
        model = create_model("FactsMockModel", __base__=StructuredContent, value=(field_type, ...))
        factory = DryRunFactory.make_dry_run_factory(model)
        for _ in separate_mock_scopes(count=_BUILDS):
            built = factory.build().model_dump()["value"]
            plain = built["number"] if annotation is NumberContent else built["text"] if annotation is TextContent else built
            assert constraint_break_message(value=plain, facts=facts) is None, plain

    @pytest.mark.parametrize(
        ("annotation", "states_schema"),
        [pytest.param(str, True, id="text"), pytest.param(TextContent, False, id="concept-text")],
    )
    def test_a_mock_never_passes_the_size_bound(self, annotation: Any, states_schema: bool) -> None:
        """A `min_length` past the bound leaves the site without an honouring mock rather than allocating its size: the
        mock holds at most `MAX_MOCK_TEXT_LENGTH` characters, and validation refuses it as for any site no mock satisfies.
        """
        facts = {"min_length": 10**9}
        assert len(mock_text(facts=facts)) == MAX_MOCK_TEXT_LENGTH
        constrained = constrained_annotation(annotation=annotation, facts=facts, states_schema=states_schema)
        model = create_model("FactsMockModel", __base__=StructuredContent, value=(constrained, ...))
        with pytest.raises(ValueError, match=r"fewer than|at least"):
            DryRunFactory.make_dry_run_factory(model).build()

    @pytest.mark.parametrize(
        "pattern",
        [
            pytest.param("(a)?(?(1)b|c)", id="conditional"),
        ],
    )
    def test_a_pattern_the_generator_cannot_read_never_crashes_the_mock(self, pattern: str) -> None:
        """The runtime searches patterns the regex generator cannot draw from: the mock still comes back, as a text."""
        assert isinstance(mock_text(facts={"pattern": pattern}), str)

    @pytest.mark.parametrize(
        ("facts", "longest"),
        [
            pytest.param({"pattern": "^(((((((a+)+)+)+)+)+)+)$"}, MAX_PATTERN_DRAW_LENGTH, id="open-repeats-nested-seven-deep"),
            pytest.param({"pattern": "^(((((a+)+)+)+)+)$", "max_length": 5}, 5, id="open-repeats-nested-within-a-max-length"),
            pytest.param({"pattern": "^((([a-z]+ ?)+, )+)$"}, MAX_PATTERN_DRAW_LENGTH, id="nested-words-and-lists"),
            pytest.param({"pattern": "a" + "(?:" * 12 + "$" + ")+" * 12}, MAX_PATTERN_DRAW_LENGTH, id="open-repeats-of-an-anchor-nested"),
            pytest.param({"pattern": "^x" + "(?:" * 12 + ")*" * 12 + "$"}, MAX_PATTERN_DRAW_LENGTH, id="open-repeats-of-an-empty-group-nested"),
        ],
    )
    def test_open_repeats_nested_deep_draw_short_texts_quickly(self, facts: dict[str, Any], longest: int) -> None:
        """The generator's repeat limits multiply when open repeats nest, so the draws are planned to fit the site: the mock
        honours the pattern, stays within the site's length and the draw bound, and comes back at once.
        """
        started = time.perf_counter()
        text = mock_text(facts=facts)
        assert time.perf_counter() - started < 1.0
        assert constraint_break_message(value=text, facts=facts) is None, text
        assert len(text) <= longest

    @pytest.mark.parametrize(
        "facts",
        [
            pytest.param({"pattern": "^[A-Z]{3}-[0-9]{1900}(x+)$"}, id="long-counted-repetition"),
            pytest.param({"pattern": r"^(a{5000})\1\1$"}, id="group-read-back-twice"),
            pytest.param({"pattern": "^b{2,3}c{2,3}$", "min_length": 5, "max_length": 5}, id="exact-length-between-repeat-counts"),
        ],
    )
    def test_a_pattern_requiring_a_long_or_exact_text_is_still_drawn(self, facts: dict[str, Any]) -> None:
        """A pattern whose texts must be long, or of a length only some repeat counts reach, is still drawn from."""
        assert constraint_break_message(value=mock_text(facts=facts), facts=facts) is None

    @pytest.mark.parametrize(
        "pattern",
        [
            "^[a-z0-9_]{6}$",
            "^[A-Fa-f\\d.-]{4}[a-c]{3}$",
            "^[\\w\\s]{5}$",
            "^[\\u00e0-\\u00ff\\U0001f600-\\U0001f64f]{4}$",
            "^[qwerty\\d.-xyz_A-C]{6}$",
            "^(?:[a-f]{2}[g-z]){3}$",
        ],
    )
    def test_a_class_is_drawn_from_as_the_generator_draws_from_it(self, pattern: str) -> None:
        """A class's character is drawn by its place among the class's members, with the same random call over the same
        members as polyfactory's own generator, so the same seed draws the same texts. A negated class is left out: the
        generator reads its characters in a set's order, which changes with the process, and this one in a fixed order.
        """
        drawn = [_ClassDrawingRegexFactory(generator_random=random.Random(seed), limit=10)(pattern) for seed in range(20)]  # pyright: ignore[reportPrivateUsage]
        expected = [RegexFactory(random=random.Random(seed), limit=10)(pattern) for seed in range(20)]
        assert drawn == expected

    def test_a_wide_class_repeated_is_drawn_from_quickly(self) -> None:
        """A class spanning every code point, repeated as often as the expansion bound allows, is drawn from without
        listing its members on each visit: its mock honours the pattern and comes back at once.
        """
        facts = {"pattern": "^[\\x00-\\U0010ffff]{500}$"}
        assert pattern_compile_error(pattern=facts["pattern"]) is None
        started = time.perf_counter()
        text = mock_text(facts=facts)
        assert time.perf_counter() - started < 1.0
        assert constraint_break_message(value=text, facts=facts) is None

    @pytest.mark.parametrize("negation", ["", "^"])
    def test_a_class_written_with_many_characters_is_read_once_per_draw(self, negation: str, mocker: MockerFixture) -> None:
        """A class written with thousands of characters, plain or negated, open-repeated, is read once per draw for all
        its visits, and nothing is kept once the draw ends.

        Reading such a class costs as much as one of the generator's own visits to it, so a class read on every visit
        would draw at a fraction of the generator's pace. The reads are counted rather than timed: the regression costs
        only a few times the draw's time, less than a loaded shared runner's own slowdown, so no wall-clock bound tells
        the two apart.
        """
        written = "".join(chr(0x4E00 + index_character) for index_character in range(4000))
        pattern = f"^[{negation}{written}]+$"
        assert pattern_compile_error(pattern=pattern) is None
        # The generator binds its handlers when it is built, so the visits are counted on the class before that.
        visits = mocker.spy(_ClassDrawingRegexFactory, "_handle_in")  # pyright: ignore[reportPrivateUsage]
        reads = mocker.spy(_ClassDrawingRegexFactory, "_read_class")  # pyright: ignore[reportPrivateUsage]
        generator = _ClassDrawingRegexFactory(generator_random=random.Random(0), limit=10)  # pyright: ignore[reportPrivateUsage]
        nb_draws = 20
        texts = [generator(pattern) for _ in range(nb_draws)]
        assert all(re.fullmatch(pattern, text) for text in texts)
        assert visits.call_count > nb_draws, "the draws must visit the class more often than once each for the count to mean anything"
        assert reads.call_count == nb_draws
        assert not generator._read_classes  # ruff: ignore[private-member-access] # pyright: ignore[reportPrivateUsage]

    def test_an_empty_group_repeated_is_drawn_without_taking_its_turns(self, mocker: MockerFixture) -> None:
        pattern = r"^(?:){900}[A-Z]{3}(?:(?:)){900}-\d{2}$"
        repeats = mocker.spy(RegexFactory, "_handle_repeat")

        text = mock_text(facts={"pattern": pattern, "examples": []})

        assert re.fullmatch(r"[A-Z]{3}-\d{2}", text)
        counts = [call.args[1] for call in repeats.call_args_list]
        assert counts == [3, 2] * (len(counts) // 2)

    def test_every_mock_text_adds_its_length_to_the_dry_runs_text_budget(self) -> None:
        """Mock texts add their lengths to the tally of the budget scope they are built in."""
        with scoped_dry_run_mock_budget() as tally:
            first = mock_text(facts={"min_length": 300})
            second = mock_text(facts={"pattern": "^PO-[0-9]{6}$"})
        assert tally.text_characters == len(first) + len(second)

    def test_mock_texts_past_the_text_budget_are_refused(self, mocker: MockerFixture) -> None:
        """Once the texts a dry run built would pass `max_dry_run_mock_text_characters`, the next one is refused."""
        mocker.patch.object(get_config().interpreter.method_limits, "max_dry_run_mock_text_characters", 1000)
        with scoped_dry_run_mock_budget() as tally:
            mock_text(facts={"min_length": 600})
            with pytest.raises(DryRunMockTextBudgetError) as exc_info:
                mock_text(facts={"min_length": 600})
        assert tally.text_characters == 600
        assert exc_info.value.budget == 1000

    def test_a_long_list_draws_no_more_than_a_short_one_from_a_pattern_taking_many_steps(self) -> None:
        """Once a site's draws took many steps, its mocks share the texts it has."""
        facts = {"pattern": "^(?:(?:(){50}){20}){20}[a-z]{4}$"}
        with scoped_dry_run_mock_budget() as tally:
            for _ in range(5):
                mock_text(facts=facts)
            steps_of_a_short_list = tally.draw_steps
            texts = [mock_text(facts=facts) for _ in range(1000)]
        assert steps_of_a_short_list > 0
        assert tally.draw_steps == steps_of_a_short_list
        assert all(re.fullmatch(r"[a-z]{4}", text) for text in texts)

    def test_an_ordinary_pattern_keeps_giving_different_texts(self) -> None:
        """A few hundred mocks of an ordinary pattern, such as the references of a list, all differ."""
        with scoped_dry_run_mock_budget(), scoped_mock_draws(slot="references", type_name="Test"):
            texts = [mock_text(facts={"pattern": "^[A-Z]{6}-[0-9]{6}$"}) for _ in range(300)]
        assert len(set(texts)) == 300

    def test_a_pattern_with_few_texts_gives_them_all_before_one_twice(self) -> None:
        with scoped_dry_run_mock_budget(), scoped_mock_draws(slot="references", type_name="Test"):
            texts = [mock_text(facts={"pattern": "^S[0-9]$"}) for _ in range(20)]
        assert len(set(texts[:10])) == 10
        assert texts[10:] == texts[:10]

    @pytest.mark.parametrize("pattern", ["^[A-Z]{6}-[0-9]{6}$", "^S[0-9]$", "^(?:(?:(){50}){20}){20}[a-z]{4}$", "^[a-z]{4}(?<!.)$"])
    def test_a_mock_takes_the_same_text_whichever_mock_asked_first(self, pattern: str) -> None:
        """Mocks built in another order, with other mocks of the site before them, or alone, hold the texts they held."""

        def texts_of(*, places: list[int]) -> dict[int, list[str]]:
            with scoped_dry_run_mock_budget():
                texts: dict[int, list[str]] = {}
                for place in places:
                    with scoped_mock_draws(slot=f"list {place}", type_name="Test"):
                        texts[place] = [mock_text(facts={"pattern": pattern}) for _ in range(3)]
                return texts

        in_order = texts_of(places=list(range(12)))
        assert texts_of(places=list(reversed(range(12)))) == in_order
        assert texts_of(places=[7]) == {7: in_order[7]}

    @pytest.mark.parametrize("length", range(4, 24))
    def test_a_pattern_that_few_draws_honour_is_not_given_up_on(self, length: int) -> None:
        """A site whose draws are given up on is refused on every dry run, so one draw in thirteen honouring it is enough."""
        facts = {"pattern": f"^(?![c-z])[a-z]{{{length}}}$"}
        assert constraint_break_message(value=mock_text(facts=facts), facts=facts) is None

    def test_a_site_with_examples_keeps_its_examples(self) -> None:
        """A field with an example that satisfies it is mocked with it, whatever another field with the same pattern drew."""
        pattern = "^(?:(?:(){50}){20}){20}[a-z]{4}$"
        with scoped_dry_run_mock_budget():
            for _ in range(5):
                mock_text(facts={"pattern": pattern})
            assert mock_text(facts={"pattern": pattern, "examples": ["word"]}) == "word"
            assert mock_text(facts={"pattern": pattern}) != "word", "a field without an example never takes another field's"

    def test_each_example_is_searched_once_per_mock(self, mocker: MockerFixture) -> None:
        clock = SearchClock.install(mocker=mocker)
        facts = {"pattern": "^.*x$", "examples": codes_ending_in_x(count=3)}
        with scoped_dry_run_mock_budget():
            assert mock_text(facts=facts) == facts["examples"][0]
        assert clock.searched_texts == facts["examples"]

    @pytest.mark.parametrize(
        ("pattern", "min_length", "max_length"),
        [
            pytest.param("^[0-9]+$", 12, None, id="digits"),
            pytest.param("^[A-Z0-9]+$", 12, 20, id="capitals-and-digits"),
            pytest.param("^[A-Z]{2}[0-9]{2}[A-Z0-9]+$", 15, 34, id="account-number"),
            pytest.param("^(?:AB)+$", 30, None, id="repeated-group"),
            pytest.param("^[A-Z]+-[0-9]+$", 40, 40, id="one-length-over-two-repeats"),
            pytest.param("^[0-9]+$", 500, 500, id="one-length"),
            pytest.param("^[a-z]+(-[a-z]+)*$", 50, 60, id="nested-repeats"),
        ],
    )
    def test_an_open_repeat_reaches_the_shortest_length(self, pattern: str, min_length: int, max_length: int | None) -> None:
        facts: dict[str, Any] = {"pattern": pattern, "min_length": min_length}
        if max_length is not None:
            facts["max_length"] = max_length
        for _ in separate_mock_scopes(count=10):
            assert constraint_break_message(value=mock_text(facts=facts), facts=facts) is None

    def test_a_shortest_length_costing_too_many_steps_is_not_drawn(self) -> None:
        """The steps of a draw are bounded whatever the length asked for: a text that repeats nothing thousands of times is not drawn."""
        with scoped_dry_run_mock_budget() as tally:
            mock_text(facts={"pattern": "^(?:(?:(){50}){50}[0-9])+$", "min_length": 5000})
        assert tally.draw_steps < 2_000_000

    def test_a_lone_text_draws_few_texts_it_does_not_use(self, mocker: MockerFixture) -> None:
        draws = mocker.spy(RegexFactory, "__call__")
        for index_place, _ in enumerate(separate_mock_scopes(count=50), start=1):
            with scoped_dry_run_mock_budget():
                mock_text(facts={"pattern": "^[A-Z]{6}-[0-9]{6}$"})
            assert draws.call_count <= 4 * index_place

    def test_a_site_no_draw_honours_is_drawn_for_once(self) -> None:
        """Its draws are the same for every mock, so the first text it gives is the text of all of them."""
        facts = {"pattern": "^(?:(?:(){50}){20}){3}[a-z]{4}(?<!.)$"}
        steps: list[int] = []
        with scoped_dry_run_mock_budget() as tally:
            for _ in range(20):
                assert constraint_break_message(value=mock_text(facts=facts), facts=facts) is not None
                steps.append(tally.draw_steps)
        assert steps[0] > 0
        assert set(steps) == {steps[0]}

    def test_draws_past_the_budget_are_refused(self, mocker: MockerFixture) -> None:
        """The steps of a dry run's draws, over all its patterns, are held to `max_dry_run_mock_text_characters`."""
        mocker.patch.object(get_config().interpreter.method_limits, "max_dry_run_mock_text_characters", 100_000)
        # One draw from each pattern takes over ten thousand steps, so a single one fits and all of them together do not.
        patterns = [f"^(?:(?:(){{50}}){{20}}){{{count}}}[a-z]{{4}}$" for count in range(14, 25)]
        with scoped_dry_run_mock_budget() as tally:
            for _ in range(2):
                with pytest.raises(DryRunMockTextBudgetError, match="simpler patterns"):
                    _ = [mock_text(facts={"pattern": pattern}) for pattern in patterns]
        assert 0 < tally.draw_steps <= 100_000
