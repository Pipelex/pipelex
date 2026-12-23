"""Framework-agnostic leaf of a recording's conversion: the recording a step reads or delivers in place of the one it has.

Single home for "convert this recording, or find its conversion kept, or measure its length": the direct
``ContentGenerator`` calls it inline, and a host runtime's content generator dispatches it as a leaf operation, an
activity on Temporal, since the step that needs it may run in workflow code, which does no I/O. The converted file is
written to storage here and only its URI goes back, so no recording's bytes cross a host runtime's boundary.

**What it does, by the assignment** (`pipelex.tools.audio_conversion.readable_audio` says where a conversion is kept):

- **No target: a measurement.** The recording is read and its length measured by the converter, which decodes it; the
  original goes back with its `duration_seconds` set, so a transcription model's length limit applies to it. A
  recording the measurement cannot take, past `max_source_bytes` or one the converter cannot decode, goes back as it
  is, of unknown length, with a warning: the model reads it as it would with no converter, and its provider answers
  for it. A speech step's measurement (`purpose` `speech_output`, no target) is the same: the speech its model wrote
  goes back with its length, or of unknown length, and the step delivers it either way.
- **A target, for a model: a conversion kept.** The recording is read first, since a kept conversion is this
  recording's only when its metadata names the SHA-256 of the recording's bytes: a source in storage can be replaced
  at the same key, and its kept conversion would then speak for the recording it replaced. An object at the
  conversion's key whose metadata names the same target and the same source is reused, whatever its converter's
  version. Only a provider that keeps metadata and creates an object only when its key is free keeps a conversion
  beside its source: with one keeping no metadata nothing could tell which recording an object there was converted
  from, and with one whose create-only write is a lookup then a write, two runs racing on a source replaced between
  them could each be answered with the other's conversion. Under the run's storage scope the key itself names the
  source's SHA-256, so an object a provider keeping no metadata holds there is reused, its length measured again. A
  kept object whose length must be measured and that the converter
  cannot decode is not this conversion: beside a source in storage, the run then keeps its own under its storage
  scope, and under the run's own key, or won by a concurrent writer, it fails the step as a fault of the storage.
  Otherwise the recording is converted, and the conversion written create-only with its version, its target, its
  length and its source's SHA-256. A source in storage whose key beside it holds another object, the conversion of
  another target or of the recording the source replaced, has its conversion kept under the run's storage scope
  instead, as a source outside storage does; the run's own key holding another object fails the step as a fault of
  the storage, `runtime.unexpected`, since only the runtime writes there. A storage that chooses its own addresses
  (`StorageProviderAbstract.chooses_addresses`) keeps nothing at a key, so each step converts the recording, stores the
  conversion and reads it at the address it was given.
- **A target, for speech: the step's output.** The model's speech is converted into the format the step asks for and
  stored as a generated file, which the step delivers with the text it speaks. Speech the converter cannot read is the
  model's answer the runtime cannot use, `provider.response_invalid`, and speech too large or too slow to convert is
  `runtime.unexpected`: neither blames an input.

The source is read under `max_source_bytes` by the conversions' shared reader (`pipelex.tools.uri.conversion_source`): a
source in storage is sized first, and one past it fails as too large without being read; a source at a URL is fetched
under the same limit, or the fetch's own cap when it is smaller; a local path or a data URL is refused by its size
before it is read. A converter that answers a recording in another target than the one asked fails the step as a fault
of the converter, `runtime.unexpected`. Every refusal of a recording names the input it came from. Nothing is retried
here: the backend retries what its converter's answers say is worth a retry, and a busy converter is
`runtime.unavailable`, which the orchestrator may retry as it retries that code.
"""

import hashlib
import math
import time
from enum import StrEnum
from typing import NamedTuple

from mthds.protocol.problem.registry import CoreCode

