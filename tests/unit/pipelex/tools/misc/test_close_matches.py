import difflib
import random

import pytest

from pipelex.tools.misc.string_utils import close_matches


class TestCloseMatches:
    @pytest.mark.parametrize(
        ("cutoff", "max_matches", "expected"),
        [
            pytest.param(0.6, 5, ["summarize_text", "summarize_texts"], id="a_lenient_cutoff_offers_both_near_names"),
            pytest.param(0.99, 5, [], id="a_strict_cutoff_offers_none"),
            pytest.param(0.6, 1, ["summarize_text"], id="the_count_keeps_the_nearest"),
        ],
    )
    def test_the_cutoff_and_the_count_decide_what_is_offered(self, cutoff: float, max_matches: int, expected: list[str]) -> None:
        offered = close_matches(
            name="sumarize_text", candidates=("summarize_text", "summarize_texts", "translate"), cutoff=cutoff, max_matches=max_matches
        )

        assert offered == expected

    @pytest.mark.parametrize("seed", range(20))
    def test_the_names_offered_are_the_ones_difflib_offers(self, seed: int) -> None:
        """Whatever the names, their order and their repetitions, the answer is `difflib.get_close_matches`'s."""
        draw = random.Random(seed)
        alphabet = draw.choice(["ab", "abcdefg", "aAbB_1"])

        def make_name(max_length: int) -> str:
            return "".join(draw.choices(alphabet, k=draw.randint(0, max_length)))

        for max_length in (4, 12, 30):
            name = make_name(max_length)
            candidates = [make_name(max_length) for _ in range(20)]
            candidates += candidates[:2]
            for cutoff in (0.0, 0.3, 0.6, 1.0):
                for max_matches in (1, 5):
                    offered = close_matches(name=name, candidates=candidates, cutoff=cutoff, max_matches=max_matches)
                    assert offered == difflib.get_close_matches(name, candidates, n=max_matches, cutoff=cutoff)

    def test_an_iterable_read_once_is_enough(self) -> None:
        assert close_matches(name="invoice", candidates=iter(["invoices", "note"]), cutoff=0.6, max_matches=5) == ["invoices"]

    @pytest.mark.timeout(30)
    def test_names_of_thousands_of_characters_are_offered_too(self) -> None:
        """Difflib takes minutes to compare two such names, whose letters all recur at a distance."""
        letters = [chr(0x4E00 + letter_index) for letter_index in range(300)]
        name = "".join(letters * 40)

        near_name = "".join(letter for letter_index, letter in enumerate(name) if letter_index % 5)
        far_name = "".join(letter for letter_index, letter in enumerate(name) if letter_index % 4 == 0)
        assert close_matches(name=name, candidates=[far_name, near_name], cutoff=0.6, max_matches=5) == [near_name]
