import base64
import io
import wave
from typing import cast, get_args

from pipelex.cogt.content_generation.dry_mock import build_mock_object
from pipelex.cogt.content_generation.dry_run_factory import MOCK_AUDIO_DATA_URL, MOCK_AUDIO_DURATION_SECONDS, DryRunFactory
from pipelex.cogt.content_generation.schema_to_model_factory import SchemaToModelFactory
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.transcript_content import TranscriptContent, TranscriptSegmentContent
from tests.helpers.mock_scopes import separate_mock_scopes


class Meeting(StructuredContent):
    recording: AudioContent
    transcript: TranscriptContent


class TestDryRunFactoryRecordings:
    def test_a_mocked_audio_is_a_silent_wav_recording(self) -> None:
        audio = DryRunFactory.make_dry_run_factory(AudioContent).build()

        assert audio.url == MOCK_AUDIO_DATA_URL
        assert audio.mime_type == "audio/wav"
        assert audio.duration_seconds == MOCK_AUDIO_DURATION_SECONDS
        assert audio.source_text is None
        wav_bytes = base64.b64decode(MOCK_AUDIO_DATA_URL.split(",", 1)[1])
        with wave.open(io.BytesIO(wav_bytes), "rb") as wav_file:
            assert wav_file.getnframes() / wav_file.getframerate() == MOCK_AUDIO_DURATION_SECONDS

    def test_a_mocked_transcript_holds_its_invariants(self) -> None:
        for _ in separate_mock_scopes(count=5):
            transcript = DryRunFactory.make_dry_run_factory(TranscriptContent).build()
            TranscriptContent.model_validate(transcript.model_dump())
            assert "".join(segment.text for segment in transcript.segments) == transcript.text
            for segment in transcript.segments:
                if segment.start_seconds is not None and segment.end_seconds is not None:
                    assert segment.start_seconds <= segment.end_seconds

    def test_a_transcript_mocked_without_validation_holds_segment_objects(self) -> None:
        # A dry run's mock input is assembled by `model_construct`, which validates nothing: the segments must already be
        # segment objects, or reading the transcript (its speakers, its rendering) fails on a mapping.
        transcript = DryRunFactory.make_dry_run_factory(TranscriptContent).build(factory_use_construct=True)

        assert transcript.segments
        assert all(isinstance(segment, TranscriptSegmentContent) for segment in transcript.segments)
        assert "".join(segment.text for segment in transcript.segments) == transcript.text
        assert not transcript.has_speakers
        assert transcript.rendered_plain() == transcript.text

    def test_nested_recordings_are_mocked_the_same_way(self) -> None:
        meeting = DryRunFactory.make_dry_run_factory(Meeting).build()

        assert meeting.recording.url == MOCK_AUDIO_DATA_URL
        assert "".join(segment.text for segment in meeting.transcript.segments) == meeting.transcript.text

    def test_a_transcript_rebuilt_from_its_json_schema_is_mocked_too(self) -> None:
        # A worker without the class in hand rebuilds it, segment class included, from the output's JSON schema.
        rebuilt_class = SchemaToModelFactory.make_from_json_schema(schema=TranscriptContent.model_json_schema(), class_name="TranscriptContent")

        transcript = build_mock_object(rebuilt_class)

        TranscriptContent.model_validate(transcript.model_dump())
        # Its segments are objects of its own rebuilt segment class, whether or not the build validates them.
        (segment_class,) = get_args(rebuilt_class.model_fields["segments"].annotation)
        assert segment_class is not TranscriptSegmentContent
        constructed = DryRunFactory.make_dry_run_factory(rebuilt_class).build(factory_use_construct=True)
        for mocked in (transcript, constructed):
            segments = cast("list[object]", vars(mocked)["segments"])
            assert segments
            assert all(isinstance(segment, segment_class) for segment in segments)
