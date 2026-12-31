from typing import TYPE_CHECKING, Any, Self

from pydantic import Field, model_validator
from typing_extensions import override

from pipelex.core.stuffs.held_file_form import make_held_file_form
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.tools.jinja2.jinja2_rendering import render_jinja2_sync
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.tools.misc.http_utils import validate_url_resource_exists
from pipelex.tools.misc.pretty import require_rich_for_rendering
from pipelex.tools.uri.uri_resolver import describe_uri, extract_filename_from_uri

if TYPE_CHECKING:
    from pipelex.tools.misc.pretty import PrettyPrintable


class AudioContent(StuffContent):
    """An audio recording.

    An `Audio` is a file, as an `Image` or a `Document` is, and is its own native: it refines neither and neither refines
    it, and its fields are not Document's, so the structural fallback of concept compatibility never takes one for the
    other. `source_text` is what marks generated speech: the operator that synthesizes speech sets it to the text it
    spoke, and no other producer sets it, so its absence states nothing about how the audio was made.
    """

    url: str = Field(..., description="The audio file URL: a storage URI, an HTTP(S) URL, or a base64 data URL")

    public_url: str | None = Field(default=None, description="The public HTTPS URL of the audio file")
    mime_type: str | None = Field(default=None, description="The MIME type of the audio file")
    filename: str | None = Field(default=None, description="The original filename of the audio file")
    title: str | None = Field(default=None, description="The title of the recording")
    duration_seconds: float | None = Field(
        default=None, ge=0, allow_inf_nan=False, strict=True, description="The length of the recording, in seconds"
    )
    source_text: str | None = Field(default=None, description="The text that was spoken to generate the audio, present only on generated speech")

    @model_validator(mode="after")
    def _auto_populate_filename(self) -> Self:
        """Auto-populate filename from url when it is a local file path."""
        if self.filename is None:
            self.filename = extract_filename_from_uri(self.url)
        return self

    @property
    def is_generated_speech(self) -> bool:
        """Whether a producer marked this audio as generated speech, by setting `source_text`."""
        return self.source_text is not None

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
        if self.title:
            return f"audio: {self.title}"
        url_desc = describe_uri(self.url)
        return f"{url_desc} of an audio recording"

    @override
    def rendered_plain(self) -> str:
        if self.title:
            return f"{self.title}: {self.url[:500]}"
        return self.url[:500]

    @override
    def rendered_html(self) -> str:
        # The |e filter escapes HTML special characters to prevent XSS attacks
        template_source = '<audio controls src="{{ url|e }}" class="msg-audio"></audio>'
        if self.title:
            template_source += "<br/><small>{{ title|e }}</small>"
        context: dict[str, str] = {"url": self.public_url or self.url}
        if self.title:
            context["title"] = self.title
        return render_jinja2_sync(
            template_source=template_source,
            template_category=TemplateCategory.HTML,
            templating_context=context,
        )

    @override
    def rendered_markdown(self, *, level: int = 1, is_pretty: bool = False) -> str:
        display_text = self.title or self.filename or self.public_url or self.url
        return f"[{display_text}]({self.public_url or self.url})"

    def rendered_held_form(self) -> dict[str, Any]:
        """The fields the file has, without its public link: what a structure holding it writes (`HeldFormRenderable`)."""
        return make_held_file_form(content=self)

    @override
    def rendered_pretty(self, *, title: str | None = None, depth: int = 0) -> "PrettyPrintable":
        require_rich_for_rendering()
        from rich.text import Text

        audio_text = Text()
        audio_text.append("Audio: ", style="bold cyan")
        if self.title:
            audio_text.append(self.title, style="bold")
            audio_text.append(" ")
        display_url = f"{self.url[:200]}…" if len(self.url) > 201 else self.url
        audio_text.append(f"({display_url})", style="dim cyan")
        if self.duration_seconds is not None:
            audio_text.append(f"\n  Duration: {self.duration_seconds:g} s", style="dim")
        if self.mime_type:
            audio_text.append(f"\n  MIME Type: {self.mime_type}", style="dim")
        if self.source_text is not None:
            audio_text.append("\n  Generated speech of: ", style="bold")
            audio_text.append(self.source_text, style="dim italic")
        return audio_text
