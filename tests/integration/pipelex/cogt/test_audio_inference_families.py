import math
from collections.abc import Generator
from typing import Any

import pytest
from mthds.protocol.problem.registry import CoreCode
from pydantic import ValidationError
from pytest_mock import MockerFixture
from typing_extensions import override

from pipelex.cogt.content_generation.assignment_models import SpeechGenAssignment, TranscriptionAssignment
from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.cogt.content_generation.content_generator_protocol import ContentGeneratorProtocol
from pipelex.cogt.content_generation.dry_run_factory import DryRunFactory
from pipelex.cogt.exceptions import SpeechGenJobFailureError, TranscriptionJobFailureError, TranscriptionSpeakerMissingError
from pipelex.cogt.inference.inference_job_abstract import InferenceJobAbstract
from pipelex.cogt.inference.inference_worker_abstract import InferenceWorkerAbstract
from pipelex.cogt.model_backends.backend import InferenceBackend
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.speech_gen.speech_gen_job import SpeechGenJob, SpeechGenJobParams
from pipelex.cogt.speech_gen.speech_gen_models import GeneratedSpeech, SpeechGenResult, SpeechOutputFormat
from pipelex.cogt.speech_gen.speech_gen_setting import SpeechGenSetting
from pipelex.cogt.speech_gen.speech_gen_worker_abstract import SpeechGenWorkerAbstract
from pipelex.cogt.transcription.transcription_job import TranscriptionJob, TranscriptionJobParams
from pipelex.cogt.transcription.transcription_models import TranscriptionResult
from pipelex.cogt.transcription.transcription_setting import TranscriptionSetting
from pipelex.cogt.transcription.transcription_worker_abstract import TranscriptionWorkerAbstract
from pipelex.cogt.usage.cost_registry import CostRegistry
from pipelex.cogt.usage.pricing_unit import PricingUnit
from pipelex.config import get_config
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.transcript_content import TranscriptContent, TranscriptSegmentContent
from pipelex.plugins.contract import PLUGIN_API_VERSION
from pipelex.plugins.inference_backend_registry import InferenceFamily
from pipelex.plugins.plugin_group import PluginGroup
from pipelex.plugins.registrar import PluginOrigin, PluginRegistrar
from pipelex.plugins.sdk_client_registry import SdkClientRegistry
from pipelex.reporting.reporting_protocol import ReportingProtocol
from pipelex.reporting.reporting_types import AnyTokensUsage
from pipelex.runtime_hub import get_inference_backend_registry, get_models_manager, get_runtime_hub
from pipelex.system.job_metadata import JobMetadata, RunMetadata
from pipelex.system.pipe_run_mode import PipeRunMode
from tests.integration.pipelex.pipes.operator.pipe_doc_gen.doc_gen_helpers import make_models_manager

# The stub plugin's models: one transcription model priced $0.0001 a second, one speech model priced $0.000016 a
# character, each stated as one unit's `input` plus `output`, as a plugin's backend declares them.
TRANSCRIPTION_SDK = "stub-transcribe"
SPEECH_GEN_SDK = "stub-speak"
TRANSCRIPTION_SPEC: dict[str, Any] = {
    "model_type": "transcription",
    "sdk": TRANSCRIPTION_SDK,
    "model_id": "stub-transcribe-1",
    "inputs": ["audio"],
    "outputs": ["transcript"],
    "costs": {"input": 0.00006, "output": 0.00004},
}
SPEECH_GEN_SPEC: dict[str, Any] = {
    "model_type": "speech_gen",
    "sdk": SPEECH_GEN_SDK,
    "model_id": "stub-speak-1",
    "inputs": ["text"],
    "outputs": ["audio"],
    "costs": {"input": 0.000016},
}
TRANSCRIPTION_MODEL = "stub-transcription"
SPEECH_GEN_MODEL = "stub-speech"
STUB_SPEECH_BYTES = b"RIFF-stub-speech"


class StubTranscriptionWorker(TranscriptionWorkerAbstract):
    """Answers every recording with the plugin's transcript, billed the plugin's seconds, and remembers the jobs.

    When the plugin's answer does not hold together, the hook builds a transcript whose segments do not rebuild its text,
    which the standard's `Transcript` refuses, as a worker building one from a provider's malformed answer would.
    """

    def __init__(self, *, inference_model: InferenceModelSpec, plugin: "StubAudioPlugin", reporting_delegate: ReportingProtocol | None):
        super().__init__(inference_model=inference_model, reporting_delegate=reporting_delegate)
        self._plugin = plugin

    @override
    async def _transcribe(self, transcription_job: TranscriptionJob) -> TranscriptionResult:
        self._plugin.transcription_jobs.append(transcription_job)
        if not self._plugin.answer_holds_together:
            transcript = TranscriptContent(text="Hello.", segments=[TranscriptSegmentContent(text="Goodbye.")])
            return TranscriptionResult(transcript=transcript, billed_seconds=self._plugin.billed_seconds)
        return TranscriptionResult(transcript=self._plugin.transcript, billed_seconds=self._plugin.billed_seconds)


class StubSpeechGenWorker(SpeechGenWorkerAbstract):
    """Speaks every text as the same bytes, in the format the job asks for, billed one character per character."""

    def __init__(self, *, inference_model: InferenceModelSpec, plugin: "StubAudioPlugin", reporting_delegate: ReportingProtocol | None):
        super().__init__(inference_model=inference_model, reporting_delegate=reporting_delegate)
        self._plugin = plugin

    @override
    async def _gen_speech(self, speech_gen_job: SpeechGenJob) -> SpeechGenResult:
        self._plugin.speech_gen_jobs.append(speech_gen_job)
        output_format = speech_gen_job.job_params.output_format or SpeechOutputFormat.MP3
        speech = GeneratedSpeech(data=self._plugin.speech_bytes, mime_type=output_format.mime_type, duration_seconds=1.5)
        return SpeechGenResult(speech=speech, billed_characters=len(speech_gen_job.text))


