import hashlib
import math

import pytest
from mthds.protocol.problem.registry import CoreCode

from pipelex.cogt.content_generation.assignment_models import SpeechGenAssignment, TranscriptionAssignment
from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.cogt.content_generation.content_generator_protocol import ContentGeneratorProtocol
from pipelex.cogt.content_generation.dry_run_factory import DryRunFactory
from pipelex.cogt.exceptions import SpeechGenJobFailureError, TranscriptionJobFailureError, TranscriptionSpeakerMissingError
from pipelex.cogt.speech_gen.speech_gen_job import SpeechGenJobParams
from pipelex.cogt.speech_gen.speech_gen_models import SpeechOutputFormat
from pipelex.cogt.speech_gen.speech_gen_setting import SpeechGenSetting
from pipelex.cogt.transcription.transcription_job import TranscriptionJobParams
from pipelex.cogt.transcription.transcription_setting import TranscriptionSetting
from pipelex.cogt.usage.cost_registry import CostRegistry
from pipelex.cogt.usage.pricing_unit import PricingUnit
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.transcript_content import TranscriptContent, TranscriptSegmentContent
from pipelex.system.job_metadata import JobMetadata, RunMetadata
from pipelex.system.pipe_run_mode import PipeRunMode
from tests.integration.pipelex.fixtures.audio_fixtures import SPEECH_GEN_MODEL, TRANSCRIPTION_MODEL, StubAudioPlugin


def _job_metadata() -> JobMetadata:
    return JobMetadata(run_metadata=RunMetadata(storage_scope="test/audio", read_scope=None, user_id="u", pipeline_run_id="run_audio_families"))


def _recording() -> AudioContent:
    mock_url = DryRunFactory.generate_mock_audio_url()
    return AudioContent(url=mock_url, mime_type="audio/wav", duration_seconds=61.2)


