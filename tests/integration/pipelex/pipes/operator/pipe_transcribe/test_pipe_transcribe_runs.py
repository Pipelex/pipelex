import base64
import io
import wave
from typing import Any
from uuid import uuid4

import pytest
from mthds.protocol.problem.registry import CoreCode
from pytest_mock import MockerFixture

from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.core.stuffs.text_content import TextContent
from pipelex.core.stuffs.transcript_content import TranscriptContent
from pipelex.errors.problem import ProblemView
from pipelex.pipeline.dry_run_pipeline import dry_run_pipeline
from pipelex.pipeline.exceptions import PipelineExecutionError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.runtime_hub import get_model_deck
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tools.storage.storage_provider_abstract import PIPELEX_STORAGE_SCHEME
from tests.integration.pipelex.fixtures.audio_fixtures import TRANSCRIPTION_MODEL, StubAudioPlugin


def _bundle(*, model: str, output: str = "Transcript", extra: str = "") -> str:
    return f"""
domain      = "harbour_calls"
description = "Transcribe the harbour master's calls"
main_pipe   = "transcribe_call"

[pipe.transcribe_call]
type        = "PipeTranscribe"
description = "Transcribe a call"
inputs      = {{ call = "Audio" }}
output      = "{output}"
model       = "{model}"
{extra}
"""


def _wav_data_url() -> str:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(8000)
        wav_file.writeframes(b"\x00\x00" * 800)
    return f"data:audio/wav;base64,{base64.b64encode(buffer.getvalue()).decode()}"


def _flac_data_url() -> str:
    # A FLAC stream's marker and its STREAMINFO block header, enough for the recording's type to be read as FLAC.
    flac_bytes = b"fLaC" + b"\x80\x00\x00\x22" + b"\x00" * 34
    return f"data:audio/flac;base64,{base64.b64encode(flac_bytes).decode()}"


async def _run(*, bundle: str, run_mode: PipeRunMode, call: dict[str, Any], read_scope: str | None = None) -> Any:
    protocol: PipelexMTHDSProtocol
    if read_scope is None:
        protocol = PipelexMTHDSProtocol(pipe_run_mode=run_mode)
    else:
        storage_scope = f"{read_scope}/mt_harbour_calls/run_{uuid4().hex}"
        protocol = PipelexMTHDSProtocol(pipe_run_mode=run_mode, storage_scope=storage_scope, read_scope=read_scope)
    return await protocol.execute(pipe_code="transcribe_call", mthds_contents=[bundle], inputs={"call": call})


