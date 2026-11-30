import pytest

from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.structured_content import StructuredContent


class DataItem(StructuredContent):
    """Test structured content that uses level and is_pretty in markdown rendering."""

    user_name: str
    item_count: int


class TestListContentAsyncMarkdown:
    """Test that ListContent.rendered_markdown_async passes level and is_pretty parameters correctly."""

    @pytest.mark.asyncio(loop_scope="class")
    @pytest.mark.parametrize(
        ("items", "level", "is_pretty"),
        [
            ([("Alice", 10)], 2, False),
            ([("Bob", 5)], 1, True),
            ([("Charlie", 15), ("Diana", 20)], 3, True),
        ],
        ids=["level", "is-pretty", "level-and-is-pretty"],
    )
    async def test_rendered_markdown_async_matches_sync(self, items: list[tuple[str, int]], level: int, is_pretty: bool):
        """The async rendering passes `level` and `is_pretty` on to nested items exactly as the sync one does.

        `level` sets the markdown heading depth (`#` vs `##` vs `###`); `is_pretty` prettifies keys
        (`user_name` becomes `User Name`).
        """
        list_content = ListContent[DataItem](items=[DataItem(user_name=user_name, item_count=item_count) for user_name, item_count in items])

        sync_result = list_content.rendered_markdown(level=level, is_pretty=is_pretty)
        async_result = await list_content.rendered_markdown_async(level=level, is_pretty=is_pretty)

        assert sync_result == async_result, (
            f"Sync and async rendered_markdown produce different output with level={level}, is_pretty={is_pretty}.\n"
            f"Sync result:\n{sync_result}\n\n"
            f"Async result:\n{async_result}"
        )
