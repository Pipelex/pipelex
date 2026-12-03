import pytest
from pydantic import ValidationError

from pipelex.core.stuffs.transcript_content import TranscriptContent, TranscriptSegmentContent


class TestTranscriptContent:
    def test_fields_follow_the_pinned_natives(self):
        assert list(TranscriptContent.model_fields) == ["text", "segments", "language", "duration_seconds"]
        assert list(TranscriptSegmentContent.model_fields) == ["text", "speaker", "start_seconds", "end_seconds"]

    def test_segments_rebuild_the_text_exactly(self):
        transcript = TranscriptContent(
            text="Welcome aboard. Thank you.",
            segments=[
                TranscriptSegmentContent(text="Welcome aboard.", speaker="Speaker 1", start_seconds=0.0, end_seconds=1.5),
                TranscriptSegmentContent(text=" Thank you.", speaker="Speaker 2", start_seconds=1.5, end_seconds=2.0),
            ],
        )

        assert transcript.has_speakers is True
        assert transcript.rendered_plain() == "Speaker 1: Welcome aboard.\nSpeaker 2: Thank you."
        assert transcript.rendered_markdown() == "**Speaker 1:** Welcome aboard.\n\n**Speaker 2:** Thank you."

    @pytest.mark.parametrize(
        "segment_texts",
        [["Welcome aboard."], ["Welcome aboard.", "Thank you."], []],
        ids=["missing-segment", "separator-not-in-text", "no-segment"],
    )
    def test_segments_that_do_not_rebuild_the_text_are_refused(self, segment_texts: list[str]):
        with pytest.raises(ValidationError, match="concatenated in order"):
            TranscriptContent(
                text="Welcome aboard. Thank you.",
                segments=[TranscriptSegmentContent(text=segment_text) for segment_text in segment_texts],
            )

    def test_segments_are_required(self):
        with pytest.raises(ValidationError):
            TranscriptContent.model_validate({"text": "Welcome aboard."})

    @pytest.mark.parametrize(
        ("text", "nb_segments"),
        [("Welcome aboard.", 1), ("", 0)],
        ids=["unsplit-text", "silence"],
    )
    def test_make_from_text(self, text: str, nb_segments: int):
        transcript = TranscriptContent.make_from_text(text=text, language="en")

        assert len(transcript.segments) == nb_segments
        assert transcript.text == text
        assert transcript.language == "en"
        assert transcript.has_speakers is False
        assert transcript.rendered_plain() == text

    def test_a_segment_never_starts_after_it_ends(self):
        with pytest.raises(ValidationError, match="never starts after it ends"):
            TranscriptSegmentContent(text="Welcome aboard.", start_seconds=2.0, end_seconds=1.0)

    @pytest.mark.parametrize("field_name", ["start_seconds", "end_seconds"])
    def test_segment_times_are_non_negative(self, field_name: str):
        with pytest.raises(ValidationError):
            TranscriptSegmentContent.model_validate({"text": "Welcome aboard.", field_name: -0.5})

    def test_duration_is_non_negative(self):
        with pytest.raises(ValidationError):
            TranscriptContent(text="", segments=[], duration_seconds=-1.0)