@pytest.mark.asyncio(loop_scope="class")
class TestPipeTranscribeRuns:
    @pytest.mark.parametrize(
        ("output", "extra", "expected_class"),
        [
            ("Transcript", 'language = "fr"\nspeakers = true', TranscriptContent),
            ("Text", 'vocabulary = ["Saint-Malo"]', TextContent),
        ],
        ids=["transcript", "text"],
    )
    async def test_a_dry_run_needs_no_model_hooked_up(self, output: str, extra: str, expected_class: type) -> None:
        """The deck's preset names a model no backend of this boot serves, and the dry run mocks its transcript."""
        result = await _run(
            bundle=_bundle(model="$transcribe-speakers", output=output, extra=extra), run_mode=PipeRunMode.DRY, call={"url": _wav_data_url()}
        )

        content = result.pipe_output.main_stuff.content
        assert type(content) is expected_class
        if isinstance(content, TranscriptContent):
            assert content.language == "fr"
            assert [segment.speaker for segment in content.segments] == ["Speaker 1"]
        else:
            assert isinstance(content, TextContent)
            assert content.text == "DRY RUN: transcript"

    async def test_a_live_run_transcribes_through_the_plugin_s_model(self, stub_audio_plugin: StubAudioPlugin) -> None:
        """The plugin's worker hears the recording with the step's asks, and the transcript keeps its speakers."""
        result = await _run(
            bundle=_bundle(model=TRANSCRIPTION_MODEL, extra='language = "en"\nvocabulary = ["Bonjour"]\nspeakers = true'),
            run_mode=PipeRunMode.LIVE,
            call={"url": _wav_data_url()},
        )

        transcript = result.pipe_output.main_stuff.content
        assert isinstance(transcript, TranscriptContent)
        assert transcript.text == "Hello. Bonjour."
        assert [segment.speaker for segment in transcript.segments] == ["Speaker 1", "Speaker 2"]
        (job,) = stub_audio_plugin.transcription_jobs
        assert (job.job_params.language, job.job_params.vocabulary, job.job_params.speakers) == ("en", ["Bonjour"], True)

    async def test_a_live_run_to_text_keeps_the_words_alone(self, stub_audio_plugin: StubAudioPlugin) -> None:
        result = await _run(bundle=_bundle(model=TRANSCRIPTION_MODEL, output="Text"), run_mode=PipeRunMode.LIVE, call={"url": _wav_data_url()})

        text = result.pipe_output.main_stuff.content
        assert isinstance(text, TextContent)
        assert text.text == "Hello. Bonjour."
        assert len(stub_audio_plugin.transcription_jobs) == 1

    @pytest.mark.parametrize(
        ("call", "expected_params"),
        [
            ({"url": _flac_data_url()}, {"input": "call", "format": "flac", "model": TRANSCRIPTION_MODEL}),
            ({"url": _wav_data_url(), "duration_seconds": 4200.5}, {"input": "call", "size": 4201, "limit": 3600, "unit": "seconds"}),
        ],
        ids=["format", "too-long"],
    )
    @pytest.mark.parametrize("run_mode", [PipeRunMode.LIVE, PipeRunMode.DRY])
    async def test_a_recording_the_model_cannot_take_is_refused_before_the_call(
        self, stub_audio_plugin: StubAudioPlugin, call: dict[str, Any], expected_params: dict[str, Any], run_mode: PipeRunMode
    ) -> None:
        """A format the model does not read and a recording longer than it takes are refused before it is called, dry or live."""
        with pytest.raises(PipelineExecutionError) as raised:
            await _run(bundle=_bundle(model=TRANSCRIPTION_MODEL), run_mode=run_mode, call=call)

        problem = raised.value.to_problem(view=ProblemView.CALLER)
        expected_code = CoreCode.INPUT_FILE_TYPE_UNSUPPORTED if "format" in expected_params else CoreCode.INPUT_TOO_LARGE
        assert problem.code == expected_code
        assert problem.params is not None
        assert problem.params.as_wire() == expected_params
        assert stub_audio_plugin.transcription_jobs == []
        assert stub_audio_plugin.reported_jobs == []

    @pytest.mark.parametrize("run_mode", [PipeRunMode.LIVE, PipeRunMode.DRY])
    async def test_a_run_with_a_read_scope_reads_its_own_relocated_recording(self, stub_audio_plugin: StubAudioPlugin, run_mode: PipeRunMode) -> None:
        """The recording moved to the run's storage is read by its own key, whatever link the storage provider signed for it."""
        result = await _run(
            bundle=_bundle(model=TRANSCRIPTION_MODEL), run_mode=run_mode, call={"url": _wav_data_url()}, read_scope="test_transcribe_reads"
        )

        transcript = result.pipe_output.main_stuff.content
        assert isinstance(transcript, TranscriptContent)
        if run_mode.is_dry:
            assert stub_audio_plugin.transcription_jobs == []
        else:
            (job,) = stub_audio_plugin.transcription_jobs
            assert job.audio.url.startswith(f"{PIPELEX_STORAGE_SCHEME}test_transcribe_reads/mt_harbour_calls/")
            assert transcript.text == "Hello. Bonjour."

    async def test_a_dry_run_s_mock_recording_is_not_held_to_the_model_s_formats(
        self, stub_audio_plugin: StubAudioPlugin, mocker: MockerFixture
    ) -> None:
        """The dry run's mock recording is a WAV whatever the model reads, so a model that reads no WAV still validates."""
        served_spec = get_model_deck().get_required_inference_model(model_handle=TRANSCRIPTION_MODEL, model_type=ModelType.TRANSCRIPTION)
        mp3_only_spec = served_spec.model_copy(update={"inputs": ["audio", "mp3"]})
        mocker.patch("pipelex.kernel.transcription_ops.served_transcription_model", return_value=mp3_only_spec)

        pipe_ref = (await dry_run_pipeline(mthds_contents=[_bundle(model=TRANSCRIPTION_MODEL)])).pipe_ref

        assert pipe_ref.endswith("transcribe_call")
        assert stub_audio_plugin.transcription_jobs == []
