"""Framework-agnostic leaf of a recording's conversion: the recording a step reads or delivers in place of the one it has.

Single home for "convert this recording, or find its conversion kept, or measure its length": the direct
``ContentGenerator`` calls it inline, and a host runtime's content generator dispatches it as a leaf operation, an
activity on Temporal, since the step that needs it may run in workflow code, which does no I/O. The converted file is
written to storage here and only its URI goes back, so no recording's bytes cross a host runtime's boundary.

**What it does, by the assignment** (`pipelex.tools.audio_conversion.readable_audio` says where a conversion is kept):

- **No target: a measurement.** The recording is read and its length measured by the converter, which decodes it; the
  original goes back with its `duration_seconds` set, so a transcription model's length limit applies to it.
- **A target, for a model: a conversion kept.** An object at the conversion's key whose metadata names the same target
  is reused, whatever its converter's version; one a provider keeping no metadata holds is reused too, its length
  measured again. Otherwise the recording is read and converted, and the conversion written create-only with its
  version, its target and its length. A source in storage whose key beside it holds another object has its conversion
  kept under the run's storage scope instead, as a source outside storage does; the run's own key holding another
  object fails the step as a fault of the storage, `runtime.unexpected`, since only the runtime writes there.
- **A target, for speech: the step's output.** The model's speech is converted into the format the step asks for and
  stored as a generated file, which the step delivers with the text it speaks.

A source in storage is sized first, and one past `max_source_bytes` fails as too large without being read; a source at
a URL is fetched under the same limit, or the fetch's own cap when it is smaller; a local path or a data URL is read, and
the converter refuses it past its own size. Every refusal names the input the recording came from. Nothing is retried
here: the backend retries what its converter's answers say is worth a retry, and a busy converter is
`runtime.unavailable`, which the orchestrator may retry as it retries that code.
"""

import hashlib
import math
import time
from enum import StrEnum
from typing import NamedTuple

from pipelex.cogt.content_generation.assignment_models import AudioConversionAssignment
from pipelex.cogt.content_generation.generated_content_factory import GeneratedContentFactory
from pipelex.cogt.content_generation.read_authorization import authorize_assignment_reads
from pipelex.config import get_config
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.runtime_hub import get_optional_audio_converter, get_storage_provider
from pipelex.tools.audio_conversion.audio_converter_protocol import (
    AUDIO_METADATA_CONVERTER_VERSION,
    AUDIO_METADATA_DURATION_SECONDS,
    AUDIO_METADATA_TARGET,
    AudioConverterProtocol,
    AudioTarget,
    ConvertedAudio,
    MeasuredAudio,
)
from pipelex.tools.audio_conversion.exceptions import (
    AudioConversionError,
    AudioConverterMisconfiguredError,
    AudioTooLargeToConvertError,
    KeptAudioConflictError,
)
from pipelex.tools.audio_conversion.readable_audio import (
    AudioConversionPurpose,
    AudioOrigin,
    ReadableAudio,
    converted_audio_key_beside,
    scoped_converted_audio_key,
)
from pipelex.tools.document_conversion.exceptions import ConversionLimitKind
from pipelex.tools.misc.exceptions import RemoteFileTooLargeError
from pipelex.tools.misc.file_fetch_utils import fetching_for_input
from pipelex.tools.storage.exceptions import StorageFileNotFoundError
from pipelex.tools.storage.storage_provider_abstract import PIPELEX_STORAGE_SCHEME, StorageProviderAbstract
from pipelex.tools.uri.resolved_uri import ResolvedBase64DataUrl, ResolvedHttpUrl, ResolvedLocalPath, ResolvedPipelexStorage
from pipelex.tools.uri.uri_bytes import load_bytes_from_any_uri
from pipelex.tools.uri.uri_resolver import resolve_uri


class _KeptLookup(StrEnum):
    """What a conversion's key holds: nothing, the conversion into the step's target, or an object that is not that."""

    ABSENT = "absent"
    KEPT = "kept"
    FOREIGN = "foreign"


class _KeptAudioState(NamedTuple):
    lookup: _KeptLookup
    # The kept conversion's `converter-version`, None when it is not kept or its provider keeps no metadata.
    converter_version: str | None = None
    # Its `duration-seconds`, None when it is not kept, its provider keeps no metadata, or the value does not read.
    duration_seconds: float | None = None


