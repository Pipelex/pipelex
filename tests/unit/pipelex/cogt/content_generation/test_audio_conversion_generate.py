"""The audio conversion leaf converts a recording and keeps the conversion, reuses a kept one, measures, and delivers speech.

Storage is the in-memory provider, which keeps metadata, and the converter a stub answering fixed bytes and a fixed
length, so what the leaf decides is what is tested. The FFmpeg backend itself is tested against a real FFmpeg in the
`audio_conversion` suite.
"""

import base64
import hashlib
from typing import Any

import pytest
from mthds.protocol.problem.registry import CoreCode
from pytest_mock import MockerFixture

from pipelex.cogt.content_generation.assignment_models import AudioConversionAssignment
from pipelex.cogt.content_generation.audio_conversion_generate import readable_audio_of_recording
from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.cogt.content_generation.generated_content_factory import GeneratedContentFactory
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.errors.problem import ProblemView
from pipelex.system.job_metadata import JobMetadata, RunMetadata
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tools.audio_conversion.audio_converter_protocol import (
    AUDIO_METADATA_CONVERTER_VERSION,
    AUDIO_METADATA_DURATION_SECONDS,
    AUDIO_METADATA_TARGET,
    AudioTarget,
    AudioTargetFormat,
    ConvertedAudio,
    MeasuredAudio,
)
from pipelex.tools.audio_conversion.exceptions import (
    AudioConverterMisconfiguredError,
    AudioTooLargeToConvertError,
    AudioUnreadableByConverterError,
    KeptAudioConflictError,
)
from pipelex.tools.audio_conversion.readable_audio import AudioConversionPurpose, AudioOrigin
from pipelex.tools.storage.in_memory_storage_provider import InMemoryStorageProvider

_MODULE = "pipelex.cogt.content_generation.audio_conversion_generate"
STORAGE_SCOPE = "org/method/run"
SOURCE_KEY = "org/method/run/assets/memo.m4a"
SOURCE_URI = f"pipelex-storage://{SOURCE_KEY}"
SOURCE_BYTES = b"\x00\x00\x00\x20ftypM4A " + b"m4a recording" * 10
CONVERTED_BYTES = b"OggS converted recording"
CONVERTER_VERSION = "9.1"
TARGET = AudioTarget.for_transcription(target_format=AudioTargetFormat.OGG)
BESIDE_KEY = f"{SOURCE_KEY}.ogg-1ch-16000hz-16k.ogg"


class _StubConverter:
    """A converter answering the same bytes and length for any recording, or raising what it is told to."""

    def __init__(self, *, error: Exception | None = None, duration_seconds: float = 7.5) -> None:
        self.conversions: list[tuple[str | None, str]] = []
        self.measurements: list[str | None] = []
        self._error = error
        self._duration_seconds = duration_seconds

    @property
    def converter_name(self) -> str:
        return "stub"

    async def convert_audio(self, *, data: bytes, source_format: str | None, target: AudioTarget) -> ConvertedAudio:
        self.conversions.append((source_format, target.label))
        if self._error is not None:
            raise self._error
        assert data
        return ConvertedAudio(
            data=CONVERTED_BYTES,
            target=target,
            duration_seconds=self._duration_seconds,
            converter_name=self.converter_name,
            converter_version=CONVERTER_VERSION,
        )

    async def measure_audio(self, *, data: bytes, source_format: str | None) -> MeasuredAudio:
        self.measurements.append(source_format)
        if self._error is not None:
            raise self._error
        assert data
        return MeasuredAudio(duration_seconds=self._duration_seconds, converter_name=self.converter_name, converter_version=CONVERTER_VERSION)


def _assignment(
    *,
    audio: AudioContent | None = None,
    source_format: str | None = "m4a",
    target: AudioTarget | None = TARGET,
    purpose: AudioConversionPurpose = AudioConversionPurpose.MODEL_INPUT,
    input_name: str | None = "memo",
) -> AudioConversionAssignment:
    return AudioConversionAssignment(
        job_metadata=JobMetadata(run_metadata=RunMetadata(storage_scope=STORAGE_SCOPE, read_scope=None, user_id="u", pipeline_run_id="run")),
        cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE),
        audio=audio or AudioContent(url=SOURCE_URI, mime_type="audio/mp4", filename="memo.m4a", title="Monday memo"),
        source_format=source_format,
        target=target,
        purpose=purpose,
        input_name=input_name,
    )


def _wire(*, mocker: MockerFixture, converter: _StubConverter | None, max_source_bytes: int = 50_000_000) -> InMemoryStorageProvider:
    storage = InMemoryStorageProvider(root={})
    mocker.patch(f"{_MODULE}.get_storage_provider", return_value=storage)
    mocker.patch(f"{_MODULE}.get_optional_audio_converter", return_value=converter)
    config: Any = mocker.MagicMock()
    config.runtime.audio_conversion.max_source_bytes = max_source_bytes
    mocker.patch(f"{_MODULE}.get_config", return_value=config)
    return storage


