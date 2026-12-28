import time

import pytest
from pydantic import ValidationError

from pipelex.cogt.content_generation.object_revalidation import revalidate_leaf_object
from pipelex.cogt.content_generation.schema_to_model_factory import SchemaToModelFactory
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

    def test_a_segment_without_speaker_renders_as_one_line_among_named_ones(self):
        """The whitespace a segment keeps for rebuilding the text never indents its line or adds blank ones."""
        transcript = TranscriptContent(
            text="Hello there.\n\n  Thank you. Bye.",
            segments=[
                TranscriptSegmentContent(text="Hello there.", speaker="Alice"),
                TranscriptSegmentContent(text="\n\n  Thank you."),
                TranscriptSegmentContent(text=" Bye.", speaker="Bob"),
            ],
        )

        assert transcript.rendered_plain() == "Alice: Hello there.\nThank you.\nBob: Bye."
        assert transcript.rendered_markdown() == "**Alice:** Hello there.\n\nThank you.\n\n**Bob:** Bye."

    @pytest.mark.parametrize(
        ("text", "segment_texts", "expected_segment_texts"),
        [
            ("Welcome aboard. Thank you.", ["Welcome aboard.", "Thank you."], ["Welcome aboard.", " Thank you."]),
            ("Welcome aboard.\n\n  Thank you.", ["Welcome aboard.", " Thank you."], ["Welcome aboard.", "\n\n  Thank you."]),
            (" Welcome aboard. Thank you. ", ["Welcome aboard.", "Thank you."], [" Welcome aboard.", " Thank you. "]),
            ("A. B. C.", ["A.", "B. ", "C."], ["A.", " B. ", "C."]),
        ],
        ids=["space-between", "line-breaks-between", "around-the-text", "some-spaces-kept"],
    )
    def test_segments_missing_only_whitespace_get_it_back(self, text: str, segment_texts: list[str], expected_segment_texts: list[str]):
        """A structuring model's segments that drop the whitespace between them are mended from the text, their other fields kept."""
        transcript = TranscriptContent.model_validate(
            {
                "text": text,
                "segments": [
                    {"text": segment_text, "speaker": f"Speaker {index_segment + 1}", "start_seconds": float(index_segment)}
                    for index_segment, segment_text in enumerate(segment_texts)
                ],
            }
        )

        assert transcript.text == text
        assert [segment.text for segment in transcript.segments] == expected_segment_texts
        assert "".join(segment.text for segment in transcript.segments) == text
        assert [segment.speaker for segment in transcript.segments] == [f"Speaker {index + 1}" for index in range(len(segment_texts))]
        assert [segment.start_seconds for segment in transcript.segments] == [float(index) for index in range(len(segment_texts))]

    def test_a_worker_answer_missing_whitespace_is_mended_on_the_way_back(self):
        """A worker's rebuilt class holds no validator, so the mending happens when its answer is validated into the native class."""
        rebuilt_class = SchemaToModelFactory.make_from_json_schema(TranscriptContent.model_json_schema(), class_name="TranscriptContent")
        worker_answer = rebuilt_class.model_validate(
            {"text": "Welcome aboard. Thank you.", "segments": [{"text": "Welcome aboard."}, {"text": "Thank you."}]}
        )

        transcript = revalidate_leaf_object(worker_answer, object_class=TranscriptContent, is_mock_built=False, dump_mode="json")

        assert isinstance(transcript, TranscriptContent)
        assert [segment.text for segment in transcript.segments] == ["Welcome aboard.", " Thank you."]

    @pytest.mark.parametrize(
        "segment_texts",
        [
            ["Welcome aboard."],
            ["Welcome aboard.", "Thank you!"],
            ["Welcome aboard.", "Thank you.", "Bye."],
            ["Welcome aboard.", "  Thank you."],
            ["Welcome aboard.", "Thank", "you"],
            ["Thank you.", "Welcome aboard."],
            [],
        ],
        ids=["missing-segment", "words-differ", "extra-segment", "whitespace-not-in-text", "punctuation-missing", "out-of-order", "no-segment"],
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
    @pytest.mark.parametrize("seconds", [-0.5, float("inf")])
    def test_segment_times_are_finite_and_non_negative(self, field_name: str, seconds: float):
        with pytest.raises(ValidationError):
            TranscriptSegmentContent.model_validate({"text": "Welcome aboard.", field_name: seconds})

    @pytest.mark.parametrize("duration_seconds", [-1.0, float("inf")])
    def test_duration_is_finite_and_non_negative(self, duration_seconds: float):
        with pytest.raises(ValidationError):
            TranscriptContent(text="", segments=[], duration_seconds=duration_seconds)

    def test_a_long_run_of_whitespace_is_given_back_in_time_proportional_to_its_length(self):
        gap = " " * 2_000_000
        started = time.perf_counter()
        transcript = TranscriptContent(
            text=f"Welcome aboard.{gap}Thank you.",
            segments=[TranscriptSegmentContent(text="Welcome aboard."), TranscriptSegmentContent(text="Thank you.")],
        )
        assert time.perf_counter() - started < 3
        assert transcript.segments[1].text == f"{gap}Thank you."