async def readable_audio_of_recording(
    *, conversion_assignment: AudioConversionAssignment, generated_content_factory: GeneratedContentFactory
) -> ReadableAudio:
    """The recording a step reads or delivers in place of the one it has: converted, found kept, or measured.

    A step never dispatches this in a dry run, which converts and measures nothing, so there is no dry branch: the read
    scope is still authorized first, as every leaf does.

    Raises:
        UriReadRefusedError: The run's read scope does not allow reading the recording.
        AudioConverterMisconfiguredError: This process has no audio converter, though the step asked for one.
        AudioUnreadableByConverterError: The converter could not read the recording as audio.
        AudioTooLargeToConvertError: The recording is past `max_source_bytes` or the converter's size, or ran out of time.
        AudioConverterUnavailableError: The converter is busy or unreachable.
        AudioConverterAnswerError: The converter answered something that is not what it was asked for.
        KeptAudioConflictError: The run's own key, or the key a concurrent writer won, holds another object.
        RemoteFileFetchError: The recording could not be fetched.
    """
    authorize_assignment_reads(job_metadata=conversion_assignment.job_metadata, uri_references=conversion_assignment.referenced_uris())
    converter = get_optional_audio_converter()
    if converter is None:
        msg = (
            "A step asked for a recording to be converted or measured, and this process has no audio converter: "
            "set [runtime.audio_conversion] backend wherever the steps' leaves run."
        )
        raise AudioConverterMisconfiguredError(msg)
    job = _ConversionJob(
        converter=converter,
        storage_provider=get_storage_provider(),
        max_source_bytes=get_config().runtime.audio_conversion.max_source_bytes,
        assignment=conversion_assignment,
    )
    target = conversion_assignment.target
    if target is None:
        return await job.measured()
    match conversion_assignment.purpose:
        case AudioConversionPurpose.SPEECH_OUTPUT:
            return await job.converted_speech(target=target, generated_content_factory=generated_content_factory)
        case AudioConversionPurpose.MODEL_INPUT:
            return await job.converted_for_model(target=target)


