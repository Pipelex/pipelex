import gc
import weakref
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from polyfactory.factories.base import BaseFactory
from pydantic import Json, create_model
from pytest_mock import MockerFixture

from pipelex.cogt.content_generation.dry_mock import build_mock_object
from pipelex.cogt.content_generation.dry_run_factory import DryRunFactory
from pipelex.cogt.content_generation.exceptions import DryRunMockBuildError
from pipelex.core.pipes.declared_item_count_scope import scoped_dry_run_mock_budget
from pipelex.core.stuffs.structured_content import StructuredContent
from tests.helpers.mock_scopes import separate_mock_scopes


class _Leaf(StructuredContent):
    title: str
    score: int


class _Branch(StructuredContent):
    leaves: list[_Leaf]
    name: str


class _Tree(StructuredContent):
    branches: list[_Branch]
    label: str | None = None


class _KeyedJsonNode(StructuredContent):
    children: dict[str, Json["_KeyedJsonNode"]]


class _ListedJsonNode(StructuredContent):
    children: tuple[Json["_ListedJsonNode"], ...]


class TestDryRunFactoryCache:
    def test_a_second_mock_reuses_the_factory_of_its_class(self) -> None:
        """The factory of a class is made once for each set of field names, and kept on the class."""
        first = DryRunFactory.make_dry_run_factory(_Tree)
        assert DryRunFactory.make_dry_run_factory(_Tree) is first
        with_names = DryRunFactory.make_dry_run_factory(_Tree, snake_case_field_names={"label"})
        assert with_names is not first
        assert DryRunFactory.make_dry_run_factory(_Tree, snake_case_field_names={"label"}) is with_names

    def test_mocks_built_by_a_kept_factory_keep_their_shape(self) -> None:
        """Every mock is a valid object of its class, nested objects included, however many times the factory is reused."""
        for _ in range(3):
            mock = build_mock_object(_Tree)
            _Tree.model_validate(mock.model_dump())
            for branch in mock.branches:
                assert isinstance(branch, _Branch)
                assert all(isinstance(leaf, _Leaf) for leaf in branch.leaves)

    @pytest.mark.parametrize(
        "annotation",
        [
            pytest.param(Json[int], id="integer"),
            pytest.param(Json[UUID], id="identifier"),
            pytest.param(Json[Decimal], id="decimal"),
            pytest.param(Json[dict[str, int]], id="dictionary"),
            pytest.param(Json[_Leaf], id="model"),
            pytest.param(Json[int] | None, id="optional"),
            pytest.param(Json[dict[str, int]] | None, id="optional-dictionary"),
            pytest.param(Json[_Leaf] | None, id="optional-model"),
            pytest.param(list[Json[int]], id="list-items"),
        ],
    )
    def test_a_field_read_from_json_builds_every_time(self, annotation: Any) -> None:
        """Polyfactory takes the constraint asking for JSON off the field it keeps, so a second build would miss it."""
        model = create_model("JsonModel", __base__=StructuredContent, value=(annotation, ...))
        assert build_mock_object(model) == build_mock_object(model)
        for _ in separate_mock_scopes(count=20):
            build_mock_object(model)

    @pytest.mark.parametrize("model", [pytest.param(_KeyedJsonNode, id="dictionary"), pytest.param(_ListedJsonNode, id="tuple")])
    def test_a_structure_holding_itself_as_json_is_refused_as_unbuildable(self, model: type[StructuredContent]) -> None:
        """Polyfactory stops at a class it is already building with a marker, which is no value to write as JSON."""
        with pytest.raises(DryRunMockBuildError):
            build_mock_object(model)

    def test_a_mock_built_without_validation_holds_what_the_json_reads_as(self) -> None:
        """A run's mock input skips validation, which reads the JSON text, so a template would meet the text itself."""
        model = create_model("JsonInputModel", __base__=StructuredContent, count=(Json[int], ...), leaves=(Json[list[_Leaf]], ...))
        factory = DryRunFactory.make_dry_run_factory(model)
        for _ in range(2):
            mock = DryRunFactory.build_mock(factory, factory_use_construct=True).model_dump()
            assert isinstance(mock["count"], int)
            assert isinstance(mock["leaves"], list)

    def test_a_kept_factory_still_counts_every_nested_object(self) -> None:
        """Reusing a factory changes nothing to the budget: each build counts the objects it holds."""
        build_mock_object(_Tree)
        with scoped_dry_run_mock_budget() as tally:
            mock = build_mock_object(_Tree)
        nested_count = sum(1 + len(branch.leaves) for branch in mock.branches)
        assert tally.built == 1 + nested_count

    def test_the_provider_map_is_built_once_per_factory(self, mocker: MockerFixture) -> None:
        """Polyfactory's provider map is built once for a factory, and again once what it is made of changes."""
        factory = DryRunFactory.make_dry_run_factory(_Tree)
        provider_map = factory.get_provider_map()
        assert factory.get_provider_map() is provider_map
        mocker.patch.dict(BaseFactory._providers, {complex: lambda: complex(1, 2)})  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        rebuilt_map = factory.get_provider_map()
        assert rebuilt_map is not provider_map
        assert complex in rebuilt_map

    def test_building_again_makes_no_new_factory_class(self, mocker: MockerFixture) -> None:
        """The factories polyfactory makes for nested objects are kept, so a later build makes none."""
        build_mock_object(_Tree)
        create_spy = mocker.spy(BaseFactory, "create_factory")
        build_mock_object(_Tree)
        assert create_spy.call_count == 0

    def test_a_nested_factory_is_made_with_the_context_of_the_build(self, mocker: MockerFixture) -> None:
        """Polyfactory asks for a nested factory with the context of the build too from 3.5.1, and with the model alone before."""
        factory = DryRunFactory.make_dry_run_factory(_Tree)
        make_factory = mocker.patch.object(BaseFactory, "_get_or_create_factory")
        build_context = {"seen_models": set[type]()}
        made = factory._get_or_create_factory(model=_Leaf, build_context=build_context)  # type: ignore[call-arg]  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage, reportCallIssue]
        assert made is make_factory.return_value
        make_factory.assert_called_once_with(model=_Leaf, build_context=build_context)

    def test_the_factory_is_released_with_its_class(self) -> None:
        """A factory kept on a class goes with the class, as a library's classes go with their library."""
        transient_class = create_model("TransientCacheModel", __base__=StructuredContent, text=(str, ...))
        build_mock_object(transient_class)
        class_ref = weakref.ref(transient_class)
        factory_ref = weakref.ref(DryRunFactory.make_dry_run_factory(transient_class))
        del transient_class
        gc.collect()
        assert class_ref() is None
        assert factory_ref() is None
