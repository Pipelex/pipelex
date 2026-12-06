import pytest
from pydantic import create_model
from pytest_mock import MockerFixture

from pipelex.cogt.content_generation.dry_mock import build_mock_object, build_mock_objects
from pipelex.config import get_config
from pipelex.core.pipes.declared_item_count_scope import scoped_dry_run_mock_budget
from pipelex.core.pipes.exceptions import DryRunMockBudgetError
from pipelex.core.stuffs.structured_content import StructuredContent

# Three levels of a concept structure, each holding two of the level below: a mock of the top holds seven objects.
_Leaf = create_model("Leaf", __base__=StructuredContent, title=(str, ...))
_Branch = create_model("Branch", __base__=StructuredContent, left=(_Leaf, ...), right=(_Leaf | None, None))
_Tree = create_model("Tree", __base__=StructuredContent, first=(_Branch, ...), second=(_Branch, ...))


class TestDryRunMockNestedCount:
    def test_a_mock_object_counts_every_object_nested_in_it(self) -> None:
        """A mock of a structure counts one item for itself and one for each object it holds, optional ones included."""
        with scoped_dry_run_mock_budget() as tally:
            build_mock_object(_Tree)
        assert tally.built == 7

    def test_a_list_of_mock_objects_counts_every_nested_object_of_each(self) -> None:
        """Each object of a mock list counts as many items as it holds objects."""
        with scoped_dry_run_mock_budget() as tally:
            build_mock_objects(_Tree, count=3)
        assert tally.built == 21

    def test_nested_objects_past_the_budget_are_refused(self, mocker: MockerFixture) -> None:
        """A budget the top-level objects fit within, but not the objects nested in them, refuses the build."""
        mocker.patch.object(get_config().interpreter.method_limits, "max_dry_run_mock_items", 5)
        with scoped_dry_run_mock_budget(), pytest.raises(DryRunMockBudgetError):
            build_mock_object(_Tree)
