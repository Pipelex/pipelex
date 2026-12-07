"""The audio conversion leaf converts a recording and keeps the conversion, reuses a kept one, measures, and delivers speech.

Storage is the in-memory provider, which keeps metadata, and the converter a stub answering fixed bytes and a fixed
length, so what the leaf decides is what is tested. The FFmpeg backend itself is tested against a real FFmpeg in the
`audio_conversion` suite.
"""

import base64
import hashlib
from typing import Any

import httpx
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
    AUDIO_METADATA_SOURCE_SHA256,
    AUDIO_METADATA_TARGET,
    AudioTarget,
    AudioTargetFormat,
    ConvertedAudio,
    MeasuredAudio,
)
from pipelex.tools.audio_conversion.exceptions import (
    AudioConverterAnswerError,
    AudioConverterMisconfiguredError,
    AudioConverterUnavailableError,
    AudioTooLargeToConvertError,
    AudioUnreadableByConverterError,
    KeptAudioConflictError,
    SpeechUnconvertibleError,
)
from pipelex.tools.audio_conversion.readable_audio import AudioConversionPurpose, AudioOrigin
from pipelex.tools.document_conversion.exceptions import ConversionLimitKind
from pipelex.tools.misc.exceptions import RemoteFileTooLargeError
from pipelex.tools.misc.file_fetch_utils import fetch_file_and_content_type_from_url_httpx
from pipelex.tools.storage.in_memory_storage_provider import InMemoryStorageProvider
from pipelex.tools.uri import uri_bytes
from pipelex.tools.uri.exceptions import UriContentTooLargeError
from tests.unit.pipelex.tools.misc.served_response import served_response

_MODULE = "pipelex.cogt.content_generation.audio_conversion_generate"
STORAGE_SCOPE = "org/method/run"
SOURCE_KEY = "org/method/run/assets/memo.m4a"
SOURCE_URI = f"pipelex-storage://{SOURCE_KEY}"
SOURCE_BYTES = b"\x00\x00\x00\x20ftypM4A " + b"m4a recording" * 10
CONVERTED_BYTES = b"OggS converted recording"
CONVERTER_VERSION = "9.1"
TARGET = AudioTarget.for_transcription(target_format=AudioTargetFormat.OGG)
BESIDE_KEY = "org/method/run/assets/memo--m4a--ogg-1ch-16000hz-16k.ogg"
SCOPED_KEY = f"{STORAGE_SCOPE}/{hashlib.sha256(SOURCE_BYTES).hexdigest()}--m4a--ogg-1ch-16000hz-16k.ogg"
SOURCE_SHA256 = hashlib.sha256(SOURCE_BYTES).hexdigest()
DATA_URL = f"data:audio/mp4;base64,{base64.b64encode(SOURCE_BYTES).decode()}"
AUDIO_MAX_SOURCE_BYTES_SETTING = "[runtime.audio_conversion] max_source_bytes"


def _keep_no_metadata(*, mocker: MockerFixture) -> None:
    """Make the in-memory provider answer as a provider keeping no metadata does: None for an object that exists."""

    async def _no_metadata(provider: InMemoryStorageProvider, key: str) -> None:
        # Sized first, so an object that is not there is still not found.
        await provider.load_size(f"pipelex-storage://{key}")

    mocker.patch.object(InMemoryStorageProvider, "_load_metadata", autospec=True, side_effect=_no_metadata)
    mocker.patch.object(InMemoryStorageProvider, "keeps_metadata", new_callable=mocker.PropertyMock, return_value=False)


def _speech_assignment(*, speech_key: str) -> AudioConversionAssignment:
    return _assignment(
        audio=AudioContent(url=f"pipelex-storage://{speech_key}", mime_type="audio/wav", source_text="Boarding now."),
        source_format="wav",
        target=AudioTarget.for_speech(target_format=AudioTargetFormat.MP3),
        purpose=AudioConversionPurpose.SPEECH_OUTPUT,
        input_name=None,
    )


