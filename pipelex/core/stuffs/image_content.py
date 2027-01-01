from typing import TYPE_CHECKING, Any, Self

from pydantic import Field, model_validator
from typing_extensions import override

from pipelex.core.stuffs.held_file_form import make_held_file_form
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.tools.jinja2.image_registry import ImageRegistry
from pipelex.tools.jinja2.jinja2_rendering import render_jinja2_sync
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.tools.markdown.pretty_markdown import pretty_markdown
from pipelex.tools.misc.http_utils import validate_url_resource_exists
from pipelex.tools.misc.pretty import require_rich_for_rendering
from pipelex.tools.templating.text_format import TextFormat
from pipelex.tools.typing.validation_exceptions import InputFreeValueError
from pipelex.tools.uri.uri_resolver import describe_uri, extract_filename_from_uri

if TYPE_CHECKING:
    from pipelex.tools.misc.pretty import PrettyPrintable


class ImageContent(StuffContent):
    """An image"""

    url: str = Field(..., description="The image URL: a storage URI, an HTTP(S) URL, or a base64 data URL")

    public_url: str | None = Field(default=None, description="The public URL of the image")
    source_prompt: str | None = Field(default=None, description="The source prompt of the image")
    source_negative_prompt: str | None = Field(default=None, description="The source negative prompt of the image")
    caption: str | None = Field(default=None, description="The caption of the image")
    mime_type: str | None = Field(default=None, description="The MIME type of the image")
    width: int | None = Field(default=None, gt=0, description="The width of the image, in pixels")
    height: int | None = Field(default=None, gt=0, description="The height of the image, in pixels")
    filename: str | None = Field(default=None, description="The original filename of the image")

    @model_validator(mode="after")
    def _validate_paired_dimensions(self) -> Self:
        """Pixel dimensions come from measuring the image, which yields both — a lone one is a bug."""
        if (self.width is None) != (self.height is None):
            msg = "An Image carries both width and height, or neither — a lone pixel dimension is not a valid state."
            raise InputFreeValueError(msg)
        return self

    @model_validator(mode="after")
    def _auto_populate_filename(self) -> Self:
        """Auto-populate filename from url when it is a local file path."""
        if self.filename is None:
            self.filename = extract_filename_from_uri(self.url)
        return self

    @override
    def validate_resources(self) -> None:
        validate_url_resource_exists(self.url)

    @property
    @override
    def content_type(self) -> str | None:
        return self.mime_type

    @property
    @override
    def short_desc(self) -> str:
        url_desc = describe_uri(self.url)
        return f"{url_desc} of an image"

    @override
    def rendered_plain(self) -> str:
        return self.url[:500]

    @override
    def rendered_html(self) -> str:
        template_source = '<img src="{{ url|e }}" class="msg-img">'
        return render_jinja2_sync(
            template_source=template_source,
            template_category=TemplateCategory.HTML,
            templating_context={
                "url": self.public_url or self.url,
            },
        )

    @override
    def rendered_markdown(self, *, level: int = 1, is_pretty: bool = False) -> str:
        return f"![{self.url[:100]}]({self.url})"

    def rendered_held_form(self) -> dict[str, Any]:
        """The fields the file has, without its public link: what a structure holding it writes (`HeldFormRenderable`)."""
        return make_held_file_form(content=self)

    def render_with_images(
        self,
        *,
        registry: ImageRegistry,
        text_format: TextFormat,  # ruff: ignore[unused-method-argument]
    ) -> str:
        """Register this image and return a token."""
        image_index = registry.register_image(self)
        return f"[Image {image_index + 1}]"

    @override
    def rendered_pretty(self, *, title: str | None = None, depth: int = 0) -> "PrettyPrintable":
        require_rich_for_rendering()
        from rich.console import Group
        from rich.text import Text

        group = Group()

        # title indicating it's an image:
        title_text = Text("Image:", style="bold cyan")
        group.renderables.append(title_text)

        # URL with clickable markdown link
        display_url = f"{self.url[:200]}…" if len(self.url) > 201 else self.url
        url_markdown = pretty_markdown(markdown_text=f"**URL:** [{display_url}]({self.url})")
        group.renderables.append(url_markdown)

        # Display link if present
        if self.public_url is not None:
            link_text = Text()
            link_text.append("Public URL: ", style="bold")
            link_text.append("Open Image", style=f"cyan link {self.public_url}")
            group.renderables.append(link_text)

        # Caption if present
        if self.caption:
            caption_text = Text()
            caption_text.append("Caption: ", style="bold")
            caption_text.append(self.caption, style="yellow italic")
            group.renderables.append(caption_text)

        # Size if present
        if self.width is not None and self.height is not None:
            size_text = Text()
            size_text.append("Size: ", style="bold")
            size_text.append(f"{self.width}x{self.height}", style="dim")
            group.renderables.append(size_text)

        # MIME type if present
        if self.mime_type:
            mime_type_text = Text()
            mime_type_text.append("MIME Type: ", style="bold")
            mime_type_text.append(self.mime_type, style="dim")
            group.renderables.append(mime_type_text)

        # Source prompt if present
        if self.source_prompt:
            group.renderables.append(Text())  # Add spacing
            prompt_text = Text()
            prompt_text.append("Source Prompt:\n", style="bold")
            prompt_text.append(self.source_prompt, style="dim italic")
            group.renderables.append(prompt_text)

        # Source negative prompt if present
        if self.source_negative_prompt:
            group.renderables.append(Text())  # Add spacing
            negative_prompt_text = Text()
            negative_prompt_text.append("Source Negative Prompt: ", style="bold")
            negative_prompt_text.append(self.source_negative_prompt, style="dim italic")
            group.renderables.append(negative_prompt_text)

        return group