async def _convert(*, assignment: AudioConversionAssignment, storage: InMemoryStorageProvider):
    return await readable_audio_of_recording(
        conversion_assignment=assignment, generated_content_factory=GeneratedContentFactory(storage_provider=storage)
    )


@pytest.mark.asyncio(loop_scope="class")
class TestAudioConversionGenerate:
    async def test_a_recording_in_storage_is_converted_and_kept_beside_it(self, mocker: MockerFixture):
        converter = _StubConverter()
        storage = _wire(mocker=mocker, converter=converter)
        await storage.store(data=SOURCE_BYTES, key=SOURCE_KEY)

        readable_audio = await _convert(assignment=_assignment(), storage=storage)

        assert converter.conversions == [("m4a", "ogg-1ch-16000hz-16k")]
        assert readable_audio.origin == AudioOrigin.MADE
        assert readable_audio.audio.url == f"pipelex-storage://{BESIDE_KEY}"
        assert (readable_audio.audio.mime_type, readable_audio.audio.duration_seconds) == ("audio/ogg", 7.5)
        assert (readable_audio.audio.filename, readable_audio.audio.title) == ("memo.ogg", "Monday memo")
        assert (readable_audio.source_format, readable_audio.target_label) == ("m4a", "ogg-1ch-16000hz-16k")
        assert (readable_audio.converter_name, readable_audio.converter_version) == ("stub", CONVERTER_VERSION)
        assert await storage.load(f"pipelex-storage://{BESIDE_KEY}") == CONVERTED_BYTES
        assert await storage.load_metadata(f"pipelex-storage://{BESIDE_KEY}") == {
            AUDIO_METADATA_CONVERTER_VERSION: CONVERTER_VERSION,
            AUDIO_METADATA_TARGET: "ogg-1ch-16000hz-16k",
            AUDIO_METADATA_DURATION_SECONDS: "7.5",
        }

    async def test_a_kept_conversion_is_reused_with_its_length_and_nothing_is_converted(self, mocker: MockerFixture):
        converter = _StubConverter()
        storage = _wire(mocker=mocker, converter=converter)
        await storage.store(data=SOURCE_BYTES, key=SOURCE_KEY)
        await _convert(assignment=_assignment(), storage=storage)

        readable_audio = await _convert(assignment=_assignment(), storage=storage)

        assert len(converter.conversions) == 1
        assert converter.measurements == []
        assert readable_audio.origin == AudioOrigin.KEPT
        assert (readable_audio.audio.duration_seconds, readable_audio.converter_version, readable_audio.conversion_seconds) == (
            7.5,
            CONVERTER_VERSION,
            None,
        )

    async def test_a_kept_conversion_whose_length_is_unknown_is_measured_again(self, mocker: MockerFixture):
        converter = _StubConverter(duration_seconds=12.0)
        storage = _wire(mocker=mocker, converter=converter)
        await storage.store_if_absent(data=CONVERTED_BYTES, key=BESIDE_KEY, metadata={AUDIO_METADATA_TARGET: "ogg-1ch-16000hz-16k"})

        readable_audio = await _convert(assignment=_assignment(), storage=storage)

        assert converter.conversions == []
        assert converter.measurements == ["ogg"]
        assert (readable_audio.origin, readable_audio.audio.duration_seconds) == (AudioOrigin.KEPT, 12.0)

    async def test_another_object_beside_the_recording_moves_the_conversion_under_the_run_scope(self, mocker: MockerFixture):
        converter = _StubConverter()
        storage = _wire(mocker=mocker, converter=converter)
        await storage.store(data=SOURCE_BYTES, key=SOURCE_KEY)
        await storage.store_if_absent(data=b"something else", key=BESIDE_KEY, metadata={AUDIO_METADATA_TARGET: "mp3-1ch-16000hz-32k"})

        readable_audio = await _convert(assignment=_assignment(), storage=storage)

        scoped_key = f"{STORAGE_SCOPE}/{hashlib.sha256(SOURCE_BYTES).hexdigest()}.m4a.ogg-1ch-16000hz-16k.ogg"
        assert readable_audio.audio.url == f"pipelex-storage://{scoped_key}"
        assert readable_audio.origin == AudioOrigin.MADE

    async def test_a_recording_outside_storage_is_converted_under_the_run_scope(self, mocker: MockerFixture):
        converter = _StubConverter()
        storage = _wire(mocker=mocker, converter=converter)
        data_url = f"data:audio/mp4;base64,{base64.b64encode(SOURCE_BYTES).decode()}"

        readable_audio = await _convert(assignment=_assignment(audio=AudioContent(url=data_url, mime_type="audio/mp4")), storage=storage)

        scoped_key = f"{STORAGE_SCOPE}/{hashlib.sha256(SOURCE_BYTES).hexdigest()}.m4a.ogg-1ch-16000hz-16k.ogg"
        assert readable_audio.audio.url == f"pipelex-storage://{scoped_key}"

    async def test_the_run_s_own_key_holding_another_object_is_a_fault_of_the_storage(self, mocker: MockerFixture):
        storage = _wire(mocker=mocker, converter=_StubConverter())
        data_url = f"data:audio/mp4;base64,{base64.b64encode(SOURCE_BYTES).decode()}"
        scoped_key = f"{STORAGE_SCOPE}/{hashlib.sha256(SOURCE_BYTES).hexdigest()}.m4a.ogg-1ch-16000hz-16k.ogg"
        await storage.store_if_absent(data=b"something else", key=scoped_key, metadata={AUDIO_METADATA_TARGET: "wav-1ch-16000hz"})

        with pytest.raises(KeptAudioConflictError):
            await _convert(assignment=_assignment(audio=AudioContent(url=data_url, mime_type="audio/mp4")), storage=storage)

    async def test_a_recording_past_the_limit_is_refused_without_being_read(self, mocker: MockerFixture):
        converter = _StubConverter()
        storage = _wire(mocker=mocker, converter=converter, max_source_bytes=10)
        await storage.store(data=SOURCE_BYTES, key=SOURCE_KEY)
        load_spy = mocker.spy(InMemoryStorageProvider, "_load_with_metadata")

        with pytest.raises(AudioTooLargeToConvertError) as raised:
            await _convert(assignment=_assignment(), storage=storage)

        load_spy.assert_not_called()
        assert converter.conversions == []
        problem = raised.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.INPUT_TOO_LARGE
        assert problem.params is not None
        assert problem.params.as_wire() == {"input": "memo", "limit": 10, "size": len(SOURCE_BYTES), "unit": "bytes"}

    async def test_a_recording_the_converter_cannot_read_is_refused_naming_its_input(self, mocker: MockerFixture):
        storage = _wire(mocker=mocker, converter=_StubConverter(error=AudioUnreadableByConverterError("not audio", format_key="m4a")))
        await storage.store(data=SOURCE_BYTES, key=SOURCE_KEY)

        with pytest.raises(AudioUnreadableByConverterError) as raised:
            await _convert(assignment=_assignment(), storage=storage)

        problem = raised.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.INPUT_FILE_UNREADABLE
        assert problem.params is not None
        assert problem.params.as_wire() == {"input": "memo", "file_type": "m4a", "reason": "conversion_failed"}

    async def test_a_process_with_no_converter_refuses_as_misconfigured(self, mocker: MockerFixture):
        storage = _wire(mocker=mocker, converter=None)

        with pytest.raises(AudioConverterMisconfiguredError):
            await _convert(assignment=_assignment(), storage=storage)

    async def test_a_measurement_hands_back_the_original_with_its_length(self, mocker: MockerFixture):
        converter = _StubConverter(duration_seconds=42.25)
        storage = _wire(mocker=mocker, converter=converter)
        await storage.store(data=SOURCE_BYTES, key=SOURCE_KEY)

        readable_audio = await _convert(assignment=_assignment(target=None), storage=storage)

        assert converter.conversions == []
        assert converter.measurements == ["m4a"]
        assert readable_audio.origin == AudioOrigin.MEASURED
        assert (readable_audio.audio.url, readable_audio.audio.duration_seconds) == (SOURCE_URI, 42.25)
        assert readable_audio.target_label is None

    async def test_speech_is_converted_into_the_asked_format_and_stored_as_the_step_s_output(self, mocker: MockerFixture):
        converter = _StubConverter(duration_seconds=3.0)
        storage = _wire(mocker=mocker, converter=converter)
        speech_key = f"{STORAGE_SCOPE}/generated/abc.wav"
        await storage.store(data=b"RIFF....WAVE speech", key=speech_key)
        speech = AudioContent(url=f"pipelex-storage://{speech_key}", mime_type="audio/wav", source_text="Boarding now.")

        readable_audio = await _convert(
            assignment=_assignment(
                audio=speech,
                source_format="wav",
                target=AudioTarget.for_speech(target_format=AudioTargetFormat.MP3),
                purpose=AudioConversionPurpose.SPEECH_OUTPUT,
                input_name=None,
            ),
            storage=storage,
        )

        delivered = readable_audio.audio
        assert converter.conversions == [("wav", "mp3-1ch-24000hz-64k")]
        assert delivered.url.startswith(f"pipelex-storage://{STORAGE_SCOPE}/generated/")
        assert delivered.url.endswith(".mp3")
        assert (delivered.mime_type, delivered.duration_seconds, delivered.source_text) == ("audio/mpeg", 3.0, "Boarding now.")
        assert await storage.load(delivered.url) == CONVERTED_BYTES
