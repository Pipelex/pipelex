from typing import TYPE_CHECKING, Any

from pydantic import Field
from typing_extensions import override

from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.text_and_images_content import TextAndImagesContent
from pipelex.tools.markdown.pretty_markdown import pretty_markdown
from pipelex.tools.misc.pretty import require_rich_for_rendering
from pipelex.tools.typing.pydantic_utils import is_showing_same_fields

if TYPE_CHECKING:
    from pipelex.tools.misc.pretty import PrettyPrintable


class PageContent(StructuredContent):
    """The content of a page of a document, comprising text and linked images and an optional page view image"""

    text_and_images: TextAndImagesContent = Field(..., description="The text and images content extracted from the page")
    page_view: ImageContent | None = Field(default=None, description="The screenshot of the page")

    @property
    def _is_written_as_text(self) -> bool:
        """Whether the page's text stands for it: neither its class nor its text's adds a field or hides one.

        A concept refining `Page` does neither.
        """
        return is_showing_same_fields(model_class=type(self), base_class=PageContent) and self.text_and_images.is_written_as_text

    @override
    def rendered_markdown(self, *, level: int = 1, is_pretty: bool = False) -> str:
        """The page's text, its images and its view left out: `| with_images` is what sends them to a model.

        A class adding fields of its own renders as a structure, so that none of them is lost, and so does one hiding a field.
        """
        if not self._is_written_as_text:
            return super().rendered_markdown(level=level, is_pretty=is_pretty)
        return self.text_and_images.rendered_markdown(level=level, is_pretty=is_pretty)

    def rendered_held_form(self) -> dict[str, Any] | str:
        """The page's text: what a structure holding the page writes (`HeldFormRenderable`)."""
        if not self._is_written_as_text:
            return {field_name: getattr(self, field_name) for field_name in type(self).model_fields}
        return self.text_and_images.rendered_plain()

    @override
    def rendered_pretty(self, *, title: str | None = None, depth: int = 0) -> "PrettyPrintable":
        require_rich_for_rendering()
        from rich.console import Group
        from rich.text import Text

        # If there's no page_view, just return the text_and_images rendering
        if self.page_view is None:
            return self.text_and_images.rendered_pretty(depth=depth)

        # If there's a page_view, create a group with both
        group = Group()

        # Add the text and images content
        group.renderables.append(self.text_and_images.rendered_pretty(depth=depth))

        # Add the page view section
        group.renderables.append(Text("\nPage View:", style="bold cyan"))
        url_markdown = pretty_markdown(markdown_text=f"[{self.page_view.url}…]({self.page_view.url})")
        group.renderables.append(url_markdown)
        link = self.page_view.public_url
        if link is not None:
            link_text = Text("Display", style=f"cyan link {link}")
            group.renderables.append(link_text)

        return group
