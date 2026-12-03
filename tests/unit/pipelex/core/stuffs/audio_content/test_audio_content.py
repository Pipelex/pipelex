from pathlib import Path

import pytest
from pydantic import ValidationError

from pipelex.core.stuffs.audio_content import AudioContent


class TestAudioContent:
    def test_fields_follow_the_pinned_native(self):
        assert list(AudioContent.model_fields) == ["url", "public_url", "mime_type", "filename", "title", "duration_seconds", "source_text"]

    def test_source_text_marks_generated_speech(self):
        recording = AudioContent(url="pipelex-storage://scope/assets/meeting.wav")
        speech = AudioContent(url="pipelex-storage://scope/assets/speech.mp3", source_text="Hello harbour")

        assert recording.is_generated_speech is False
        assert speech.is_generated_speech is True

    def test_filename_is_read_from_a_local_path(self, tmp_path: Path):
        assert AudioContent(url=str(tmp_path / "recordings" / "meeting.wav")).filename == "meeting.wav"

    @pytest.mark.parametrize("duration_seconds", [-1.0, "12", float("inf"), float("nan")])
    def test_duration_is_a_non_negative_number(self, duration_seconds: object):
        with pytest.raises(ValidationError):
            AudioContent.model_validate({"url": "https://example.com/meeting.wav", "duration_seconds": duration_seconds})

    def test_renders(self):
        audio = AudioContent(url="https://example.com/meeting.wav", title="Board <meeting>", duration_seconds=12.5)

        assert audio.rendered_plain() == "Board <meeting>: https://example.com/meeting.wav"
        assert audio.rendered_markdown() == "[Board <meeting>](https://example.com/meeting.wav)"
        html = audio.rendered_html()
        assert '<audio controls src="https://example.com/meeting.wav"' in html
        assert "Board &lt;meeting&gt;" in html
        assert audio.short_desc == "audio: Board <meeting>"