class StubAudioPlugin:
    """A plugin serving one transcription model and one speech generation model, registered as a real plugin does."""

    def __init__(self) -> None:
        self.transcript = TranscriptContent(
            text="Hello. Bonjour.",
            segments=[
                TranscriptSegmentContent(text="Hello.", speaker="Speaker 1", start_seconds=0.0, end_seconds=1.0),
                TranscriptSegmentContent(text=" Bonjour.", speaker="Speaker 2", start_seconds=1.0, end_seconds=2.0),
            ],
        )
        self.billed_seconds = 61.2
        self.answer_holds_together = True
        self.speech_bytes = STUB_SPEECH_BYTES
        self.transcription_jobs: list[TranscriptionJob] = []
        self.speech_gen_jobs: list[SpeechGenJob] = []
        self.reported_jobs: list[InferenceJobAbstract] = []

    def make_transcription_worker(
        self,
        *,
        inference_model: InferenceModelSpec,
        backend: InferenceBackend,  # ruff: ignore[unused-method-argument]
        sdk_clients: SdkClientRegistry,  # ruff: ignore[unused-method-argument]
        reporting_delegate: ReportingProtocol | None,
    ) -> InferenceWorkerAbstract:
        return StubTranscriptionWorker(inference_model=inference_model, plugin=self, reporting_delegate=reporting_delegate)

    def make_speech_gen_worker(
        self,
        *,
        inference_model: InferenceModelSpec,
        backend: InferenceBackend,  # ruff: ignore[unused-method-argument]
        sdk_clients: SdkClientRegistry,  # ruff: ignore[unused-method-argument]
        reporting_delegate: ReportingProtocol | None,
    ) -> InferenceWorkerAbstract:
        return StubSpeechGenWorker(inference_model=inference_model, plugin=self, reporting_delegate=reporting_delegate)

    def make_registrar(self) -> PluginRegistrar:
        registrar = PluginRegistrar(config=get_config())
        registrar.begin_plugin(name="stub-audio", origin=PluginOrigin.EXTERNAL, targets_api=PLUGIN_API_VERSION, group=PluginGroup.KERNEL)
        registrar.add_inference_backend(family=InferenceFamily.TRANSCRIPTION, sdk=TRANSCRIPTION_SDK, make_worker=self.make_transcription_worker)
        registrar.add_inference_backend(family=InferenceFamily.SPEECH_GEN, sdk=SPEECH_GEN_SDK, make_worker=self.make_speech_gen_worker)
        registrar.add_internal_model(name=TRANSCRIPTION_MODEL, spec=TRANSCRIPTION_SPEC)
        registrar.add_internal_model(name=SPEECH_GEN_MODEL, spec=SPEECH_GEN_SPEC)
        return registrar

    def report_inference_job(self, inference_job: InferenceJobAbstract) -> None:
        self.reported_jobs.append(inference_job)

    def reported_usages(self) -> list[AnyTokensUsage]:
        usages: list[AnyTokensUsage] = []
        for job in self.reported_jobs:
            if isinstance(job, TranscriptionJob):
                assert job.job_report.transcription_tokens_usage is not None
                usages.append(job.job_report.transcription_tokens_usage)
            elif isinstance(job, SpeechGenJob):
                assert job.job_report.speech_gen_tokens_usage is not None
                usages.append(job.job_report.speech_gen_tokens_usage)
            else:
                pytest.fail(f"The stub plugin's workers reported a job of another family: {type(job).__name__}")
        return usages


@pytest.fixture
def stub_audio_plugin(mocker: MockerFixture) -> Generator[StubAudioPlugin, None, None]:
    """Install the stub plugin's workers and models, reporting to the plugin itself, and put the booted ones back after."""
    plugin = StubAudioPlugin()
    registrar = plugin.make_registrar()
    booted_registry = get_inference_backend_registry()
    booted_models_manager = get_models_manager()
    registry = booted_registry.with_family(
        family=InferenceFamily.TRANSCRIPTION,
        backends={TRANSCRIPTION_SDK: registrar.inference_backends[InferenceFamily.TRANSCRIPTION, TRANSCRIPTION_SDK]},
    ).with_family(
        family=InferenceFamily.SPEECH_GEN, backends={SPEECH_GEN_SDK: registrar.inference_backends[InferenceFamily.SPEECH_GEN, SPEECH_GEN_SDK]}
    )
    get_runtime_hub().set_inference_backend_registry(registry)
    get_runtime_hub().set_models_manager(models_manager=make_models_manager(plugin_model_declarations=registrar.make_model_declarations()))
    mocker.patch("pipelex.cogt.content_generation.transcription_generate.get_report_delegate", return_value=plugin)
    mocker.patch("pipelex.cogt.content_generation.speech_gen_generate.get_report_delegate", return_value=plugin)
    try:
        yield plugin
    finally:
        get_runtime_hub().set_inference_backend_registry(booted_registry)
        get_runtime_hub().set_models_manager(models_manager=booted_models_manager)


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


@pytest.mark.parametrize("billed_seconds", [float("inf"), "Infinity", float("nan")])
def test_a_transcription_result_refuses_billed_seconds_that_are_not_finite(billed_seconds: float | str):
    """Billed seconds that are not a finite number are refused where the worker builds its result, never at the ceiling."""
    with pytest.raises(ValidationError):
        TranscriptionResult(transcript=TranscriptContent.make_from_text(text="Hi."), billed_seconds=billed_seconds)  # pyright: ignore[reportArgumentType]
