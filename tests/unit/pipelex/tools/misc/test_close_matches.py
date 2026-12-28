import difflib
import random
import string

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

    @pytest.mark.parametrize("name_length", [60, 199, 200, 260])
    @pytest.mark.parametrize("alphabet", ["ab", "aAbB_1", string.ascii_letters + string.digits])
    def test_long_names_are_offered_as_difflib_offers_them(self, name_length: int, alphabet: str) -> None:
        """Names a few edits apart, names with nothing in common, and names long enough for difflib to set frequent letters aside."""
        draw = random.Random(f"{name_length}{alphabet}")
        name = "".join(draw.choices(alphabet, k=name_length))
        candidates = ["".join(draw.choices(alphabet, k=draw.randint(1, 140))) for _ in range(10)]
        for nb_edits in range(15):
            candidate = name
            for _ in range(nb_edits):
                position = draw.randrange(len(candidate))
                candidate = candidate[:position] + "".join(draw.choices(alphabet, k=3)) + candidate[position + draw.randint(1, 12) :]
            candidates.append(candidate[: 400 - name_length])

        for cutoff in (0.0, 0.6, 0.9):
            offered = close_matches(name=name, candidates=candidates, cutoff=cutoff, max_matches=len(candidates))
            assert offered == difflib.get_close_matches(name, candidates, n=len(candidates), cutoff=cutoff)

    def test_an_iterable_read_once_is_enough(self) -> None:
        assert close_matches(name="invoice", candidates=iter(["invoices", "note"]), cutoff=0.6, max_matches=5) == ["invoices"]

    @pytest.mark.timeout(30)
    @pytest.mark.parametrize(
        "name",
        [
            # Difflib takes minutes to compare two such names, whose letters all recur at a distance.
            pytest.param("".join(chr(0x4E00 + letter_index) for letter_index in range(300)) * 40, id="many-letters"),
            pytest.param("a" * 1_000_000, id="one-letter-repeated"),
        ],
    )
    def test_a_name_of_thousands_of_characters_is_offered_the_one_it_misspells(self, name: str) -> None:
        middle = len(name) // 2
        misspelt_name = f"{name[:middle]}_{name[middle:]}"

        offered = close_matches(name=misspelt_name, candidates=["note", name, f"_{name[: middle // 2]}_"], cutoff=0.6, max_matches=5)

        assert offered == [name]

    def test_a_long_name_is_not_offered_another_made_of_the_same_words(self) -> None:
        draw = random.Random(7)
        words = ["Customer", "Invoice", "Line", "Item", "Total"]
        name, other_name = ("".join(draw.choices(words, k=100)) for _ in range(2))

        assert close_matches(name=name, candidates=[other_name], cutoff=0.6, max_matches=5) == []