from pipelex import log
from pipelex.cogt.content_generation.assignment_models import AudioConversionAssignment
from pipelex.cogt.content_generation.generated_content_factory import GeneratedContentFactory
from pipelex.cogt.content_generation.read_authorization import authorize_assignment_reads
from pipelex.config import get_config
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.runtime_hub import get_optional_audio_converter, get_storage_provider
from pipelex.tools.audio_conversion.audio_converter_protocol import (
    AUDIO_METADATA_CONVERTER_VERSION,
    AUDIO_METADATA_DURATION_SECONDS,
    AUDIO_METADATA_SOURCE_SHA256,
    AUDIO_METADATA_TARGET,
    AudioConverterProtocol,
    AudioTarget,
    ConvertedAudio,
    MeasuredAudio,
)
from pipelex.tools.audio_conversion.exceptions import (
    AudioConversionError,
    AudioConverterAnswerError,
    AudioConverterMisconfiguredError,
    AudioTooLargeToConvertError,
    AudioUnreadableByConverterError,
    KeptAudioConflictError,
    SpeechUnconvertibleError,
)
from pipelex.tools.audio_conversion.readable_audio import (
    AudioConversionPurpose,
    AudioOrigin,
    ReadableAudio,
    converted_audio_key_beside,
    scoped_converted_audio_key,
)
from pipelex.tools.document_conversion.exceptions import ConversionLimitKind
from pipelex.tools.log.error_fields import error_fields
from pipelex.tools.storage.exceptions import StorageFileNotFoundError
from pipelex.tools.storage.storage_provider_abstract import PIPELEX_STORAGE_SCHEME, StorageProviderAbstract
from pipelex.tools.uri.conversion_source import ConversionSourceTerms, load_conversion_source
from pipelex.tools.uri.resolved_uri import ResolvedBase64DataUrl, ResolvedHttpUrl, ResolvedLocalPath, ResolvedPipelexStorage
from pipelex.tools.uri.uri_resolver import resolve_uri

# How a refusal of the recording words it, and the setting of the conversion's own limit, which its advice names.
_SOURCE_TERMS = ConversionSourceTerms(
    subject="recording", conversion="a conversion", max_source_bytes_setting="[runtime.audio_conversion] max_source_bytes"
)


