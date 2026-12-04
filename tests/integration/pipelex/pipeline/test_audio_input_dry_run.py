import base64
import io
import wave
from uuid import uuid4

import pytest

from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.transcript_content import TranscriptContent
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.runtime_hub import get_storage_provider
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tools.storage.storage_provider_abstract import PIPELEX_STORAGE_SCHEME

_READ_SCOPE = "test_audio_inputs"

_MTHDS = """
domain      = "harbour_minutes"
description = "Write the minutes of the harbour board's meetings"
main_pipe   = "write_minutes"

[pipe.write_minutes]
type        = "PipeLLM"
description = "Write the minutes of a meeting from its transcript"
inputs      = { recording = "Audio", transcript = "Transcript" }
output      = "Text"
prompt      = "Write the minutes of the meeting titled $recording.title from its transcript: $transcript"
"""


def _silent_wav_bytes() -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(8000)
        wav_file.writeframes(b"\x00\x00" * 800)
    return buffer.getvalue()


@pytest.mark.asyncio(loop_scope="class")
class TestAudioInputDryRun:
    async def test_a_dry_run_relocates_its_audio_input_to_storage(self) -> None:
        wav_bytes = _silent_wav_bytes()
        storage_scope = f"{_READ_SCOPE}/mt_harbour_minutes/run_{uuid4().hex}"
        protocol = PipelexMTHDSProtocol(storage_scope=storage_scope, read_scope=_READ_SCOPE, pipe_run_mode=PipeRunMode.DRY)

        result = await protocol.execute(
            pipe_code="write_minutes",
            mthds_contents=[_MTHDS],
            inputs={
                "recording": {"url": f"data:audio/x-wav;base64,{base64.b64encode(wav_bytes).decode()}", "title": "Board meeting"},
                "transcript": {
                    "concept": "native.Transcript",
                    "content": {"text": "Welcome aboard.", "segments": [{"text": "Welcome aboard.", "speaker": "Speaker 1"}]},
                },
            },
        )

        working_memory = result.pipe_output.working_memory
        recording = working_memory.get_stuff_as_audio(name="recording")
        assert isinstance(recording, AudioContent)
        assert recording.url.startswith(f"{PIPELEX_STORAGE_SCHEME}{storage_scope}/")
        assert recording.mime_type == "audio/wav"
        assert recording.title == "Board meeting"
        assert await get_storage_provider().load(recording.url) == wav_bytes
        transcript = working_memory.get_stuff_as_transcript(name="transcript")
        assert isinstance(transcript, TranscriptContent)
        assert transcript.segments[0].speaker == "Speaker 1"
        assert result.pipe_output.main_stuff_as_str
