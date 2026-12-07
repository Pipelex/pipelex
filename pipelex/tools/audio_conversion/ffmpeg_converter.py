"""The `ffmpeg` backend: FFmpeg run on this machine, once per conversion or measurement, in a temporary directory of its own.

It is for a developer's machine and the tests. It is no isolation boundary: FFmpeg reads the recording with the rights
of the process that runs it, and parses hostile containers with whatever build the machine has, so a server reading
other people's recordings uses an isolated converter, as the hosted plane does with its converter service.

What it limits all the same: the recording is read from a local file only (`-protocol_whitelist file`), and its
demuxer is named from its format key rather than guessed, so a playlist or a concatenation list, which can name other
files or addresses, is never opened as one. A recording of unknown format is refused. The process runs in a process
group of its own, killed at the timeout. What it writes is bounded by `max_output_bytes` (`-fs`), so a conversion never
fills the disk, and a conversion that passes that size is refused as too large rather than handed on truncated. The
bound is its own, not `max_source_bytes`, since a lossless target such as WAV writes many times the bytes of the
compressed recording it converts.

The length of the sound is measured by decoding it, FFmpeg's `-progress` report of the time it reached, so it is the
sound that is there whatever the container's header claims.
"""

import asyncio
import contextlib
import os
import shutil
import signal
import sys
import tempfile
from collections.abc import AsyncGenerator
from pathlib import Path
from time import monotonic
from typing import Final, NamedTuple

from typing_extensions import override

from pipelex import log
from pipelex.tools.audio_conversion.audio_converter_protocol import (
    AudioConverterProtocol,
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
)
from pipelex.tools.document_conversion.converter_version_cache import ConverterVersionCache
from pipelex.tools.document_conversion.exceptions import ConversionLimitKind

FFMPEG_CONVERTER_NAME = "ffmpeg"

# The FFmpeg demuxer that reads each audio format key: named, never guessed, so no file is opened as a playlist.
FFMPEG_DEMUXER_BY_FORMAT_KEY: Final[dict[str, str]] = {
    "wav": "wav",
    "mp3": "mp3",
    "flac": "flac",
    "ogg": "ogg",
    "m4a": "mov",
    "aac": "aac",
    "aiff": "aiff",
    "caf": "caf",
    "webm": "matroska",
    "mka": "matroska",
    "wma": "asf",
    "3gp": "mov",
    "3g2": "mov",
    "amr": "amr",
}

# How much of FFmpeg's error output a failure quotes in the operator's diagnostics.
_OUTPUT_EXCERPT_CHARS = 500
# The key of FFmpeg's `-progress` report that holds the time the decoding reached, in microseconds.
_PROGRESS_TIME_KEY = "out_time_us"
_MICROSECONDS_PER_SECOND = 1_000_000
# What FFmpeg's error output says when its build lacks the encoder a target needs, across the versions it words it in.
_MISSING_ENCODER_MARKERS: Final[tuple[str, ...]] = ("Unknown encoder", "Encoder not found", "Error selecting an encoder")
# What FFmpeg's error output says when the machine, not the recording, stops it writing.
_MACHINE_FAULT_MARKERS: Final[tuple[str, ...]] = ("No space left on device",)
_SOURCE_STEM = "source"
_OUTPUT_STEM = "converted"


class _FfmpegRun(NamedTuple):
    """How a run of FFmpeg ended: its exit code, its standard output, and its standard error."""

    return_code: int
    output: str
    error_output: str


def ffmpeg_codec_arguments(*, target: AudioTarget) -> list[str]:
    """The arguments that encode `target`: its channels, sample rate, codec, bitrate and container."""
    arguments = ["-ac", str(target.channels), "-ar", str(target.sample_rate)]
    match target.target_format:
        case AudioTargetFormat.OGG:
            arguments += ["-c:a", "libopus"]
        case AudioTargetFormat.MP3:
            arguments += ["-c:a", "libmp3lame"]
        case AudioTargetFormat.WAV:
            arguments += ["-c:a", "pcm_s16le"]
        case AudioTargetFormat.FLAC:
            arguments += ["-c:a", "flac"]
    if target.bitrate_kbps is not None:
        arguments += ["-b:a", f"{target.bitrate_kbps}k"]
    arguments += ["-f", target.target_format]
    return arguments


def progress_duration_seconds(*, progress_output: str) -> float | None:
    """The time FFmpeg's `-progress` report says the decoding reached, in seconds; None when it says none."""
    duration_seconds: float | None = None
    for line in progress_output.splitlines():
        key, separator, value = line.strip().partition("=")
        if not separator or key != _PROGRESS_TIME_KEY:
            continue
        try:
            microseconds = int(value)
        except ValueError:
            # FFmpeg writes `N/A` before it has decoded anything.
            continue
        if microseconds >= 0:
            duration_seconds = microseconds / _MICROSECONDS_PER_SECOND
    return duration_seconds