class _KeptLookup(StrEnum):
    """What a conversion's key holds: nothing, this recording's conversion into the step's target, or an object that is not that."""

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
        SpeechUnconvertibleError: The model's speech could not be converted into the format its step delivers.
        KeptAudioConflictError: The run's own key, or the key a concurrent writer won, holds another object, or a kept
            conversion the converter cannot decode.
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

    @property
    def _is_kept_beside_source(self) -> bool:
        """Whether a conversion of a source in storage may be kept beside it: only when the provider can vouch for what is there.

        An object beside a source is this recording's conversion only when its metadata names the recording's SHA-256,
        which a provider keeping no metadata cannot say, and only when no racing writer can replace it, which a provider
        whose create-only write is a lookup then a write cannot promise.
        """
        provider = self._storage_provider
        return provider.keeps_metadata and provider.creates_only_when_absent and not provider.chooses_addresses

    async def measured(self) -> ReadableAudio:
        """The original recording with its length measured; as it is, of unknown length, when the measurement cannot take it.

        A recording past `max_source_bytes`, or one the converter cannot decode, is what the model would read with no
        converter: it goes to the model as it is, whose provider answers for it, rather than failing the step here. Speech
        a step delivers as its model wrote it is measured the same way, and delivered of unknown length when it cannot be.
        """
        started_at = time.monotonic()
        try:
            source_bytes = await self._load_source()
            measured = await self._measure(data=source_bytes, data_format=self._source_format)
        except (AudioTooLargeToConvertError, AudioUnreadableByConverterError) as exc:
            log.warning(
                "A recording could not be measured, so its length stays unknown",
                fields={
                    "input_path": self._input_name,
                    "purpose": self._assignment.purpose,
                    "source_format": self._source_format,
                    **error_fields(exc=exc),
                },
            )
            return ReadableAudio(
                audio=self._source,
                origin=AudioOrigin.MEASURED,
                source_format=self._source_format,
                target_label=None,
                converter_name=self._converter.converter_name,
                converter_version=None,
                conversion_seconds=time.monotonic() - started_at,
            )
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
        """The model's speech converted into `target` and stored as the step's output.

        Raises:
            SpeechUnconvertibleError: The converter could not read the speech, `provider.response_invalid`, or it is past
                the converter's size or ran out of time, `runtime.unexpected`.
        """
        started_at = time.monotonic()
        try:
            source_bytes = await self._load_source()
            converted = await self._convert(data=source_bytes, target=target)
        except AudioUnreadableByConverterError as exc:
            msg = f"The converter could not read the speech its model wrote in the format '{self._source_format}': {exc.message}"
            raise SpeechUnconvertibleError(msg, format_key=self._source_format) from exc
        except AudioTooLargeToConvertError as exc:
            msg = f"The speech its model wrote could not be converted to {target.label} within the converter's limits: {exc.message}"
            raise SpeechUnconvertibleError(msg, format_key=self._source_format).with_error_code(CoreCode.RUNTIME_UNEXPECTED) from exc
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
        """The recording converted into `target` for a model: found kept, or converted now and kept.

        The recording is read before any lookup: a kept conversion is reused only when it names the SHA-256 of the
        recording's bytes, so a source replaced at the same key is converted again rather than read through the
        conversion of the recording it replaced.
        """
        source_bytes = await self._load_source()
        source_sha256 = hashlib.sha256(source_bytes).hexdigest()
        match resolve_uri(self._source.url):
            case ResolvedPipelexStorage() as resolved_storage if self._is_kept_beside_source:
                beside_key = converted_audio_key_beside(
                    source_key=resolved_storage.storage_uri.removeprefix(PIPELEX_STORAGE_SCHEME),
                    target_label=target.label,
                    extension=target.target_format,
                )
                beside_state = await self._look_up_kept(key=beside_key, target=target, source_sha256=source_sha256)
                match beside_state.lookup:
                    case _KeptLookup.KEPT:
                        try:
                            return await self._kept_readable_audio(
                                key=beside_key,
                                target=target,
                                kept_state=beside_state,
                                source_bytes=source_bytes,
                                undecodable_msg=f"The object kept beside input '{self._input_name}' as its conversion does not decode.",
                            )
                        except KeptAudioConflictError as exc:
                            # Not a conversion the step can read, and it cannot be replaced: the run keeps its own, as below.
                            log.warning(
                                "A kept recording does not decode, so the run keeps a conversion of its own",
                                fields={"input_path": self._input_name, "target": target.label, **error_fields(exc=exc)},
                            )
                    case _KeptLookup.ABSENT:
                        return await self._convert_and_keep(source_bytes=source_bytes, source_sha256=source_sha256, key=beside_key, target=target)
                    case _KeptLookup.FOREIGN:
                        # Not this recording's conversion, and conversions are written create-only: the run keeps its own
                        # under its scope.
                        pass
            case ResolvedPipelexStorage():
                # The provider cannot vouch for an object beside the source, keeping no metadata or no create-only write:
                # the conversion is kept under the run's storage scope, whose key names the source's SHA-256.
                pass
            case ResolvedHttpUrl() | ResolvedLocalPath() | ResolvedBase64DataUrl():
                # No key to stand beside: the conversion is kept under the run's storage scope.
                pass

        scoped_key = scoped_converted_audio_key(
            storage_scope=self._assignment.job_metadata.run_metadata.storage_scope,
            source_sha256=source_sha256,
            source_format=self._source_format,
            target_label=target.label,
            extension=target.target_format,
        )
        if self._storage_provider.chooses_addresses:
            # No conversion can be found at the key, which only names the one made now.
            return await self._convert_and_keep(source_bytes=source_bytes, source_sha256=source_sha256, key=scoped_key, target=target)
        scoped_state = await self._look_up_kept(key=scoped_key, target=target, source_sha256=source_sha256)
        match scoped_state.lookup:
            case _KeptLookup.KEPT:
                # Only the runtime writes the run's own key, and it cannot be replaced: an object there that does not
                # decode is a fault of the storage, not of the input, whose recording is not to be called damaged.
                return await self._kept_readable_audio(
                    key=scoped_key,
                    target=target,
                    kept_state=scoped_state,
                    source_bytes=source_bytes,
                    undecodable_msg=f"The conversion a run keeps for input '{self._input_name}' does not decode, and it cannot be replaced.",
                )
            case _KeptLookup.FOREIGN:
                msg = f"The key a run keeps the conversion of input '{self._input_name}' under holds an object that is not that conversion."
                raise KeptAudioConflictError(msg)
            case _KeptLookup.ABSENT:
                return await self._convert_and_keep(source_bytes=source_bytes, source_sha256=source_sha256, key=scoped_key, target=target)

    async def _load_source(self) -> bytes:
        """The recording's bytes, refused past `max_source_bytes` before they are all read where the source allows it.

        Raises:
            AudioTooLargeToConvertError: The recording is past the limit.
            RemoteFileFetchError: The recording could not be fetched.
        """
        return await load_conversion_source(
            source_uri=self._source.url,
            storage_provider=self._storage_provider,
            max_source_bytes=self._max_source_bytes,
            input_name=self._input_name,
            terms=_SOURCE_TERMS,
            too_large=self._too_large,
        )

    def _too_large(self, *, msg: str, limit: int, size: int) -> AudioTooLargeToConvertError:
        too_large = AudioTooLargeToConvertError(msg, format_key=self._source_format, limit_kind=ConversionLimitKind.BYTES, limit=limit, size=size)
        if self._input_name is not None:
            too_large.with_input(input_name=self._input_name)
        return too_large

    async def _convert(self, *, data: bytes, target: AudioTarget) -> ConvertedAudio:
        """The recording converted into `target`, the refusal naming its input.

        Raises:
            AudioConverterAnswerError: The converter answered a recording converted into another target.
        """
        try:
            converted = await self._converter.convert_audio(data=data, source_format=self._source_format, target=target)
        except AudioConversionError as exc:
            if self._input_name is not None:
                exc.with_input(input_name=self._input_name)
            raise
        if converted.target != target:
            msg = (
                f"The converter '{converted.converter_name}' answered a recording converted to {converted.target.label}, "
                f"not the {target.label} it was asked for."
            )
            raise AudioConverterAnswerError(msg)
        return converted

    async def _measure(self, *, data: bytes, data_format: str | None) -> MeasuredAudio:
        try:
            return await self._converter.measure_audio(data=data, source_format=data_format)
        except AudioConversionError as exc:
            if self._input_name is not None:
                exc.with_input(input_name=self._input_name)
            raise

    async def _look_up_kept(self, *, key: str, target: AudioTarget, source_sha256: str) -> _KeptAudioState:
        """What a conversion's key holds, read from its metadata alone: this recording's conversion into `target`, when
        its metadata names that target and the SHA-256 of this recording's bytes.
        """
        try:
            metadata = await self._storage_provider.load_metadata(_storage_uri(key=key))
        except StorageFileNotFoundError:
            return _KeptAudioState(lookup=_KeptLookup.ABSENT)
        if metadata is None:
            # The provider keeps no metadata, so this is the run's own key, which names the source's SHA-256 (a conversion
            # is kept beside a source only with a provider keeping metadata): the conversion, of unknown version and length.
            return _KeptAudioState(lookup=_KeptLookup.KEPT)
        if metadata.get(AUDIO_METADATA_TARGET) != target.label or metadata.get(AUDIO_METADATA_SOURCE_SHA256) != source_sha256:
            return _KeptAudioState(lookup=_KeptLookup.FOREIGN)
        return _KeptAudioState(
            lookup=_KeptLookup.KEPT,
            converter_version=metadata.get(AUDIO_METADATA_CONVERTER_VERSION),
            duration_seconds=_duration_of(raw_value=metadata.get(AUDIO_METADATA_DURATION_SECONDS)),
        )

    async def _kept_readable_audio(
        self, *, key: str, target: AudioTarget, kept_state: _KeptAudioState, source_bytes: bytes, undecodable_msg: str
    ) -> ReadableAudio:
        """The conversion kept at `key`, its length measured again when its metadata does not say it.

        The kept object is measured when it is within the converter's size, and the measurement names no input: a kept
        object the converter cannot decode is the storage's, not the caller's, and fails as `KeptAudioConflictError`
        with `undecodable_msg`, which a caller beside a source answers by keeping its own conversion. A kept object
        past that size, which a lossless conversion of a recording within it can be, is never read, and one whose
        measurement ran out of time or that the converter refuses as too large is not held against it: its length is
        its source's, measured on `source_bytes`, and a refusal of that measurement is the recording's, raised as it is.

        Raises:
            KeptAudioConflictError: The converter cannot decode the kept object.
            AudioUnreadableByConverterError: The converter cannot decode the source measured in place of the kept object.
            AudioTooLargeToConvertError: The source measured in place of the kept object is past the converter's size or
                ran out of time.
        """
        uri = _storage_uri(key=key)
        duration_seconds = kept_state.duration_seconds
        if duration_seconds is None:
            # Read under the converter's size, so an object of any size at the key is never read whole into memory.
            capped = await self._storage_provider.load_with_metadata_capped(uri, max_bytes=self._max_source_bytes)
            measured: MeasuredAudio | None = None
            if capped.stored is not None:
                try:
                    measured = await self._converter.measure_audio(data=capped.stored.data, source_format=target.target_format)
                except AudioUnreadableByConverterError as exc:
                    raise KeptAudioConflictError(undecodable_msg) from exc
                except AudioTooLargeToConvertError as exc:
                    # Its decoding ran out of time, or the converter takes less than it: that says nothing against the
                    # kept object, and a conversion keeps its source's length, so the source is measured instead.
                    log.info(
                        "A kept conversion could not be measured, so its source is measured",
                        fields={"input_path": self._input_name, "target": target.label, **error_fields(exc=exc)},
                    )
            else:
                # Past the converter's size, as a lossless conversion can be while its source is within it: a conversion
                # keeps its source's length, so the source is measured instead.
                log.info(
                    "A kept conversion is too large to measure, so its source is measured",
                    fields={"input_path": self._input_name, "target": target.label, "kept_size": capped.size},
                )
            if measured is None:
                measured = await self._measure(data=source_bytes, data_format=self._source_format)
            duration_seconds = measured.duration_seconds
        return ReadableAudio(
            audio=await self._converted_audio_content(uri=uri, target=target, duration_seconds=duration_seconds),
            origin=AudioOrigin.KEPT,
            source_format=self._source_format,
            target_label=target.label,
            converter_name=None,
            converter_version=kept_state.converter_version,
            conversion_seconds=None,
        )

    async def _convert_and_keep(self, *, source_bytes: bytes, source_sha256: str, key: str, target: AudioTarget) -> ReadableAudio:
        """Convert the recording and write the conversion create-only, with its version, its target, its length and its source's SHA-256.

        A storage that chooses its addresses stores it at one of its own instead, which the result names.

        Raises:
            KeptAudioConflictError: A concurrent writer won the key with an object that is not this conversion, or that
                the converter cannot decode.
        """
        started_at = time.monotonic()
        converted = await self._convert(data=source_bytes, target=target)
        conversion_seconds = time.monotonic() - started_at
        converted_sha256 = hashlib.sha256(converted.data).hexdigest()
        metadata = {
            AUDIO_METADATA_CONVERTER_VERSION: converted.converter_version,
            AUDIO_METADATA_TARGET: target.label,
            AUDIO_METADATA_DURATION_SECONDS: repr(converted.duration_seconds),
            AUDIO_METADATA_SOURCE_SHA256: source_sha256,
        }
        if self._storage_provider.chooses_addresses:
            is_stored = True
            uri = await self._storage_provider.store(
                data=converted.data, key=key, content_type=target.mime_type, checksum_sha256_hex=converted_sha256, metadata=metadata
            )
        else:
            uri = _storage_uri(key=key)
            is_stored = await self._storage_provider.store_if_absent(
                data=converted.data, key=key, content_type=target.mime_type, checksum_sha256_hex=converted_sha256, metadata=metadata
            )
        if not is_stored:
            # A concurrent writer kept the same conversion since the lookup: the step reads the stored one.
            winner_state = await self._look_up_kept(key=key, target=target, source_sha256=source_sha256)
            msg = "A concurrent writer won the key of a recording's conversion with an object that is not that conversion."
            match winner_state.lookup:
                case _KeptLookup.KEPT:
                    return await self._kept_readable_audio(
                        key=key, target=target, kept_state=winner_state, source_bytes=source_bytes, undecodable_msg=msg
                    )
                case _KeptLookup.FOREIGN | _KeptLookup.ABSENT:
                    raise KeptAudioConflictError(msg)
        return ReadableAudio(
            audio=await self._converted_audio_content(uri=uri, target=target, duration_seconds=converted.duration_seconds),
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
