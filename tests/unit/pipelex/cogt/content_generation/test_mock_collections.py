"""A mock's collections hold the items their type and lengths ask for, and a build always ends."""

from datetime import date, time
from typing import Annotated, Any

import pytest
from pydantic import Field, create_model

from pipelex.cogt.content_generation.dry_mock import build_mock_object
from pipelex.cogt.content_generation.exceptions import DryRunMockBuildError
from pipelex.core.stuffs.structured_content import StructuredContent
from tests.helpers.mock_scopes import separate_mock_scopes

_ZeroToTen = Annotated[int, Field(ge=0, le=10)]
_ZeroToTwo = Annotated[int, Field(ge=0, le=2)]
_ZeroOrOne = Annotated[int, Field(ge=0, le=1)]
_Score = Annotated[float, Field(ge=0, le=1)]


def _built(*, annotation: Any) -> dict[str, Any]:
    model = create_model("CollectionModel", __base__=StructuredContent, items=(annotation, ...), count=(int, ...))
    return build_mock_object(model).model_dump()


@pytest.mark.timeout(60)
class TestMockCollections:
    @pytest.mark.parametrize(
        ("annotation", "length"),
        [
            pytest.param(Annotated[set[_ZeroToTen], Field(min_length=11)], 11, id="every-number-of-a-range"),
            pytest.param(Annotated[set[Annotated[int, Field(ge=-5, le=5)]], Field(min_length=11)], 11, id="every-number-around-zero"),
            pytest.param(Annotated[frozenset[Annotated[int, Field(ge=-10, le=0)]], Field(min_length=11)], 11, id="every-negative-number"),
            pytest.param(Annotated[set[Annotated[int, Field(ge=0, le=20, multiple_of=5)]], Field(min_length=5)], 5, id="every-multiple"),
            pytest.param(Annotated[set[_Score], Field(min_length=10)], 10, id="more-scores-than-tenths"),
            pytest.param(Annotated[set[Annotated[float, Field(ge=0, le=10)]], Field(min_length=30)], 30, id="more-than-the-whole-numbers"),
            pytest.param(Annotated[set[int], Field(min_length=301)], 301, id="many-numbers"),
            pytest.param(Annotated[set[int], Field(min_length=2000)], 2000, id="more-numbers-than-the-window"),
            pytest.param(Annotated[set[time], Field(min_length=97)], 97, id="many-times"),
            pytest.param(Annotated[set[date], Field(min_length=400)], 400, id="many-dates"),
            pytest.param(Annotated[set[bool], Field(min_length=2)], 2, id="both-booleans"),
            pytest.param(Annotated[set[tuple[_ZeroOrOne, _ZeroOrOne]], Field(min_length=3)], 3, id="pairs"),
            pytest.param(Annotated[dict[_ZeroToTwo, str], Field(min_length=3)], 3, id="every-key"),
        ],
    )
    def test_a_collection_of_distinct_values_is_filled(self, annotation: Any, length: int) -> None:
        for _ in separate_mock_scopes(count=5):
            assert len(_built(annotation=annotation)["items"]) == length

    @pytest.mark.parametrize("container", [set[str], frozenset[str]])
    def test_a_set_stating_no_least_length_holds_one_item(self, container: Any) -> None:
        """The order of several texts would follow Python's string hashes, which change with the process."""
        assert len(_built(annotation=Annotated[container, Field(max_length=5)])["items"]) == 1

    @pytest.mark.parametrize("container", [set[int], list[int], dict[int, str]])
    def test_a_greatest_length_alone_gives_a_short_collection(self, container: Any) -> None:
        assert 1 <= len(_built(annotation=Annotated[container, Field(max_length=365)])["items"]) <= 3
        assert not _built(annotation=Annotated[container, Field(max_length=0)])["items"]

    def test_zero_is_the_last_number_a_collection_takes(self) -> None:
        for _ in separate_mock_scopes(count=20):
            assert 0 not in _built(annotation=Annotated[set[_ZeroToTen], Field(min_length=10)])["items"]

    def test_a_large_collection_leaves_the_other_numbers_small(self) -> None:
        for _ in separate_mock_scopes(count=20):
            assert _built(annotation=Annotated[set[int], Field(min_length=301)])["count"] < 1000

    @pytest.mark.parametrize(
        "annotation",
        [
            pytest.param(Annotated[set[_ZeroToTwo], Field(min_length=5)], id="numbers"),
            pytest.param(Annotated[set[bool], Field(min_length=3)], id="booleans"),
            pytest.param(Annotated[dict[_ZeroToTwo, str], Field(min_length=5)], id="keys"),
        ],
    )
    def test_a_collection_nothing_can_fill_is_refused(self, annotation: Any) -> None:
        with pytest.raises(DryRunMockBuildError):
            _built(annotation=annotation)

    @pytest.mark.parametrize(
        ("annotation", "item_types"),
        [
            pytest.param(tuple[int, float], (int, float), id="pair"),
            pytest.param(tuple[float, int], (float, int), id="pair-the-other-way"),
            pytest.param(list[int | float], (int,), id="either"),
        ],
    )
    def test_a_container_keeps_its_fractional_items(self, annotation: Any, item_types: tuple[type[Any], ...]) -> None:
        items: list[Any] = list(_built(annotation=annotation)["items"])
        for item, item_type in zip(items, item_types, strict=True):
            assert type(item) is item_type

    @pytest.mark.parametrize(("annotation", "length"), [(dict[int, float], 1), (Annotated[dict[int, float], Field(min_length=2)], 2)])
    def test_a_dictionary_from_whole_to_fractional_numbers_is_filled(self, annotation: Any, length: int) -> None:
        items: dict[Any, Any] = _built(annotation=annotation)["items"]
        assert len(items) == length
        assert all(type(key) is int and type(value) is float for key, value in items.items())