def ffmpeg_version_of(*, version_output: str) -> str | None:
    """The version `ffmpeg -version` names on its first line, `ffmpeg version 7.1.1 Copyright …`; None when it names none."""
    first_line = next((line.strip() for line in version_output.splitlines() if line.strip()), "")
    words = first_line.split()
    if len(words) >= 3 and words[0] == "ffmpeg" and words[1] == "version":
        return words[2]
    return None


class FfmpegConverter(AudioConverterProtocol):
    """Converts and measures recordings with the `ffmpeg` executable at `binary_path`."""

    def __init__(self, *, binary_path: Path, timeout_seconds: float, max_source_bytes: int, max_output_bytes: int) -> None:
        """Set up the backend; FFmpeg is first run by the first conversion, measurement or version request.

        Args:
            binary_path: The `ffmpeg` executable, already found, as an absolute path.
            timeout_seconds: How long one run may last before its process group is killed.
            max_source_bytes: The largest recording handed to FFmpeg; a larger one is refused before anything runs.
            max_output_bytes: The most FFmpeg writes in one conversion; a conversion that passes it is refused as too large.
        """
        self._binary_path = binary_path
        self._timeout_seconds = timeout_seconds
        self._max_source_bytes = max_source_bytes
        self._max_output_bytes = max_output_bytes
        self._version_cache = ConverterVersionCache()

    @property
    @override
    def converter_name(self) -> str:
        return FFMPEG_CONVERTER_NAME

    @property
    def binary_path(self) -> Path:
        """The `ffmpeg` executable this backend runs."""
        return self._binary_path

    async def get_converter_version(self) -> str:
        """The version `ffmpeg -version` names, asked once and kept, which every conversion this backend makes is stamped with.

        Raises:
            AudioConverterUnavailableError: FFmpeg could not be started, or named no version.
        """
        return await self._version_cache.get_or_fetch(fetch=self._fetch_version)

    async def _fetch_version(self) -> str:
        async with _temporary_work_dir() as work_dir:
            outcome = await self._run(arguments=["-version"], work_dir=work_dir)
        if outcome is None:
            msg = f"ffmpeg did not name its version within {self._timeout_seconds:.0f} seconds."
            raise AudioConverterUnavailableError(msg)
        version = ffmpeg_version_of(version_output=outcome.output)
        if outcome.return_code != 0 or version is None:
            msg = f"ffmpeg did not name its version: exit code {outcome.return_code}, output {outcome.output[:_OUTPUT_EXCERPT_CHARS]!r}."
            raise AudioConverterUnavailableError(msg)
        return version

    @override
    async def convert_audio(self, *, data: bytes, source_format: str | None, target: AudioTarget) -> ConvertedAudio:
        demuxer = self._checked_demuxer(data=data, source_format=source_format)
        converter_version = await self.get_converter_version()
        async with _temporary_work_dir() as work_dir:
            source_path = work_dir / f"{_SOURCE_STEM}.{source_format}"
            output_path = work_dir / f"{_OUTPUT_STEM}.{target.target_format}"
            await _write_source(path=source_path, data=data)
            started = monotonic()
            outcome = await self._run(
                arguments=[
                    *self._input_arguments(demuxer=demuxer, source_path=source_path),
                    # The first audio stream alone, with no video, subtitle, data or metadata carried over.
                    "-map",
                    "0:a:0",
                    "-vn",
                    "-sn",
                    "-dn",
                    "-map_metadata",
                    "-1",
                    *ffmpeg_codec_arguments(target=target),
                    # The output has its own bound: FFmpeg stops writing once the file reaches it, and exits as if it
                    # finished. The bound is one byte past the limit, so a whole conversion of exactly the limit is kept.
                    "-fs",
                    str(self._max_output_bytes + 1),
                    "-y",
                    str(output_path),
                ],
                work_dir=work_dir,
            )
            elapsed = monotonic() - started
            self._refuse_failed_run(outcome=outcome, elapsed=elapsed, source_format=source_format)
            output_size = await asyncio.to_thread(_size_if_written, path=output_path)
            if output_size is not None and output_size > self._max_output_bytes:
                # `-fs` stops the file once it reaches its bound and exits 0: a file past the limit is not the whole conversion.
                msg = (
                    f"The conversion of a {source_format} recording to {target.label} passes {output_size} bytes, "
                    f"the limit of {self._max_output_bytes} bytes set in [runtime.audio_conversion.ffmpeg] max_output_bytes: it was not kept."
                )
                raise AudioTooLargeToConvertError(
                    msg, format_key=source_format, limit_kind=ConversionLimitKind.BYTES, limit=self._max_output_bytes, size=output_size
                )
            converted_bytes = await asyncio.to_thread(_read_if_written, path=output_path)
        if not converted_bytes:
            msg = f"ffmpeg wrote no {target.target_format} file from a {source_format} recording."
            raise AudioUnreadableByConverterError(msg, format_key=source_format)
        duration_seconds = progress_duration_seconds(progress_output=outcome.output if outcome else "")
        if duration_seconds is None:
            measured = await self.measure_audio(data=converted_bytes, source_format=target.target_format)
            duration_seconds = measured.duration_seconds
        log.debug(f"Converted a {source_format} recording to {target.label} with ffmpeg in {elapsed:.1f} seconds")
        return ConvertedAudio(
            data=converted_bytes,
            target=target,
            duration_seconds=duration_seconds,
            converter_name=FFMPEG_CONVERTER_NAME,
            converter_version=converter_version,
        )

    @override
    async def measure_audio(self, *, data: bytes, source_format: str | None) -> MeasuredAudio:
        demuxer = self._checked_demuxer(data=data, source_format=source_format)
        converter_version = await self.get_converter_version()
        async with _temporary_work_dir() as work_dir:
            source_path = work_dir / f"{_SOURCE_STEM}.{source_format}"
            await _write_source(path=source_path, data=data)
            started = monotonic()
            outcome = await self._run(
                arguments=[*self._input_arguments(demuxer=demuxer, source_path=source_path), "-map", "0:a:0", "-f", "null", "-"],
                work_dir=work_dir,
            )
            elapsed = monotonic() - started
            self._refuse_failed_run(outcome=outcome, elapsed=elapsed, source_format=source_format)
        duration_seconds = progress_duration_seconds(progress_output=outcome.output if outcome else "")
        if duration_seconds is None:
            # FFmpeg reaches no time when the stream holds no sample, such as a WAV that is only its header: a recording
            # holding no sound, which the protocol refuses as unreadable.
            msg = f"ffmpeg decoded no sound from the {source_format} recording: it holds no audio samples."
            raise AudioUnreadableByConverterError(msg, format_key=source_format)
        return MeasuredAudio(duration_seconds=duration_seconds, converter_name=FFMPEG_CONVERTER_NAME, converter_version=converter_version)

    def _checked_demuxer(self, *, data: bytes, source_format: str | None) -> str:
        """The demuxer that reads `source_format`, once the recording is known to be within the size this backend takes.

        Raises:
            AudioTooLargeToConvertError: The recording is past `max_source_bytes`.
            AudioUnreadableByConverterError: The recording's format is unknown, or not an audio format this backend reads.
        """
        if len(data) > self._max_source_bytes:
            msg = f"The recording of {len(data)} bytes is past the converter's limit of {self._max_source_bytes} bytes: it was not converted."
            raise AudioTooLargeToConvertError(
                msg, format_key=source_format, limit_kind=ConversionLimitKind.BYTES, limit=self._max_source_bytes, size=len(data)
            )
        demuxer = FFMPEG_DEMUXER_BY_FORMAT_KEY.get(source_format.lower()) if source_format else None
        if demuxer is None:
            msg = f"The recording's format '{source_format or 'unknown'}' is not one this converter reads."
            raise AudioUnreadableByConverterError(msg, format_key=source_format)
        return demuxer

    def _input_arguments(self, *, demuxer: str, source_path: Path) -> list[str]:
        return [
            "-nostdin",
            "-hide_banner",
            "-nostats",
            "-loglevel",
            "error",
            "-progress",
            "pipe:1",
            "-protocol_whitelist",
            "file",
            "-f",
            demuxer,
            "-i",
            str(source_path),
        ]

    def _refuse_failed_run(self, *, outcome: _FfmpegRun | None, elapsed: float, source_format: str | None) -> None:
        """Raise what a run that was killed, or that failed, means for the recording.

        A failure FFmpeg's error output names as the machine's, an encoder this build lacks or a disk that is full, is not
        the recording's: it is raised as the runtime's own fault, so a valid recording is never blamed for it.

        Raises:
            AudioTooLargeToConvertError: The run was killed at its timeout.
            AudioConverterMisconfiguredError: This FFmpeg build lacks the encoder the target needs.
            AudioConverterAnswerError: FFmpeg could not write its output, the machine's disk being full.
            AudioUnreadableByConverterError: FFmpeg exited with any other error, which it does for a file it cannot read as audio.
        """
        if outcome is None:
            msg = f"The conversion ran past its time limit of {self._timeout_seconds:.0f} seconds: ffmpeg was killed."
            raise AudioTooLargeToConvertError(
                msg, format_key=source_format, limit_kind=ConversionLimitKind.SECONDS, limit=round(self._timeout_seconds), size=round(elapsed)
            )
        if outcome.return_code != 0:
            error_excerpt = outcome.error_output[-_OUTPUT_EXCERPT_CHARS:]
            if any(marker in outcome.error_output for marker in _MISSING_ENCODER_MARKERS):
                msg = (
                    f"The ffmpeg at {self._binary_path} lacks an encoder this conversion needs (exit code {outcome.return_code}, "
                    f"{error_excerpt!r}): install an FFmpeg build with libopus and libmp3lame."
                )
                raise AudioConverterMisconfiguredError(msg)
            if any(marker in outcome.error_output for marker in _MACHINE_FAULT_MARKERS):
                msg = f"ffmpeg could not write its output on this machine: exit code {outcome.return_code}, {error_excerpt!r}."
                raise AudioConverterAnswerError(msg)
            msg = f"ffmpeg could not read the {source_format} recording: exit code {outcome.return_code}, {error_excerpt!r}."
            raise AudioUnreadableByConverterError(msg, format_key=source_format)

    async def _run(self, *, arguments: list[str], work_dir: Path) -> _FfmpegRun | None:
        """Run FFmpeg in `work_dir`, how it ended, or None when it was killed at the timeout.

        The process group is killed and reaped whenever the run ends with the process still alive: at the timeout, and
        when the task awaiting it is cancelled, so no FFmpeg outlives its caller.

        Raises:
            AudioConverterUnavailableError: The executable could not be started.
        """
        try:
            process = await asyncio.create_subprocess_exec(
                str(self._binary_path),
                *arguments,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=work_dir,
                start_new_session=True,
            )
        except OSError as exc:
            msg = f"ffmpeg could not be started: {type(exc).__name__}."
            raise AudioConverterUnavailableError(msg) from exc
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=self._timeout_seconds)
        except TimeoutError:
            return None
        finally:
            if process.returncode is None:
                _kill_process_group(process=process)
                # Shielded, so a second cancellation does not leave the killed process unreaped.
                await asyncio.shield(process.wait())
        return _FfmpegRun(
            return_code=process.returncode if process.returncode is not None else -1,
            output=stdout.decode("utf-8", errors="replace") if stdout else "",
            error_output=stderr.decode("utf-8", errors="replace") if stderr else "",
        )


