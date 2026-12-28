from typing import TYPE_CHECKING, Any, TypeVar, final

from kajson.json_encoder import UniversalJSONEncoder
from mthds.protocol.stuff import StuffContentAbstract
from typing_extensions import override

from pipelex.core.stuffs.exceptions import StoredValueNotLoadedError
from pipelex.system.exceptions import WorkRefusedError
from pipelex.tools.markdown.markdown_parser import sharing_markdown_allowance
from pipelex.tools.misc.pretty import PrettyPrinter, PrettyPrintMode, PrettyRenderable, pretty_print, require_rich_for_rendering
from pipelex.tools.misc.structured_text import indented_json
from pipelex.tools.templating.text_format import TextFormat
from pipelex.tools.typing.pydantic_utils import CustomBaseModel

if TYPE_CHECKING:
    from pipelex.tools.misc.pretty import PrettyPrintable

StuffContentType = TypeVar("StuffContentType", bound="StuffContent")


class StuffContent(PrettyRenderable, CustomBaseModel, StuffContentAbstract):
    @override
    def __str__(self) -> str:
        return self.rendered_plain()

    def validate_resources(self) -> None:
        """Validate that external resources (URLs, file paths) referenced by this content exist.

        Override in subclasses that reference external resources (e.g., ImageContent, DocumentContent).
        Called during pipeline execution (both live and dry-run) rather than at model instantiation.
        """

    @property
    def content_type(self) -> str | None:
        """Return the MIME type of the content, or None if not applicable."""
        return None

    @property
    def short_desc(self) -> str:
        return f"some {self.__class__.__name__}"

    @final
    def smart_dump(self) -> dict[str, Any]:
        """Serialize content for storage or transmission.

        Returns a dictionary representation suitable for JSON serialization.
        This method is final and should not be overridden in subclasses.
        For custom rendering, override the rendered_* methods instead.
        """
        return self.model_dump(serialize_as_any=True)

    # -------------------------------------------------------------------------------------
    # Sync implementations - override these in subclasses for sync operations
    # -------------------------------------------------------------------------------------

    def rendered_plain(self) -> str:
        """Render content as plain text for console output or simple text contexts.

        Defaults to markdown rendering. Override in subclasses for custom plain text output.
        """
        return self.rendered_markdown()

    def rendered_html(self) -> str:
        """Render content as HTML for web display.

        Defaults to JSON wrapped in pre tags. Override in subclasses for custom HTML output.
        """
        return f"<pre>{self.rendered_json()}</pre>"

    def rendered_markdown(self, *, level: int = 1, is_pretty: bool = False) -> str:  # ruff: ignore[unused-method-argument]
        """Render content as Markdown for documentation or LLM prompts.

        Defaults to JSON in a code block. Override in subclasses for custom Markdown output.
        """
        return f"```json\n{self.rendered_json()}\n```"

    def rendered_json(self) -> str:
        """Render content as a JSON string for data exchange.

        Defaults to the kajson encoding of smart_dump. Override in subclasses for custom JSON output.
        """
        return indented_json(self.smart_dump(), indent=4, encoder_class=UniversalJSONEncoder)

    @final
    def rendered_for_prompt(self, *, text_format: TextFormat = TextFormat.PLAIN) -> str:
        match text_format:
            case TextFormat.PLAIN:
                return self.rendered_plain()
            case TextFormat.HTML:
                return self.rendered_html()
            case TextFormat.MARKDOWN:
                return self.rendered_markdown()
            case TextFormat.JSON:
                return self.rendered_json()

    # -------------------------------------------------------------------------------------
    # Override these in subclasses that need async operations
    # -------------------------------------------------------------------------------------

    @final
    async def rendered_for_template_async(self, *, text_format: TextFormat = TextFormat.PLAIN) -> str:
        match text_format:
            case TextFormat.PLAIN:
                return await self.rendered_plain_async()
            case TextFormat.HTML:
                return await self.rendered_html_async()
            case TextFormat.MARKDOWN:
                return await self.rendered_markdown_async()
            case TextFormat.JSON:
                return await self.rendered_json_async()

    async def rendered_plain_async(self) -> str:
        return self.rendered_plain()

    async def rendered_html_async(self) -> str:
        """Default HTML rendering - subclasses can override for custom rendering."""
        return self.rendered_html()

    async def rendered_markdown_async(self, *, level: int = 1, is_pretty: bool = False) -> str:
        """Default Markdown rendering - subclasses can override for custom rendering."""
        return self.rendered_markdown(level=level, is_pretty=is_pretty)

    async def rendered_json_async(self) -> str:
        return self.rendered_json()

    # -------------------------------------------------------------------------
    # Pretty printing
    # -------------------------------------------------------------------------

    @override
    def rendered_pretty(self, *, title: str | None = None, depth: int = 0) -> "PrettyPrintable":
        """Render content for pretty printing.

        Args:
            title: Optional title for the rendering
            depth: Current nesting depth, used to prevent nesting too many sub-tables which would end up too narrow in the console
        """
        require_rich_for_rendering()
        from rich.json import JSON

        json_data = self.smart_dump()
        return JSON.from_data(json_data, indent=4)

    def pretty_print_content(self, *, title: str | None = None) -> None:
        # A print only shows a value its step already has, so a text the work policy refuses never fails that step.
        try:
            self._pretty_print_content(title=title)
        except WorkRefusedError as exc:
            pretty_print(f"{exc.reason} {exc.advice}", title=title)

    def _pretty_print_content(self, *, title: str | None) -> None:
        # The mode is read before anything is rendered: a silent printer builds nothing, and a poor one
        # prints the plain rendering rather than building a Rich tree it would only flatten again.
        match PrettyPrinter.mode:
            case PrettyPrintMode.SILENT:
                return
            case PrettyPrintMode.POOR:
                # A step's output prints before anything loads its stored values, which the plain rendering refuses to read:
                # such an output prints as its JSON, each stored value as its reference, as the pretty view shows it.
                try:
                    plain = self.rendered_plain()
                except StoredValueNotLoadedError:
                    plain = self.model_dump_json(indent=4, serialize_as_any=True)
                pretty_print(plain, title=title)
            case PrettyPrintMode.RICH:
                # The texts of one content are formatted as Markdown under one allowance, those past it shown as written.
                with sharing_markdown_allowance():
                    pretty = self.rendered_pretty()
                width = PrettyPrinter.pretty_width()
                pretty_print(pretty, title=title, width=width)