class _ConversionJob:
    """One conversion or measurement, with what every step of it reads: the converter, the storage, the limit and the assignment."""

    def __init__(
        self,
        *,
        converter: AudioConverterProtocol,
        storage_provider: StorageProviderAbstract,
        max_source_bytes: int,
        assignment: AudioConversionAssignment,
    ) -> None:
        self._converter = converter
        self._storage_provider = storage_provider
        self._max_source_bytes = max_source_bytes
        self._assignment = assignment
        self._source: AudioContent = assignment.audio
        self._source_format: str | None = assignment.source_format.lower() if assignment.source_format else None
        self._input_name = assignment.input_name

    async def measured(self) -> ReadableAudio:
        """The original recording with its length measured."""
        source_bytes = await self._load_source()
        started_at = time.monotonic()
        measured = await self._measure(data=source_bytes, data_format=self._source_format)
        return ReadableAudio(
            audio=self._source.model_copy(update={"duration_seconds": measured.duration_seconds}),
            origin=AudioOrigin.MEASURED,
            source_format=self._source_format,
            target_label=None,
            converter_name=measured.converter_name,
            converter_version=measured.converter_version,
            conversion_seconds=time.monotonic() - started_at,
        )

    async def converted_speech(self, *, target: AudioTarget, generated_content_factory: GeneratedContentFactory) -> ReadableAudio:
        """The model's speech converted into `target` and stored as the step's output."""
        source_bytes = await self._load_source()
        started_at = time.monotonic()
        converted = await self._convert(data=source_bytes, target=target)
        conversion_seconds = time.monotonic() - started_at
        delivered = await generated_content_factory.make_converted_speech_content(
            storage_scope=self._assignment.job_metadata.run_metadata.storage_scope,
            data=converted.data,
            mime_type=target.mime_type,
            duration_seconds=converted.duration_seconds,
            speech=self._source,
        )
        return ReadableAudio(
            audio=delivered,
            origin=AudioOrigin.MADE,
            source_format=self._source_format,
            target_label=target.label,
            converter_name=converted.converter_name,
            converter_version=converted.converter_version,
            conversion_seconds=conversion_seconds,
        )

    async def converted_for_model(self, *, target: AudioTarget) -> ReadableAudio:
        """The recording converted into `target` for a model: found kept, or converted now and kept."""
        source_bytes: bytes
        match resolve_uri(self._source.url):
            case ResolvedPipelexStorage() as resolved_storage:
                beside_key = converted_audio_key_beside(
                    source_key=resolved_storage.storage_uri.removeprefix(PIPELEX_STORAGE_SCHEME),
                    target_label=target.label,
                    extension=target.target_format,
                )
                beside_state = await self._look_up_kept(key=beside_key, target=target)
                match beside_state.lookup:
                    case _KeptLookup.KEPT:
                        return await self._kept_readable_audio(key=beside_key, target=target, kept_state=beside_state)
                    case _KeptLookup.ABSENT:
                        source_bytes = await self._load_source()
                        return await self._convert_and_keep(source_bytes=source_bytes, key=beside_key, target=target)
                    case _KeptLookup.FOREIGN:
                        # Not this conversion, and conversions are written create-only: the run keeps its own under its scope.
                        source_bytes = await self._load_source()
            case ResolvedHttpUrl() | ResolvedLocalPath() | ResolvedBase64DataUrl():
                source_bytes = await self._load_source()

        scoped_key = scoped_converted_audio_key(
            storage_scope=self._assignment.job_metadata.run_metadata.storage_scope,
            source_sha256=hashlib.sha256(source_bytes).hexdigest(),
            source_format=self._source_format,
            target_label=target.label,
            extension=target.target_format,
        )
        scoped_state = await self._look_up_kept(key=scoped_key, target=target)
        match scoped_state.lookup:
            case _KeptLookup.KEPT:
                return await self._kept_readable_audio(key=scoped_key, target=target, kept_state=scoped_state)
            case _KeptLookup.FOREIGN:
                msg = f"The key a run keeps the conversion of input '{self._input_name}' under holds an object that is not that conversion."
                raise KeptAudioConflictError(msg)
            case _KeptLookup.ABSENT:
                return await self._convert_and_keep(source_bytes=source_bytes, key=scoped_key, target=target)

    async def _load_source(self) -> bytes:
        """The recording's bytes, refused past `max_source_bytes` before they are all read where the source allows it.

        Raises:
            AudioTooLargeToConvertError: The recording is past the limit.
            RemoteFileFetchError: The recording could not be fetched.
        """
        source_uri = self._source.url
        match resolve_uri(source_uri):
            case ResolvedPipelexStorage() as resolved_storage:
                source_size = await self._storage_provider.load_size(resolved_storage.storage_uri)
                if source_size > self._max_source_bytes:
                    msg = f"The recording is {source_size} bytes, past the {self._max_source_bytes} bytes a conversion takes: it was not read."
                    raise self._too_large(msg=msg, limit=self._max_source_bytes, size=source_size)
                return await self._storage_provider.load(resolved_storage.storage_uri)
            case ResolvedHttpUrl():
                try:
                    with fetching_for_input(input_name=self._input_name):
                        return await load_bytes_from_any_uri(source_uri, max_bytes=self._max_source_bytes)
                except RemoteFileTooLargeError as exc:
                    msg = (
                        f"The recording reaches {exc.size} bytes, past the {exc.limit} bytes a fetch for a conversion reads: it was not read in full."
                    )
                    raise self._too_large(msg=msg, limit=exc.limit, size=exc.size) from exc
            case ResolvedLocalPath() | ResolvedBase64DataUrl():
                # Neither is fetched: a local path is read under the run's read scope, and a data URL arrives inside the
                # request, which the server bounds. The converter refuses either past its own size.
                return await load_bytes_from_any_uri(source_uri)

    def _too_large(self, *, msg: str, limit: int, size: int) -> AudioTooLargeToConvertError:
        too_large = AudioTooLargeToConvertError(msg, format_key=self._source_format, limit_kind=ConversionLimitKind.BYTES, limit=limit, size=size)
        if self._input_name is not None:
            too_large.with_input(input_name=self._input_name)
        return too_large

    async def _convert(self, *, data: bytes, target: AudioTarget) -> ConvertedAudio:
        try:
            return await self._converter.convert_audio(data=data, source_format=self._source_format, target=target)
        except AudioConversionError as exc:
            if self._input_name is not None:
                exc.with_input(input_name=self._input_name)
            raise

    async def _measure(self, *, data: bytes, data_format: str | None) -> MeasuredAudio:
        try:
            return await self._converter.measure_audio(data=data, source_format=data_format)
        except AudioConversionError as exc:
            if self._input_name is not None:
                exc.with_input(input_name=self._input_name)
            raise

    async def _look_up_kept(self, *, key: str, target: AudioTarget) -> _KeptAudioState:
        """What a conversion's key holds, read from its metadata alone."""
        try:
            metadata = await self._storage_provider.load_metadata(_storage_uri(key=key))
        except StorageFileNotFoundError:
            return _KeptAudioState(lookup=_KeptLookup.ABSENT)
        if metadata is None:
            # The provider keeps no metadata: the conversion, of unknown version and length, which a plugin storage still reuses.
            return _KeptAudioState(lookup=_KeptLookup.KEPT)
        if metadata.get(AUDIO_METADATA_TARGET) != target.label:
            return _KeptAudioState(lookup=_KeptLookup.FOREIGN)
        return _KeptAudioState(
            lookup=_KeptLookup.KEPT,
            converter_version=metadata.get(AUDIO_METADATA_CONVERTER_VERSION),
            duration_seconds=_duration_of(raw_value=metadata.get(AUDIO_METADATA_DURATION_SECONDS)),
        )

    async def _kept_readable_audio(self, *, key: str, target: AudioTarget, kept_state: _KeptAudioState) -> ReadableAudio:
        """The conversion kept at `key`, its length measured again when its metadata does not say it."""
        uri = _storage_uri(key=key)
        duration_seconds = kept_state.duration_seconds
        if duration_seconds is None:
            kept_bytes = await self._storage_provider.load(uri)
            duration_seconds = (await self._measure(data=kept_bytes, data_format=target.target_format)).duration_seconds
        return ReadableAudio(
            audio=await self._converted_audio_content(uri=uri, target=target, duration_seconds=duration_seconds),
            origin=AudioOrigin.KEPT,
            source_format=self._source_format,
            target_label=target.label,
            converter_name=None,
            converter_version=kept_state.converter_version,
            conversion_seconds=None,
        )

    async def _convert_and_keep(self, *, source_bytes: bytes, key: str, target: AudioTarget) -> ReadableAudio:
        """Convert the recording and write the conversion create-only, with its version, its target and its length.

        Raises:
            KeptAudioConflictError: A concurrent writer won the key with an object that is not this conversion.
        """
        started_at = time.monotonic()
        converted = await self._convert(data=source_bytes, target=target)
        conversion_seconds = time.monotonic() - started_at
        is_stored = await self._storage_provider.store_if_absent(
            data=converted.data,
            key=key,
            content_type=target.mime_type,
            checksum_sha256_hex=hashlib.sha256(converted.data).hexdigest(),
            metadata={
                AUDIO_METADATA_CONVERTER_VERSION: converted.converter_version,
                AUDIO_METADATA_TARGET: target.label,
                AUDIO_METADATA_DURATION_SECONDS: repr(converted.duration_seconds),
            },
        )
        if not is_stored:
            # A concurrent writer kept the same conversion since the lookup: the step reads the stored one.
            winner_state = await self._look_up_kept(key=key, target=target)
            match winner_state.lookup:
                case _KeptLookup.KEPT:
                    return await self._kept_readable_audio(key=key, target=target, kept_state=winner_state)
                case _KeptLookup.FOREIGN | _KeptLookup.ABSENT:
                    msg = "A concurrent writer won the key of a recording's conversion with an object that is not that conversion."
                    raise KeptAudioConflictError(msg)
        return ReadableAudio(
            audio=await self._converted_audio_content(uri=_storage_uri(key=key), target=target, duration_seconds=converted.duration_seconds),
            origin=AudioOrigin.MADE,
            source_format=self._source_format,
            target_label=target.label,
            converter_name=converted.converter_name,
            converter_version=converted.converter_version,
            conversion_seconds=conversion_seconds,
        )

    async def _converted_audio_content(self, *, uri: str, target: AudioTarget, duration_seconds: float) -> AudioContent:
        """The `Audio` of a conversion: its URI and public link, its format, its length, and the source's name in the new format."""
        filename: str | None = None
        if source_filename := self._source.filename:
            filename = f"{source_filename.rpartition('.')[0] or source_filename}.{target.target_format}"
        return AudioContent(
            url=uri,
            public_url=await self._storage_provider.public_url(uri=uri),
            mime_type=target.mime_type,
            filename=filename,
            title=self._source.title,
            duration_seconds=duration_seconds,
            source_text=self._source.source_text,
        )


def _duration_of(*, raw_value: str | None) -> float | None:
    """A kept conversion's length, read from its metadata; None when it says none or nothing a length can be."""
    if raw_value is None:
        return None
    try:
        duration_seconds = float(raw_value)
    except ValueError:
        return None
    if not math.isfinite(duration_seconds) or duration_seconds < 0:
        return None
    return duration_seconds


def _storage_uri(*, key: str) -> str:
    return f"{PIPELEX_STORAGE_SCHEME}{key}"