@pytest.mark.asyncio(loop_scope="class")
class TestAudioInferenceFamilies:
    async def test_a_plugin_transcription_model_answers_a_live_call(
        self, content_generator: ContentGeneratorProtocol, stub_audio_plugin: StubAudioPlugin
    ):
        """A live transcription reaches the plugin's worker, and the transcript comes back completed from the step and the recording."""
        assignment = TranscriptionAssignment(
            job_metadata=_job_metadata(),
            cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE),
            audio=_recording(),
            job_params=TranscriptionJobParams(language="en", vocabulary=["Bonjour"], speakers=True),
            transcription_setting=TranscriptionSetting(model=TRANSCRIPTION_MODEL),
        )

        transcript = await content_generator.make_transcript(assignment)

        assert transcript.text == "Hello. Bonjour."
        assert [segment.speaker for segment in transcript.segments] == ["Speaker 1", "Speaker 2"]
        assert transcript.language == "en"
        assert transcript.duration_seconds == 61.2
        assert len(stub_audio_plugin.transcription_jobs) == 1
        assert stub_audio_plugin.transcription_jobs[0].job_params.vocabulary == ["Bonjour"]

    async def test_a_transcript_missing_a_speaker_fails_when_the_step_asks_for_speakers(
        self, content_generator: ContentGeneratorProtocol, stub_audio_plugin: StubAudioPlugin
    ):
        """A speaker is never invented: the call fails on the first segment without one, and its seconds are still priced."""
        stub_audio_plugin.transcript = TranscriptContent.make_from_text(text="Nobody is named here.")
        assignment = TranscriptionAssignment(
            job_metadata=_job_metadata(),
            cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE),
            audio=_recording(),
            job_params=TranscriptionJobParams(speakers=True),
            transcription_setting=TranscriptionSetting(model=TRANSCRIPTION_MODEL),
        )

        with pytest.raises(TranscriptionSpeakerMissingError) as exc_info:
            await content_generator.make_transcript(assignment)

        assert exc_info.value.segment_index == 0
        assert exc_info.value.problem_params()["model"] == TRANSCRIPTION_MODEL
        usages = stub_audio_plugin.reported_usages()
        assert len(usages) == 1
        assert usages[0].pricing_unit == PricingUnit.SECOND

    async def test_a_blank_speaker_counts_as_none_when_the_step_asks_for_speakers(
        self, content_generator: ContentGeneratorProtocol, stub_audio_plugin: StubAudioPlugin
    ):
        """A segment whose speaker label is blank names no speaker, so the call fails on it as on a missing one."""
        stub_audio_plugin.transcript = TranscriptContent(
            text="Hello. Bonjour.",
            segments=[
                TranscriptSegmentContent(text="Hello.", speaker="Speaker 1"),
                TranscriptSegmentContent(text=" Bonjour.", speaker="  "),
            ],
        )
        assignment = TranscriptionAssignment(
            job_metadata=_job_metadata(),
            cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE),
            audio=_recording(),
            job_params=TranscriptionJobParams(speakers=True),
            transcription_setting=TranscriptionSetting(model=TRANSCRIPTION_MODEL),
        )

        with pytest.raises(TranscriptionSpeakerMissingError) as exc_info:
            await content_generator.make_transcript(assignment)

        assert exc_info.value.segment_index == 1

    @pytest.mark.parametrize(
        ("error_code", "expected_input"),
        [
            (CoreCode.INPUT_REFERENCE_NOT_FOUND, "recording"),
            (CoreCode.INPUT_FILE_UNREADABLE, "recording"),
            (CoreCode.PROVIDER_FAILED, None),
        ],
    )
    async def test_an_input_code_the_provider_answers_names_the_recording_input(
        self,
        content_generator: ContentGeneratorProtocol,
        stub_audio_plugin: StubAudioPlugin,
        error_code: CoreCode,
        expected_input: str | None,
    ):
        """A provider's refusal classified with an input code names the step's recording input, which its plugin cannot know."""
        stub_audio_plugin.transcription_error = TranscriptionJobFailureError("The gateway refused the recording's address.").with_error_code(
            error_code
        )
        assignment = TranscriptionAssignment(
            job_metadata=_job_metadata(),
            cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE),
            audio=_recording(),
            job_params=TranscriptionJobParams(),
            transcription_setting=TranscriptionSetting(model=TRANSCRIPTION_MODEL),
            audio_input_name="recording",
        )

        with pytest.raises(TranscriptionJobFailureError) as exc_info:
            await content_generator.make_transcript(assignment)

        assert exc_info.value.resolve_error_code() == error_code
        assert exc_info.value.caller_params().get("input") == expected_input

    async def test_a_transcript_that_does_not_hold_together_fails_as_an_invalid_answer(
        self, content_generator: ContentGeneratorProtocol, stub_audio_plugin: StubAudioPlugin
    ):
        """A transcript the hook cannot build from the answer fails as provider.response_invalid, naming the model."""
        stub_audio_plugin.answer_holds_together = False
        assignment = TranscriptionAssignment(
            job_metadata=_job_metadata(),
            cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE),
            audio=_recording(),
            job_params=TranscriptionJobParams(),
            transcription_setting=TranscriptionSetting(model=TRANSCRIPTION_MODEL),
        )

        with pytest.raises(TranscriptionJobFailureError) as exc_info:
            await content_generator.make_transcript(assignment)

        assert exc_info.value.resolve_error_code() == CoreCode.PROVIDER_RESPONSE_INVALID
        assert exc_info.value.model_handle == TRANSCRIPTION_MODEL
        assert len(stub_audio_plugin.reported_jobs) == 1

    async def test_float_noise_in_the_billed_seconds_is_not_billed_as_a_second(
        self, content_generator: ContentGeneratorProtocol, stub_audio_plugin: StubAudioPlugin
    ):
        """Seconds summed in floats, 0.1 + 0.2 + 2.7, are billed as the 3 seconds they are, not 4."""
        stub_audio_plugin.billed_seconds = 0.1 + 0.2 + 2.7
        await content_generator.make_transcript(
            TranscriptionAssignment(
                job_metadata=_job_metadata(),
                cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE),
                audio=_recording(),
                job_params=TranscriptionJobParams(),
                transcription_setting=TranscriptionSetting(model=TRANSCRIPTION_MODEL),
            )
        )

        summary = CostRegistry.build_cost_summary(stub_audio_plugin.reported_usages())
        assert summary is not None
        assert math.isclose(summary["total_cost"], 3 * 0.0001)

    async def test_speech_the_hook_cannot_build_fails_as_an_invalid_answer(
        self, content_generator: ContentGeneratorProtocol, stub_audio_plugin: StubAudioPlugin
    ):
        """An answer holding no audio fails as provider.response_invalid, naming the model, rather than as an unexpected error."""
        stub_audio_plugin.speech_bytes = b""
        assignment = SpeechGenAssignment(
            job_metadata=_job_metadata(),
            cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE),
            text="Hello there.",
            job_params=SpeechGenJobParams(),
            speech_gen_setting=SpeechGenSetting(model=SPEECH_GEN_MODEL),
        )

        with pytest.raises(SpeechGenJobFailureError) as exc_info:
            await content_generator.make_speech_audio(assignment)

        assert exc_info.value.resolve_error_code() == CoreCode.PROVIDER_RESPONSE_INVALID
        assert exc_info.value.model_handle == SPEECH_GEN_MODEL

    async def test_a_plugin_speech_model_answers_a_live_call(self, content_generator: ContentGeneratorProtocol, stub_audio_plugin: StubAudioPlugin):
        """A live speech generation reaches the plugin's worker, and its audio comes back stored, carrying the text it speaks."""
        assignment = SpeechGenAssignment(
            job_metadata=_job_metadata(),
            cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE),
            text="Hello there.",
            job_params=SpeechGenJobParams(voice="en-US-AvaNeural", speed=1.25, output_format=SpeechOutputFormat.WAV),
            speech_gen_setting=SpeechGenSetting(model=SPEECH_GEN_MODEL),
        )

        audio = await content_generator.make_speech_audio(assignment)

        assert audio.mime_type == "audio/wav"
        assert audio.source_text == "Hello there."
        assert audio.duration_seconds == 1.5
        assert audio.url.endswith(".wav")
        assert stub_audio_plugin.speech_gen_jobs[0].job_params.voice == "en-US-AvaNeural"
        assert stub_audio_plugin.speech_gen_jobs[0].job_params.speed == 1.25
        assert audio.url.startswith("pipelex-storage://test/audio/generated/")

    async def test_speech_converted_after_it_is_spoken_is_kept_outside_the_run_s_generated_files(
        self, content_generator: ContentGeneratorProtocol, stub_audio_plugin: StubAudioPlugin
    ):
        """The model's speech that the step delivers converted is a derived object, not one of the run's generated files."""
        assignment = SpeechGenAssignment(
            job_metadata=_job_metadata(),
            cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE),
            text="Hello there.",
            job_params=SpeechGenJobParams(output_format=SpeechOutputFormat.WAV),
            speech_gen_setting=SpeechGenSetting(model=SPEECH_GEN_MODEL),
            delivered_format=SpeechOutputFormat.MP3,
        )

        audio = await content_generator.make_speech_audio(assignment)

        assert audio.url == f"pipelex-storage://test/audio/{hashlib.sha256(stub_audio_plugin.speech_bytes).hexdigest()}--speech.wav"
        assert audio.source_text == "Hello there."

    async def test_the_cost_report_prices_the_seconds_heard_and_the_characters_spoken(
        self, content_generator: ContentGeneratorProtocol, stub_audio_plugin: StubAudioPlugin
    ):
        """One live call of each family, priced by the plugin's rates: 62 seconds, the 61.2 billed rounded up, and 12 characters."""
        await content_generator.make_transcript(
            TranscriptionAssignment(
                job_metadata=_job_metadata(),
                cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE),
                audio=_recording(),
                job_params=TranscriptionJobParams(),
                transcription_setting=TranscriptionSetting(model=TRANSCRIPTION_MODEL),
            )
        )
        await content_generator.make_speech_audio(
            SpeechGenAssignment(
                job_metadata=_job_metadata(),
                cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE),
                text="Hello there.",
                job_params=SpeechGenJobParams(),
                speech_gen_setting=SpeechGenSetting(model=SPEECH_GEN_MODEL),
            )
        )

        usages = stub_audio_plugin.reported_usages()
        assert [usage.pricing_unit for usage in usages] == [PricingUnit.SECOND, PricingUnit.CHARACTER]
        summary = CostRegistry.build_cost_summary(usages)
        assert summary is not None
        costs_by_model: dict[tuple[str, str], float] = {(row["model_type"], row["model"]): row["cost"] for row in summary["by_model"]}
        assert set(costs_by_model) == {("transcription", TRANSCRIPTION_MODEL), ("speech_gen", SPEECH_GEN_MODEL)}
        assert math.isclose(costs_by_model["transcription", TRANSCRIPTION_MODEL], 62 * 0.0001)
        assert math.isclose(costs_by_model["speech_gen", SPEECH_GEN_MODEL], 12 * 0.000016)
        assert math.isclose(summary["total_cost"], 62 * 0.0001 + 12 * 0.000016)

    async def test_a_dry_run_reaches_no_worker(self, content_generator: ContentGeneratorProtocol, stub_audio_plugin: StubAudioPlugin):
        """A dry run mocks both families: a transcript completed from the step, and silence speaking the text, with no call."""
        transcript = await content_generator.make_transcript(
            TranscriptionAssignment(
                job_metadata=_job_metadata(),
                cogt_run_params=CogtRunParams(run_mode=PipeRunMode.DRY),
                audio=_recording(),
                job_params=TranscriptionJobParams(language="fr", speakers=True),
                transcription_setting=TranscriptionSetting(model=TRANSCRIPTION_MODEL),
            )
        )
        audio = await content_generator.make_speech_audio(
            SpeechGenAssignment(
                job_metadata=_job_metadata(),
                cogt_run_params=CogtRunParams(run_mode=PipeRunMode.DRY),
                text="Bonjour.",
                job_params=SpeechGenJobParams(),
                speech_gen_setting=SpeechGenSetting(model=SPEECH_GEN_MODEL),
            )
        )

        assert transcript.language == "fr"
        assert transcript.duration_seconds == 61.2
        assert all(segment.speaker for segment in transcript.segments)
        assert audio.source_text == "Bonjour."
        assert audio.url == DryRunFactory.generate_mock_audio_url()
        assert stub_audio_plugin.transcription_jobs == []
        assert stub_audio_plugin.speech_gen_jobs == []
        assert stub_audio_plugin.reported_jobs == []
