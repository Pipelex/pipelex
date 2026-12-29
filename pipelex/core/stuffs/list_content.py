from typing import TYPE_CHECKING, Any, Generic, Iterator, overload

from typing_extensions import override

from pipelex.core.stuffs.gap_content import GapContent
from pipelex.core.stuffs.stuff_content import StuffContent, StuffContentType
from pipelex.tools.jinja2.image_registry import ImageRegistry
from pipelex.tools.jinja2.image_renderable import ImageRenderable
from pipelex.tools.misc.pretty import MAX_RENDER_DEPTH, PrettyPrinter, require_rich_for_rendering
from pipelex.tools.misc.structured_text import writing_parts_of_one_text
from pipelex.tools.templating.text_format import TextFormat

if TYPE_CHECKING:
    from pipelex.tools.misc.pretty import PrettyPrintable


class ListContent(StuffContent, Generic[StuffContentType]):
    """A list of values, in which a `GapContent` may stand in the place of an item that is missing.

    The length, the indexes and the iteration count every slot, a gap included, so that an item's position is its place in the
    batch the list came from. A reader declaring its input `X[]` is handed the list without its gaps (`without_gaps`).
    """

    items: list[StuffContentType]

    @property
    def nb_items(self) -> int:
        """The number of slots, a missing item's included."""
        return len(self.items)

    def get_items(self, item_type: type[StuffContent]) -> list[StuffContent]:
        return [item for item in self.items if isinstance(item, item_type)]

    @property
    def gaps(self) -> list[GapContent]:
        """The gaps of the list, in its order."""
        return [item for item in self.items if isinstance(item, GapContent)]

    @property
    def has_gaps(self) -> bool:
        return any(isinstance(item, GapContent) for item in self.items)

    @property
    def values(self) -> list[StuffContentType]:
        """The items that exist, in the list's order."""
        return [item for item in self.items if not isinstance(item, GapContent)]

    def without_gaps(self) -> "ListContent[StuffContentType]":
        """The list holding the items that exist alone: this very list when it has no gap, else another one, this one unchanged."""
        if not self.has_gaps:
            return self
        return self.model_copy(update={"items": self.values})

    # -------------------------------------------------------------------------------------
    # Iterator protocol - enables direct iteration over ListContent
    # Overrides BaseModel.__iter__ which iterates field names. This is intentional:
    # ListContent should iterate over its items, not its field names.
    # -------------------------------------------------------------------------------------

    @override
    def __iter__(self) -> Iterator[StuffContentType]:  # type: ignore[override]
        """Enable direct iteration: for item in list_content.

        Note: This overrides BaseModel.__iter__ which would iterate field names.
        For ListContent, iterating over items is the expected behavior.
        """
        return iter(self.items)

    def __len__(self) -> int:
        """Enable len(list_content)."""
        return len(self.items)

    @overload
    def __getitem__(self, index: int) -> StuffContentType: ...

    @overload
    def __getitem__(self, index: slice) -> list[StuffContentType]: ...

    def __getitem__(self, index: int | slice) -> StuffContentType | list[StuffContentType]:
        """Enable indexing: list_content[0], list_content[-1], list_content[1:3]."""
        return self.items[index]

    def __contains__(self, item: object) -> bool:
        """Enable 'in' operator: if item in list_content."""
        return item in self.items

    @property
    @override
    def short_desc(self) -> str:
        nb_gaps = len(self.gaps)
        if nb_gaps:
            values_desc = self.without_gaps().short_desc
            return f"{values_desc} with {nb_gaps} missing item{'s' if nb_gaps > 1 else ''}"
        nb_items = len(self.items)
        if nb_items == 0:
            return "empty list"
        if nb_items == 1:
            return f"list of 1 {self.items[0].__class__.__name__}"
        item_classes: list[str] = [item.__class__.__name__ for item in self.items]
        item_classes_set = set(item_classes)
        nb_classes = len(item_classes_set)
        if nb_classes == 1:
            return f"list of {len(self.items)} {item_classes[0]}s"
        elif nb_items == nb_classes:
            return f"list of {len(self.items)} items of different types"
        else:
            return f"list of {len(self.items)} items of {nb_classes} different types"

    @property
    def _is_list_of_texts(self) -> bool:
        """Whether every item that exists is a plain text, which prints as a bullet, as the reason of a gap then does."""
        return all(item.__class__.__name__ == "TextContent" or isinstance(item, GapContent) for item in self.items)

    @override
    def model_dump(self, *args: Any, **kwargs: Any):
        obj_dict = super().model_dump(*args, **kwargs)
        obj_dict["items"] = [item.model_dump(*args, **kwargs) for item in self.items]
        return obj_dict

    @override
    def rendered_html(self) -> str:
        if not self.items:
            return "<ul><li><em>empty</em></li></ul>"

        rows = [f"<li>{item.rendered_html()}</li>" for item in self.items]
        return f"<ul>{''.join(rows)}</ul>"

    # -------------------------------------------------------------------------------------
    # Sync implementations
    # -------------------------------------------------------------------------------------

    @override
    def rendered_plain(self) -> str:
        return self.rendered_markdown()

    @override
    def rendered_markdown(self, *, level: int = 1, is_pretty: bool = False) -> str:
        rendered = ""
        with writing_parts_of_one_text():
            if self._is_list_of_texts:
                for item in self.items:
                    rendered += f" • {item.rendered_markdown(level=level, is_pretty=is_pretty)}\n"
            else:
                for item_index, item in enumerate(self.items):
                    rendered += f"\n • item #{item_index + 1}:\n\n"
                    rendered += item.rendered_markdown(level=level, is_pretty=is_pretty)
                    rendered += "\n"
        return rendered

    # -------------------------------------------------------------------------------------
    # Async implementations - kept for recursive methods that may need to await nested content
    # -------------------------------------------------------------------------------------

    @override
    async def rendered_plain_async(self) -> str:
        return await self.rendered_markdown_async()

    @override
    async def rendered_markdown_async(self, *, level: int = 1, is_pretty: bool = False) -> str:
        rendered = ""
        with writing_parts_of_one_text():
            if self._is_list_of_texts:
                for item in self.items:
                    rendered += f" • {await item.rendered_markdown_async(level=level, is_pretty=is_pretty)}\n"
            else:
                for item_index, item in enumerate(self.items):
                    rendered += f"\n • item #{item_index + 1}:\n\n"
                    rendered += await item.rendered_markdown_async(level=level, is_pretty=is_pretty)
                    rendered += "\n"
        return rendered

    def render_with_images(
        self,
        *,
        registry: ImageRegistry,
        text_format: TextFormat,
    ) -> str:
        """Render each item with images."""
        parts: list[str] = []
        with writing_parts_of_one_text():
            for item in self.items:
                if isinstance(item, ImageRenderable):  # pyright: ignore[reportUnnecessaryIsInstance]
                    rendered = item.render_with_images(registry=registry, text_format=text_format)
                else:
                    rendered = item.rendered_markdown()
                if rendered:
                    parts.append(rendered)
        return "\n".join(parts)

    @override
    def rendered_pretty(self, *, title: str | None = None, depth: int = 0) -> "PrettyPrintable":
        require_rich_for_rendering()
        from rich.pretty import Pretty
        from rich.table import Table

        # Check if we've exceeded maximum depth - fall back to Pretty rendering
        # Pretty shows the Python object structure beautifully, just like when calling pretty_print(stuff)
        if depth >= MAX_RENDER_DEPTH:
            return Pretty(self)

        table = Table(
            title=title,
            show_header=False,
            show_edge=False,
            show_lines=True,
            border_style="white",
            width=PrettyPrinter.pretty_width(depth=depth),
        )
        table.add_column("No.", style="yellow", justify="center", width=6)
        table.add_column("Content", style="white")

        with writing_parts_of_one_text():
            for item_index, item in enumerate(self.items):
                item_number = str(item_index + 1)
                item_content = item.rendered_pretty(depth=depth + 1)
                table.add_row(item_number, item_content)

        return table
