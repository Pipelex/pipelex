from typing import TYPE_CHECKING, Any

from pydantic import Field
from typing_extensions import override

from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.tools.jinja2.image_registry import ImageRegistry
from pipelex.tools.markdown.pretty_markdown import pretty_markdown
from pipelex.tools.misc.pretty import require_rich_for_rendering
from pipelex.tools.templating.text_format import TextFormat
from pipelex.tools.typing.pydantic_utils import is_showing_same_fields

if TYPE_CHECKING:
    from pipelex.tools.misc.pretty import PrettyPrintable


class TextAndImagesContent(StuffContent):
    text: TextContent | None = Field(default=None, description="A text content")
    images: list[ImageContent] | None = Field(default=None, description="A list of images that were extracted from the text")
    raw_html: str | None = Field(default=None, description="The raw HTML of the fetched page, if requested")

    @property
    @override
    def short_desc(self) -> str:
        text_count = 1 if self.text else 0
        image_count = len(self.images) if self.images else 0
        return f"text and image content ({text_count} text, {image_count} images)"

    # -------------------------------------------------------------------------------------
    # Sync implementations
    # -------------------------------------------------------------------------------------

    @override
    def rendered_plain(self) -> str:
        if self.text:
            return self.text.rendered_plain()
        return ""

    @override
    def rendered_markdown(self, *, level: int = 1, is_pretty: bool = False) -> str:
        if self.text:
            return self.text.rendered_markdown(level=level, is_pretty=is_pretty)
        return ""

    @property
    def is_written_as_text(self) -> bool:
        """Whether its text stands for it inside what holds it: its class adds no field and hides none."""
        return is_showing_same_fields(model_class=type(self), base_class=TextAndImagesContent)

    def rendered_held_form(self) -> dict[str, Any] | str:
        """Its text, as it renders by itself: what a structure holding it writes (`HeldFormRenderable`).

        A class adding fields of its own answers all of its fields, so that none of them is lost, and so does one hiding a
        field, which the reader leaves out.
        """
        if not self.is_written_as_text:
            return {field_name: getattr(self, field_name) for field_name in type(self).model_fields}
        return self.rendered_plain()

    # TODO: include the images into the HTML rendering
    @override
    def rendered_html(self) -> str:
        if self.raw_html:
            return self.raw_html
        if self.text:
            return self.text.rendered_html()
        return ""

    # -------------------------------------------------------------------------------------
    # Async implementations
    # -------------------------------------------------------------------------------------

    @override
    async def rendered_markdown_async(self, *, level: int = 1, is_pretty: bool = False) -> str:
        if self.text:
            rendered = await self.text.rendered_markdown_async(level=level, is_pretty=is_pretty)
        else:
            rendered = ""
        return rendered

    # TODO: include the images into the HTML rendering
    @override
    async def rendered_html_async(self) -> str:
        if self.raw_html:
            return self.raw_html
        if self.text:
            rendered = await self.text.rendered_html_async()
        else:
            rendered = ""
        return rendered

    def render_with_images(
        self,
        *,
        registry: ImageRegistry,
        text_format: TextFormat,
    ) -> str:
        """Render text, then register images."""
        parts: list[str] = []
        if self.text:
            parts.append(self.text.rendered_for_prompt(text_format=text_format))
        if self.images:
            for image in self.images:
                image_index = registry.register_image(image)
                parts.append(f"[Image {image_index + 1}]")
        return "\n".join(parts)

    @override
    def rendered_pretty(self, *, title: str | None = None, depth: int = 0) -> "PrettyPrintable":
        require_rich_for_rendering()
        from rich.console import Group
        from rich.table import Table
        from rich.text import Text

        # If neither text nor images are present
        if not self.text and not self.images:
            return Text("(empty)", style="dim italic")

        # If only text is present, render as Markdown
        if self.text and not self.images:
            return pretty_markdown(markdown_text=self.text.require_text())

        group = Group()

        # Add text section if present
        if self.text:
            group.renderables.append(Text("Text:", style="bold cyan"))
            group.renderables.append(pretty_markdown(markdown_text=self.text.require_text()))
            if self.images:
                group.renderables.append(Text())  # Add spacing

        # Add images section if present
        if self.images:
            # Check if any image has a caption (for table column headers)
            has_captions = any(image.caption for image in self.images)
            has_public_urls = any(image.public_url for image in self.images)

            table = Table(
                title=f"Images ({len(self.images)}):",
                title_style="bold cyan",
                title_justify="left",
                show_header=True,
                header_style="dim",
                border_style="dim",
            )
            table.add_column("Index")
            table.add_column("URL")
            if has_public_urls:
                table.add_column("")
            if has_captions:
                table.add_column("Caption", style="yellow italic")

            for idx, image_content in enumerate(self.images):
                index_text = Text.from_markup(f"[dim]img-[/dim][yellow]{idx}[/yellow]")
                display_url = f"{image_content.url[:35]}…" if len(image_content.url) > 2500 else image_content.url
                url_markdown = pretty_markdown(markdown_text=f"[{display_url}]({image_content.url})")
                link = image_content.public_url
                if link is not None:
                    link_text = Text("Display", style=f"cyan link {link}")
                else:
                    link_text = Text()
                if has_captions and has_public_urls:
                    table.add_row(index_text, url_markdown, link_text, image_content.caption or "/")
                elif has_captions:
                    table.add_row(index_text, url_markdown, image_content.caption or "/")
                elif has_public_urls:
                    table.add_row(index_text, url_markdown, link_text)
                else:
                    table.add_row(index_text, url_markdown)

            group.renderables.append(table)

        return group
