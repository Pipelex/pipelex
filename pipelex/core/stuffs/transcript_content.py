"""The text of a recording, in segments: the `Transcript` and `TranscriptSegment` natives.

A `Transcript` has one shape for every producer, and every element beyond the words is present only when the producer
gives it (MTHDS `native-concepts.md`, "Transcripts"). `text` holds the whole transcript and `segments` is always there:
the segments' texts, concatenated in order with nothing put between them, give `text` exactly, so a producer that does
not split its text gives a single segment holding all of it, and a recording in which nothing is said gives an empty
`text` and an empty list. A producer never invents what it does not have: no speaker guessed, no time the model did not
report, no language assumed.

The content classes hold those rules as invariants, so a transcript this engine holds is always one the standard allows,
whichever producer wrote it: the concatenation, the bounds of every duration and offset, and a segment that never starts
after it ends. One departure from the concatenation is mended rather than refused, because structuring models make it
and it loses nothing: segments that miss only the whitespace `text` holds between them are given it back, so a model
answering `text="A. B."` with the segments `"A."` and `"B."` yields the segments `"A."` and `" B."`. This holds wherever
the class validates, a worker's answer included, since a worker's rebuilt class is validated into this one on the way
back.
"""

import html as html_module
from typing import TYPE_CHECKING, Self

from pydantic import Field, model_validator
from typing_extensions import override

from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.tools.misc.pretty import require_rich_for_rendering
from pipelex.tools.typing.validation_exceptions import InputFreeValueError

if TYPE_CHECKING:
    from pipelex.tools.misc.pretty import PrettyPrintable


class TranscriptSegmentContent(StuffContent):
    """A stretch of a transcript"""

    text: str = Field(description="The words of the segment")
    speaker: str | None = Field(
        default=None,
        description="Who speaks in the segment: a label such as Speaker 1, or a name, when the producer tells speakers apart",
    )
    start_seconds: float | None = Field(
        default=None,
        ge=0,
        allow_inf_nan=False,
        strict=True,
        description="When the segment starts, in seconds from the start of the recording, when the producer reports it",
    )
    end_seconds: float | None = Field(
        default=None,
        ge=0,
        allow_inf_nan=False,
        strict=True,
        description="When the segment ends, in seconds from the start of the recording, when the producer reports it",
    )

    @model_validator(mode="after")
    def _validate_ordered_times(self) -> Self:
        """A segment carrying both of its times never starts after it ends."""
        if self.start_seconds is not None and self.end_seconds is not None and self.start_seconds > self.end_seconds:
            msg = "A transcript segment never starts after it ends: its start_seconds is greater than its end_seconds."
            raise InputFreeValueError(msg)
        return self

    @property
    @override
    def short_desc(self) -> str:
        if self.speaker:
            return f"a transcript segment by {self.speaker} ({len(self.text)} chars)"
        return f"a transcript segment ({len(self.text)} chars)"

    @override
    def rendered_plain(self) -> str:
        if self.speaker:
            return f"{self.speaker}: {self.text.strip()}"
        # The whitespace a segment keeps between its words and its neighbours' is for rebuilding the text, not for a line of its own.
        return self.text.strip()

    @override
    def rendered_markdown(self, *, level: int = 1, is_pretty: bool = False) -> str:
        if self.speaker:
            return f"**{self.speaker}:** {self.text.strip()}"
        return self.text.strip()

    @override
    def rendered_html(self) -> str:
        return f"<p>{html_module.escape(self.rendered_plain())}</p>"


