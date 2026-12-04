"""A stub plugin serving one transcription model and one speech generation model, with no provider behind them.

Its models declare what a provider's would, their audio formats, speakers, voices and limits included, so a test runs the
live path of both audio families, and of the operators calling them, with no paid call.
"""

from collections.abc import Generator
from typing import Any

import pytest
from pytest_mock import MockerFixture
from typing_extensions import override

from pipelex.cogt.inference.inference_job_abstract import InferenceJobAbstract
from pipelex.cogt.inference.inference_worker_abstract import InferenceWorkerAbstract
from pipelex.cogt.model_backends.backend import InferenceBackend
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.speech_gen.speech_gen_job import SpeechGenJob
from pipelex.cogt.speech_gen.speech_gen_models import GeneratedSpeech, SpeechGenResult, SpeechOutputFormat
from pipelex.cogt.speech_gen.speech_gen_worker_abstract import SpeechGenWorkerAbstract
from pipelex.cogt.transcription.transcription_job import TranscriptionJob
from pipelex.cogt.transcription.transcription_models import TranscriptionResult
from pipelex.cogt.transcription.transcription_worker_abstract import TranscriptionWorkerAbstract
from pipelex.config import get_config
from pipelex.core.stuffs.transcript_content import TranscriptContent, TranscriptSegmentContent
from pipelex.plugins.contract import PLUGIN_API_VERSION
from pipelex.plugins.inference_backend_registry import InferenceFamily
from pipelex.plugins.plugin_group import PluginGroup
from pipelex.plugins.registrar import PluginOrigin, PluginRegistrar
from pipelex.plugins.sdk_client_registry import SdkClientRegistry
from pipelex.reporting.reporting_protocol import ReportingProtocol
from pipelex.reporting.reporting_types import AnyTokensUsage
from pipelex.runtime_hub import get_inference_backend_registry, get_models_manager, get_runtime_hub
from tests.integration.pipelex.pipes.operator.pipe_doc_gen.doc_gen_helpers import make_models_manager

# The stub plugin's models: one transcription model priced $0.0001 a second, one speech model priced $0.000016 a
# character, each stated as one unit's `input` plus `output`, as a plugin's backend declares them. The transcription
# model reads WAV and MP3 recordings of up to an hour, tells speakers apart and takes up to three vocabulary entries;
# the speech model speaks with two voices, writes MP3 and WAV, and takes up to 200 characters.
TRANSCRIPTION_SDK = "stub-transcribe"
SPEECH_GEN_SDK = "stub-speak"
TRANSCRIPTION_SPEC: dict[str, Any] = {
    "model_type": "transcription",
    "sdk": TRANSCRIPTION_SDK,
    "model_id": "stub-transcribe-1",
    "inputs": ["audio", "wav", "mp3"],
    "outputs": ["transcript", "speakers"],
    "costs": {"input": 0.00006, "output": 0.00004},
    "valued_constraints": {"max_audio_duration_seconds": 3600, "max_vocabulary_entries": 3},
}
SPEECH_GEN_SPEC: dict[str, Any] = {
    "model_type": "speech_gen",
    "sdk": SPEECH_GEN_SDK,
    "model_id": "stub-speak-1",
    "inputs": ["text"],
    "outputs": ["audio", "mp3", "wav"],
    "costs": {"input": 0.000016},
    "valued_constraints": {"voices": ["en-US-AvaNeural", "fr-FR-DeniseNeural"], "max_characters": 200},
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
        if self._plugin.transcription_error is not None:
            raise self._plugin.transcription_error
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
        # A failure the provider answers, raised in place of a transcript when set.
        self.transcription_error: Exception | None = None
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