class _StubConverter:
    """A converter answering the same bytes and length for any recording, or raising what it is told to."""

    def __init__(
        self,
        *,
        error: Exception | None = None,
        measure_error: Exception | None = None,
        measure_errors: list[Exception | None] | None = None,
        answered_target: AudioTarget | None = None,
        duration_seconds: float = 7.5,
    ) -> None:
        self.conversions: list[tuple[str | None, str]] = []
        self.measurements: list[str | None] = []
        self._error = error
        self._measure_error = measure_error or error
        # One per measurement, in order, before `measure_error` answers the rest: None for a measurement that succeeds.
        self._measure_errors = list(measure_errors or [])
        self._answered_target = answered_target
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
            target=self._answered_target or target,
            duration_seconds=self._duration_seconds,
            converter_name=self.converter_name,
            converter_version=CONVERTER_VERSION,
        )

    async def measure_audio(self, *, data: bytes, source_format: str | None) -> MeasuredAudio:
        self.measurements.append(source_format)
        if self._measure_errors:
            queued_error = self._measure_errors.pop(0)
            if queued_error is not None:
                raise queued_error
        elif self._measure_error is not None:
            raise self._measure_error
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
            AUDIO_METADATA_SOURCE_SHA256: SOURCE_SHA256,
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
        await storage.store(data=SOURCE_BYTES, key=SOURCE_KEY)
        await storage.store_if_absent(
            data=CONVERTED_BYTES,
            key=BESIDE_KEY,
            metadata={AUDIO_METADATA_TARGET: "ogg-1ch-16000hz-16k", AUDIO_METADATA_SOURCE_SHA256: SOURCE_SHA256},
        )

        readable_audio = await _convert(assignment=_assignment(), storage=storage)

        assert converter.conversions == []
        assert converter.measurements == ["ogg"]
        assert (readable_audio.origin, readable_audio.audio.duration_seconds) == (AudioOrigin.KEPT, 12.0)

    async def test_a_recording_replaced_at_its_key_is_converted_again_not_read_through_the_old_conversion(self, mocker: MockerFixture):
        """The conversion kept beside a source names the bytes it came from, so a new recording at the same key is not its."""
        converter = _StubConverter()
        storage = _wire(mocker=mocker, converter=converter)
        await storage.store(data=SOURCE_BYTES, key=SOURCE_KEY)
        await _convert(assignment=_assignment(), storage=storage)
        replacing_bytes = b"\x00\x00\x00\x20ftypM4A " + b"another recording" * 10
        await storage.store(data=replacing_bytes, key=SOURCE_KEY)

        readable_audio = await _convert(assignment=_assignment(), storage=storage)

        assert len(converter.conversions) == 2
        assert readable_audio.origin == AudioOrigin.MADE
        replacing_key = f"{STORAGE_SCOPE}/{hashlib.sha256(replacing_bytes).hexdigest()}--m4a--ogg-1ch-16000hz-16k.ogg"
        assert readable_audio.audio.url == f"pipelex-storage://{replacing_key}"
        assert (await storage.load_metadata(f"pipelex-storage://{replacing_key}") or {})[AUDIO_METADATA_SOURCE_SHA256] == hashlib.sha256(
            replacing_bytes
        ).hexdigest()

    async def test_a_kept_conversion_naming_no_source_is_not_this_recording_s(self, mocker: MockerFixture):
        """An object beside the source naming the target but no source's SHA-256 cannot be told to be this recording's conversion."""
        converter = _StubConverter()
        storage = _wire(mocker=mocker, converter=converter)
        await storage.store(data=SOURCE_BYTES, key=SOURCE_KEY)
        await storage.store_if_absent(
            data=CONVERTED_BYTES, key=BESIDE_KEY, metadata={AUDIO_METADATA_TARGET: "ogg-1ch-16000hz-16k", AUDIO_METADATA_DURATION_SECONDS: "7.5"}
        )

        readable_audio = await _convert(assignment=_assignment(), storage=storage)

        assert converter.conversions == [("m4a", "ogg-1ch-16000hz-16k")]
        assert (readable_audio.origin, readable_audio.audio.url) == (AudioOrigin.MADE, f"pipelex-storage://{SCOPED_KEY}")

    async def test_another_object_beside_the_recording_moves_the_conversion_under_the_run_scope(self, mocker: MockerFixture):
        converter = _StubConverter()
        storage = _wire(mocker=mocker, converter=converter)
        await storage.store(data=SOURCE_BYTES, key=SOURCE_KEY)
        await storage.store_if_absent(data=b"something else", key=BESIDE_KEY, metadata={AUDIO_METADATA_TARGET: "mp3-1ch-16000hz-32k"})

        readable_audio = await _convert(assignment=_assignment(), storage=storage)

        scoped_key = f"{STORAGE_SCOPE}/{hashlib.sha256(SOURCE_BYTES).hexdigest()}--m4a--ogg-1ch-16000hz-16k.ogg"
        assert readable_audio.audio.url == f"pipelex-storage://{scoped_key}"
        assert readable_audio.origin == AudioOrigin.MADE

    async def test_a_recording_outside_storage_is_converted_under_the_run_scope(self, mocker: MockerFixture):
        converter = _StubConverter()
        storage = _wire(mocker=mocker, converter=converter)
        data_url = f"data:audio/mp4;base64,{base64.b64encode(SOURCE_BYTES).decode()}"

        readable_audio = await _convert(assignment=_assignment(audio=AudioContent(url=data_url, mime_type="audio/mp4")), storage=storage)

        scoped_key = f"{STORAGE_SCOPE}/{hashlib.sha256(SOURCE_BYTES).hexdigest()}--m4a--ogg-1ch-16000hz-16k.ogg"
        assert readable_audio.audio.url == f"pipelex-storage://{scoped_key}"

    async def test_the_run_s_own_key_holding_another_object_is_a_fault_of_the_storage(self, mocker: MockerFixture):
        storage = _wire(mocker=mocker, converter=_StubConverter())
        data_url = f"data:audio/mp4;base64,{base64.b64encode(SOURCE_BYTES).decode()}"
        scoped_key = f"{STORAGE_SCOPE}/{hashlib.sha256(SOURCE_BYTES).hexdigest()}--m4a--ogg-1ch-16000hz-16k.ogg"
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

    @pytest.mark.parametrize(
        ("measure_error", "expected_duration"),
        [(None, 3.5), (AudioUnreadableByConverterError("not audio", format_key="mp3"), None)],
        ids=["measured", "undecodable"],
    )
    async def test_speech_delivered_as_written_is_measured_in_place_and_never_converted(
        self, mocker: MockerFixture, measure_error: Exception | None, expected_duration: float | None
    ):
        """A speech step's measurement reads the speech where its leaf stored it, and stores nothing of its own."""
        converter = _StubConverter(duration_seconds=3.5, measure_error=measure_error)
        storage = _wire(mocker=mocker, converter=converter)
        speech_key = f"{STORAGE_SCOPE}/generated/abc.mp3"
        await storage.store(data=b"ID3 speech", key=speech_key)
        speech = AudioContent(url=f"pipelex-storage://{speech_key}", mime_type="audio/mpeg", source_text="Boarding now.")

        readable_audio = await _convert(
            assignment=_assignment(audio=speech, source_format="mp3", target=None, purpose=AudioConversionPurpose.SPEECH_OUTPUT, input_name=None),
            storage=storage,
        )

        assert converter.conversions == []
        assert converter.measurements == ["mp3"]
        assert (readable_audio.origin, readable_audio.target_label) == (AudioOrigin.MEASURED, None)
        assert readable_audio.audio == speech.model_copy(update={"duration_seconds": expected_duration})
        assert sorted(storage.root) == [speech_key]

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

    async def test_a_recording_too_large_to_measure_reaches_the_model_as_it_is(self, mocker: MockerFixture):
        """Without a converter the model would read it as it is, so a measurement that cannot take it does not fail the step."""
        converter = _StubConverter()
        storage = _wire(mocker=mocker, converter=converter, max_source_bytes=10)
        await storage.store(data=SOURCE_BYTES, key=SOURCE_KEY)

        readable_audio = await _convert(assignment=_assignment(target=None), storage=storage)

        assert converter.measurements == []
        assert readable_audio.origin == AudioOrigin.MEASURED
        assert (readable_audio.audio.url, readable_audio.audio.duration_seconds) == (SOURCE_URI, None)
        assert (readable_audio.target_label, readable_audio.converter_version) == (None, None)

    async def test_a_recording_the_converter_cannot_decode_reaches_the_model_of_unknown_length(self, mocker: MockerFixture):
        converter = _StubConverter(error=AudioUnreadableByConverterError("not audio", format_key="m4a"))
        storage = _wire(mocker=mocker, converter=converter)
        await storage.store(data=SOURCE_BYTES, key=SOURCE_KEY)

        readable_audio = await _convert(assignment=_assignment(target=None), storage=storage)

        assert converter.measurements == ["m4a"]
        assert (readable_audio.origin, readable_audio.audio.duration_seconds) == (AudioOrigin.MEASURED, None)

    async def test_a_measurement_with_the_converter_unavailable_still_fails(self, mocker: MockerFixture):
        storage = _wire(mocker=mocker, converter=_StubConverter(error=AudioConverterUnavailableError("busy")))
        await storage.store(data=SOURCE_BYTES, key=SOURCE_KEY)

        with pytest.raises(AudioConverterUnavailableError):
            await _convert(assignment=_assignment(target=None), storage=storage)

    async def test_speech_the_converter_cannot_read_is_the_provider_s_answer_not_an_input(self, mocker: MockerFixture):
        storage = _wire(mocker=mocker, converter=_StubConverter(error=AudioUnreadableByConverterError("not audio", format_key="wav")))
        speech_key = f"{STORAGE_SCOPE}/generated/abc.wav"
        await storage.store(data=b"RIFF....WAVE speech", key=speech_key)

        with pytest.raises(SpeechUnconvertibleError) as raised:
            await _convert(assignment=_speech_assignment(speech_key=speech_key), storage=storage)

        error = raised.value
        assert isinstance(error.__cause__, AudioUnreadableByConverterError)
        problem = error.with_provider(provider="stub_backend").to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.PROVIDER_RESPONSE_INVALID
        assert problem.params is not None
        assert problem.params.as_wire() == {"provider": "stub_backend", "defect": "malformed"}
        assert problem.location is None or problem.location.input is None

    async def test_speech_too_large_to_convert_is_a_fault_of_the_runtime_not_an_input(self, mocker: MockerFixture):
        storage = _wire(mocker=mocker, converter=_StubConverter(), max_source_bytes=4)
        speech_key = f"{STORAGE_SCOPE}/generated/abc.wav"
        await storage.store(data=b"RIFF....WAVE speech", key=speech_key)

        with pytest.raises(SpeechUnconvertibleError) as raised:
            await _convert(assignment=_speech_assignment(speech_key=speech_key), storage=storage)

        assert isinstance(raised.value.__cause__, AudioTooLargeToConvertError)
        assert raised.value.to_problem(view=ProblemView.CALLER).code == CoreCode.RUNTIME_UNEXPECTED

    async def test_a_data_url_past_the_limit_is_refused_as_the_conversion_s_own_before_it_is_read(self, mocker: MockerFixture):
        converter = _StubConverter()
        storage = _wire(mocker=mocker, converter=converter, max_source_bytes=10)

        with pytest.raises(AudioTooLargeToConvertError) as raised:
            await _convert(assignment=_assignment(audio=AudioContent(url=DATA_URL, mime_type="audio/mp4")), storage=storage)

        error = raised.value
        assert converter.conversions == []
        assert isinstance(error.__cause__, UriContentTooLargeError)
        assert (error.limit_kind, error.limit, error.size) == (ConversionLimitKind.BYTES, 10, len(SOURCE_BYTES))
        problem = error.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.INPUT_TOO_LARGE
        assert problem.params is not None
        assert problem.params.as_wire() == {"input": "memo", "limit": 10, "size": len(SOURCE_BYTES), "unit": "bytes"}
        advice = error.advised_action()
        assert advice is not None
        assert AUDIO_MAX_SOURCE_BYTES_SETTING in advice.detail

    async def test_a_url_past_the_conversion_limit_advises_the_conversion_s_setting(self, mocker: MockerFixture):
        converter = _StubConverter()
        storage = _wire(mocker=mocker, converter=converter, max_source_bytes=10)
        transport = httpx.MockTransport(lambda _request: served_response(content=SOURCE_BYTES))

        async def _fetch_through_transport(url: str, *, max_bytes: int | None = None) -> tuple[bytes, str | None]:
            return await fetch_file_and_content_type_from_url_httpx(url, max_bytes=max_bytes, transport=transport)

        mocker.patch.object(uri_bytes, "fetch_file_and_content_type_from_url_httpx", _fetch_through_transport)

        with pytest.raises(AudioTooLargeToConvertError) as raised:
            await _convert(
                assignment=_assignment(audio=AudioContent(url="https://files.example.com/memo.m4a", mime_type="audio/mp4")), storage=storage
            )

        error = raised.value
        assert converter.conversions == []
        assert isinstance(error.__cause__, RemoteFileTooLargeError)
        assert "past the 10 bytes" in error.message
        advice = error.advised_action()
        assert advice is not None
        assert AUDIO_MAX_SOURCE_BYTES_SETTING in advice.detail

    async def test_a_recording_in_storage_whose_size_is_under_reported_is_still_refused_once_read(self, mocker: MockerFixture):
        """The size a provider reports can be less than what it serves: what was read is checked against the limit again."""
        converter = _StubConverter()
        storage = _wire(mocker=mocker, converter=converter, max_source_bytes=10)
        await storage.store(data=SOURCE_BYTES, key=SOURCE_KEY)
        mocker.patch.object(InMemoryStorageProvider, "_load_size", autospec=True, return_value=1)

        with pytest.raises(AudioTooLargeToConvertError) as raised:
            await _convert(assignment=_assignment(), storage=storage)

        assert (raised.value.limit, raised.value.size) == (10, len(SOURCE_BYTES))
        assert converter.conversions == []

    async def test_a_kept_conversion_past_the_limit_beside_the_recording_takes_its_source_s_length(self, mocker: MockerFixture):
        """A lossless conversion past the converter's size, its length unstated: never read, measured on its source."""
        converter = _StubConverter(duration_seconds=1800.0)
        storage = _wire(mocker=mocker, converter=converter, max_source_bytes=len(SOURCE_BYTES))
        load_spy = mocker.spy(InMemoryStorageProvider, "_load_with_metadata")
        await storage.store(data=SOURCE_BYTES, key=SOURCE_KEY)
        await storage.store_if_absent(
            data=b"x" * (len(SOURCE_BYTES) + 1),
            key=BESIDE_KEY,
            metadata={AUDIO_METADATA_TARGET: "ogg-1ch-16000hz-16k", AUDIO_METADATA_SOURCE_SHA256: SOURCE_SHA256},
        )

        readable_audio = await _convert(assignment=_assignment(), storage=storage)

        assert converter.measurements == ["m4a"]
        assert converter.conversions == []
        assert (readable_audio.origin, readable_audio.audio.duration_seconds) == (AudioOrigin.KEPT, 1800.0)
        assert readable_audio.audio.url == f"pipelex-storage://{BESIDE_KEY}"
        assert all(call.args[1] != BESIDE_KEY for call in load_spy.call_args_list)

    async def test_a_conversion_kept_under_the_run_past_the_limit_takes_its_source_s_length(self, mocker: MockerFixture):
        """The run's own key holds a conversion larger than the converter's size: reused, never a fault of the storage."""
        converter = _StubConverter(duration_seconds=1800.0)
        storage = _wire(mocker=mocker, converter=converter, max_source_bytes=len(SOURCE_BYTES))
        _keep_no_metadata(mocker=mocker)
        await storage.store(data=b"x" * (len(SOURCE_BYTES) + 1), key=SCOPED_KEY)

        readable_audio = await _convert(assignment=_assignment(audio=AudioContent(url=DATA_URL, mime_type="audio/mp4")), storage=storage)

        assert converter.measurements == ["m4a"]
        assert converter.conversions == []
        assert (readable_audio.origin, readable_audio.audio.duration_seconds) == (AudioOrigin.KEPT, 1800.0)
        assert readable_audio.audio.url == f"pipelex-storage://{SCOPED_KEY}"

    async def test_a_source_measured_for_a_kept_conversion_that_runs_out_of_time_is_the_recording_s_refusal(self, mocker: MockerFixture):
        """The kept conversion is too large to measure and its source's measurement runs out of time: never a fault of the storage."""
        timed_out = AudioTooLargeToConvertError("timed out", format_key="m4a", limit_kind=ConversionLimitKind.SECONDS, limit=60, size=61)
        converter = _StubConverter(measure_error=timed_out)
        storage = _wire(mocker=mocker, converter=converter, max_source_bytes=len(SOURCE_BYTES))
        _keep_no_metadata(mocker=mocker)
        await storage.store(data=b"x" * (len(SOURCE_BYTES) + 1), key=SCOPED_KEY)

        with pytest.raises(AudioTooLargeToConvertError) as raised:
            await _convert(assignment=_assignment(audio=AudioContent(url=DATA_URL, mime_type="audio/mp4")), storage=storage)

        assert raised.value is timed_out
        assert raised.value.to_problem(view=ProblemView.CALLER).code == CoreCode.INPUT_TOO_LARGE
        assert converter.conversions == []

    async def test_a_kept_conversion_beside_the_recording_that_does_not_decode_sends_it_under_the_run(self, mocker: MockerFixture):
        """An object beside the recording, its length unstated, that the converter cannot decode: not this conversion, and not the caller's fault."""
        converter = _StubConverter(measure_error=AudioUnreadableByConverterError("damaged", format_key="ogg"))
        storage = _wire(mocker=mocker, converter=converter)
        await storage.store(data=SOURCE_BYTES, key=SOURCE_KEY)
        await storage.store_if_absent(
            data=b"damaged ogg",
            key=BESIDE_KEY,
            metadata={AUDIO_METADATA_TARGET: "ogg-1ch-16000hz-16k", AUDIO_METADATA_SOURCE_SHA256: SOURCE_SHA256},
        )

        readable_audio = await _convert(assignment=_assignment(), storage=storage)

        assert converter.measurements == ["ogg"]
        assert converter.conversions == [("m4a", "ogg-1ch-16000hz-16k")]
        assert readable_audio.origin == AudioOrigin.MADE
        assert readable_audio.audio.url == f"pipelex-storage://{SCOPED_KEY}"
        assert storage.root[BESIDE_KEY] == b"damaged ogg"

    async def test_a_conversion_kept_under_the_run_that_does_not_decode_is_a_fault_of_the_storage(self, mocker: MockerFixture):
        converter = _StubConverter(measure_error=AudioUnreadableByConverterError("damaged", format_key="ogg"))
        storage = _wire(mocker=mocker, converter=converter)
        _keep_no_metadata(mocker=mocker)
        await storage.store(data=b"damaged ogg", key=SCOPED_KEY)

        with pytest.raises(KeptAudioConflictError) as raised:
            await _convert(assignment=_assignment(audio=AudioContent(url=DATA_URL, mime_type="audio/mp4")), storage=storage)

        assert isinstance(raised.value.__cause__, AudioUnreadableByConverterError)
        assert raised.value.to_problem(view=ProblemView.CALLER).code == CoreCode.RUNTIME_UNEXPECTED
        assert converter.conversions == []

    async def test_a_kept_conversion_whose_measurement_runs_out_of_time_takes_its_source_s_length(self, mocker: MockerFixture):
        """A kept object whose decoding runs out of time is not held against it: its source is measured instead."""
        timed_out = AudioTooLargeToConvertError("timed out", format_key="ogg", limit_kind=ConversionLimitKind.SECONDS, limit=60, size=61)
        converter = _StubConverter(measure_errors=[timed_out, None], duration_seconds=12.0)
        storage = _wire(mocker=mocker, converter=converter)
        _keep_no_metadata(mocker=mocker)
        await storage.store(data=CONVERTED_BYTES, key=SCOPED_KEY)

        readable_audio = await _convert(assignment=_assignment(audio=AudioContent(url=DATA_URL, mime_type="audio/mp4")), storage=storage)

        assert converter.measurements == ["ogg", "m4a"]
        assert converter.conversions == []
        assert (readable_audio.origin, readable_audio.audio.duration_seconds) == (AudioOrigin.KEPT, 12.0)
        assert readable_audio.audio.url == f"pipelex-storage://{SCOPED_KEY}"

    async def test_a_provider_keeping_no_metadata_never_reads_an_object_beside_the_recording(self, mocker: MockerFixture):
        """Nothing could say which recording an object beside it came from: the run keeps its conversion under its own scope."""
        converter = _StubConverter()
        storage = _wire(mocker=mocker, converter=converter)
        _keep_no_metadata(mocker=mocker)
        await storage.store(data=SOURCE_BYTES, key=SOURCE_KEY)
        await storage.store(data=b"the conversion of the recording replaced at this key", key=BESIDE_KEY)

        readable_audio = await _convert(assignment=_assignment(), storage=storage)

        assert converter.conversions == [("m4a", "ogg-1ch-16000hz-16k")]
        assert readable_audio.origin == AudioOrigin.MADE
        assert readable_audio.audio.url == f"pipelex-storage://{SCOPED_KEY}"
        assert storage.root[BESIDE_KEY] == b"the conversion of the recording replaced at this key"

    async def test_a_provider_whose_create_only_write_is_not_atomic_keeps_nothing_beside_the_recording(self, mocker: MockerFixture):
        """Two runs racing on a source replaced between them could each read the other's conversion beside it: the run keeps its own."""
        converter = _StubConverter()
        storage = _wire(mocker=mocker, converter=converter)
        mocker.patch.object(InMemoryStorageProvider, "creates_only_when_absent", new_callable=mocker.PropertyMock, return_value=False)
        await storage.store(data=SOURCE_BYTES, key=SOURCE_KEY)

        readable_audio = await _convert(assignment=_assignment(), storage=storage)

        assert readable_audio.audio.url == f"pipelex-storage://{SCOPED_KEY}"
        assert BESIDE_KEY not in storage.root

    async def test_a_converter_answering_another_target_is_a_fault_of_the_converter(self, mocker: MockerFixture):
        converter = _StubConverter(answered_target=AudioTarget.for_transcription(target_format=AudioTargetFormat.MP3))
        storage = _wire(mocker=mocker, converter=converter)
        await storage.store(data=SOURCE_BYTES, key=SOURCE_KEY)

        with pytest.raises(AudioConverterAnswerError) as raised:
            await _convert(assignment=_assignment(), storage=storage)

        assert "mp3-1ch-16000hz-32k" in raised.value.message
        assert raised.value.to_problem(view=ProblemView.CALLER).code == CoreCode.RUNTIME_UNEXPECTED
        assert BESIDE_KEY not in storage.root