class TranscriptContent(StuffContent):
    """The text of a recording, in segments"""

    text: str = Field(description="The whole transcript")
    segments: list[TranscriptSegmentContent] = Field(
        description=(
            "The segments of the transcript, in the order spoken, keeping the spaces and punctuation around their words, "
            "so that their texts concatenated with nothing between them give text exactly"
        )
    )
    language: str | None = Field(
        default=None,
        description="The language spoken in the recording, as a BCP 47 language tag such as fr or en-US, when the producer reports or was given one",
    )
    duration_seconds: float | None = Field(
        default=None, ge=0, allow_inf_nan=False, strict=True, description="The length of the recording, in seconds, when the producer reports one"
    )

    @model_validator(mode="after")
    def _validate_segments_rebuild_text(self) -> Self:
        """The segments' texts, concatenated in order with nothing between them, give `text` exactly.

        Segments that miss only the whitespace `text` holds between, before or after them, as a structuring model's
        answer often does, are given that whitespace back (`_segments_with_whitespace_of_text`): `text` stays as it is
        and no segment changes beyond the whitespace around its words. Anything else is refused.
        """
        if "".join(segment.text for segment in self.segments) == self.text:
            return self
        restored_segments = self._segments_with_whitespace_of_text()
        if restored_segments is None:
            msg = (
                "A transcript's segments hold the whole of its text: their texts, concatenated in order with nothing put "
                "between them, must give the transcript's text exactly. A producer that does not split its text gives a "
                "single segment holding all of it."
            )
            raise InputFreeValueError(msg)
        self.segments = restored_segments
        return self

    def _segments_with_whitespace_of_text(self) -> list[TranscriptSegmentContent] | None:
        """The segments given the whitespace `text` holds around them, or None when more than whitespace is missing.

        The segments' texts are found in `text` in order, each one where the previous one ends or after whitespace
        only. The whitespace before a segment goes at its start, the way speech-to-text engines lead a segment with
        its space, and the whitespace after the last segment goes at the end of that segment. A transcript without
        segments has nothing to receive whitespace, so it is never restored.
        """
        if not self.segments:
            return None
        restored_segments: list[TranscriptSegmentContent] = []
        position = 0
        # Where the whitespace that starts at `position` ends: a segment starts there at the latest.
        whitespace_end = 0
        for segment in self.segments:
            whitespace_end = max(whitespace_end, position)
            while whitespace_end < len(self.text) and self.text[whitespace_end].isspace():
                whitespace_end += 1
            segment_start = self.text.find(segment.text, position, whitespace_end + len(segment.text))
            if segment_start < 0:
                return None
            gap = self.text[position:segment_start]
            restored_segments.append(segment.model_copy(update={"text": gap + segment.text}) if gap else segment)
            position = segment_start + len(segment.text)
        trailing = self.text[position:]
        if trailing:
            if not trailing.isspace():
                return None
            last_segment = restored_segments[-1]
            restored_segments[-1] = last_segment.model_copy(update={"text": last_segment.text + trailing})
        return restored_segments

    @classmethod
    def make_from_text(cls, *, text: str, language: str | None = None, duration_seconds: float | None = None) -> Self:
        """A transcript whose producer does not split its text: a single segment holding all of it, or none for an empty text."""
        segments = [TranscriptSegmentContent(text=text)] if text else []
        return cls(text=text, segments=segments, language=language, duration_seconds=duration_seconds)

    @property
    def has_speakers(self) -> bool:
        """Whether some segment names who speaks in it."""
        return any(segment.speaker is not None for segment in self.segments)

    @property
    @override
    def short_desc(self) -> str:
        nb_segments = len(self.segments)
        return f"a transcript ({len(self.text)} chars, {nb_segments} segment{'s' if nb_segments != 1 else ''})"

    @override
    def rendered_plain(self) -> str:
        if not self.has_speakers:
            return self.text
        return "\n".join(segment.rendered_plain() for segment in self.segments)

    @override
    def rendered_markdown(self, *, level: int = 1, is_pretty: bool = False) -> str:
        if not self.has_speakers:
            return self.text
        return "\n\n".join(segment.rendered_markdown(level=level, is_pretty=is_pretty) for segment in self.segments)

    @override
    def rendered_html(self) -> str:
        if not self.has_speakers:
            return f"<p>{html_module.escape(self.text)}</p>"
        return "".join(segment.rendered_html() for segment in self.segments)

    @override
    def rendered_pretty(self, *, title: str | None = None, depth: int = 0) -> "PrettyPrintable":
        require_rich_for_rendering()
        from rich.text import Text

        transcript_text = Text()
        transcript_text.append("Transcript", style="bold cyan")
        details: list[str] = []
        if self.language:
            details.append(self.language)
        if self.duration_seconds is not None:
            details.append(f"{self.duration_seconds:g} s")
        if details:
            transcript_text.append(f" ({', '.join(details)})", style="dim")
        transcript_text.append(":\n", style="bold cyan")
        if not self.has_speakers:
            transcript_text.append(self.text)
            return transcript_text
        for index_segment, segment in enumerate(self.segments):
            if index_segment > 0:
                transcript_text.append("\n")
            if segment.speaker:
                transcript_text.append(f"{segment.speaker}: ", style="bold")
            transcript_text.append(segment.text.strip())
        return transcript_text