@contextlib.asynccontextmanager
async def _temporary_work_dir() -> AsyncGenerator[Path, None]:
    """A temporary directory of one run, made and removed in a worker thread, removed however the work ends.

    Raises:
        AudioConverterAnswerError: The machine could not make the directory, such as a full or unwritable temporary filesystem.
    """
    try:
        work_dir = Path(await asyncio.to_thread(tempfile.mkdtemp, prefix="pipelex-ffmpeg-"))
    except OSError as exc:
        msg = f"ffmpeg's temporary directory could not be made: {exc}"
        raise AudioConverterAnswerError(msg) from exc
    try:
        yield work_dir
    finally:
        # Shielded, so a cancelled conversion still leaves no directory behind.
        await asyncio.shield(asyncio.to_thread(shutil.rmtree, work_dir, ignore_errors=True))


async def _write_source(*, path: Path, data: bytes) -> None:
    """Write the recording FFmpeg reads into the run's temporary directory, in a worker thread.

    Raises:
        AudioConverterAnswerError: The machine could not write it, such as a full or unwritable temporary filesystem.
    """
    try:
        await asyncio.to_thread(path.write_bytes, data)
    except OSError as exc:
        msg = f"The recording ffmpeg reads could not be written to its temporary directory: {exc}"
        raise AudioConverterAnswerError(msg) from exc


def _size_if_written(*, path: Path) -> int | None:
    """The size of the file FFmpeg wrote, or None when it wrote none.

    Raises:
        AudioConverterAnswerError: The machine could not read the file's size.
    """
    try:
        if not path.is_file():
            return None
        return path.stat().st_size
    except OSError as exc:
        msg = f"The size of the file ffmpeg wrote could not be read: {exc}"
        raise AudioConverterAnswerError(msg) from exc


def _read_if_written(*, path: Path) -> bytes | None:
    """The file FFmpeg wrote, or None when it wrote none.

    Raises:
        AudioConverterAnswerError: The machine could not read the file.
    """
    try:
        if not path.is_file():
            return None
        return path.read_bytes()
    except OSError as exc:
        msg = f"The file ffmpeg wrote could not be read: {exc}"
        raise AudioConverterAnswerError(msg) from exc


def _kill_process_group(*, process: asyncio.subprocess.Process) -> None:
    """Kill the process and every process it started, in the process group `start_new_session` gave it."""
    if sys.platform == "win32":
        process.kill()
        return
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
