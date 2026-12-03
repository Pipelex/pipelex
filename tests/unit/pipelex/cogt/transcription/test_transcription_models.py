import pytest
from pydantic import ValidationError

from pipelex.cogt.transcription.transcription_models import TranscriptionResult
from pipelex.core.stuffs.transcript_content import TranscriptContent


class TestTranscriptionResult:
    @pytest.mark.parametrize("billed_seconds", [float("inf"), "Infinity", float("nan")])
    def test_refuses_billed_seconds_that_are_not_finite(self, billed_seconds: float | str):
        """Billed seconds that are not a finite number are refused where the worker builds its result, never at the ceiling."""
        with pytest.raises(ValidationError):
            TranscriptionResult(transcript=TranscriptContent.make_from_text(text="Hi."), billed_seconds=billed_seconds)  # pyright: ignore[reportArgumentType]
