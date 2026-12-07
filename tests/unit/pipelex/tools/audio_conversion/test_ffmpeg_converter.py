import sys
from pathlib import Path

import pytest
from pytest_mock import MockerFixture

from pipelex.tools.audio_conversion.audio_converter_protocol import AudioTarget, AudioTargetFormat
from pipelex.tools.audio_conversion.exceptions import (
    AudioConverterAnswerError,
    AudioConverterMisconfiguredError,
    AudioTooLargeToConvertError,
    AudioUnreadableByConverterError,
)
from pipelex.tools.audio_conversion.ffmpeg_converter import (
    FfmpegConverter,
    _FfmpegRun,  # pyright: ignore[reportPrivateUsage]
    ffmpeg_codec_arguments,
    ffmpeg_version_of,
    progress_duration_seconds,
)
from pipelex.tools.document_conversion.exceptions import ConversionLimitKind

OGG_TARGET = AudioTarget.for_transcription(target_format=AudioTargetFormat.OGG)


def _fake_ffmpeg(*, tmp_path: Path, script: str) -> Path:
    """An executable answering `-version` like FFmpeg, and running `script` for anything else."""
    binary = tmp_path / "ffmpeg"
    binary.write_text(f'#!/bin/sh\nif [ "$1" = "-version" ]; then echo "ffmpeg version 7.1.1 Copyright"; exit 0; fi\n{script}\n')
    binary.chmod(0o755)
    return binary


@pytest.mark.asyncio(loop_scope="class")
class TestFfmpegConverter:
    @pytest.mark.parametrize(
        ("target", "expected"),
        [
            (OGG_TARGET, ["-ac", "1", "-ar", "16000", "-c:a", "libopus", "-b:a", "16k", "-f", "ogg"]),
            (
                AudioTarget.for_transcription(target_format=AudioTargetFormat.MP3),
                ["-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "32k", "-f", "mp3"],
            ),
            (AudioTarget.for_speech(target_format=AudioTargetFormat.WAV), ["-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le", "-f", "wav"]),
            (AudioTarget.for_transcription(target_format=AudioTargetFormat.FLAC), ["-ac", "1", "-ar", "16000", "-c:a", "flac", "-f", "flac"]),
        ],
        ids=["ogg", "mp3", "wav", "flac"],
    )
    async def test_the_codec_arguments_of_each_target(self, target: AudioTarget, expected: list[str]) -> None:
        assert ffmpeg_codec_arguments(target=target) == expected

    @pytest.mark.parametrize(
        ("progress_output", "expected"),
        [
            ("out_time_us=N/A\nprogress=continue\nout_time_us=1500000\nout_time_us=7520000\nprogress=end\n", 7.52),
            ("out_time_us=N/A\nprogress=end\n", None),
            ("", None),
        ],
        ids=["last-time", "never-decoded", "silent"],
    )
    async def test_the_length_read_from_the_progress_report(self, progress_output: str, expected: float | None) -> None:
        assert progress_duration_seconds(progress_output=progress_output) == expected

    @pytest.mark.parametrize(
        ("version_output", "expected"),
        [("ffmpeg version 7.1.1 Copyright (c) 2000-2025\nbuilt with clang", "7.1.1"), ("something else", None), ("", None)],
        ids=["named", "foreign", "empty"],
    )
    async def test_the_version_read_from_its_banner(self, version_output: str, expected: str | None) -> None:
        assert ffmpeg_version_of(version_output=version_output) == expected

    async def test_a_recording_past_the_size_is_refused_before_ffmpeg_runs(self, tmp_path: Path) -> None:
        converter = FfmpegConverter(binary_path=tmp_path / "never-run", timeout_seconds=5, max_source_bytes=4, max_output_bytes=100_000_000)

        with pytest.raises(AudioTooLargeToConvertError) as raised:
            await converter.convert_audio(data=b"12345", source_format="m4a", target=OGG_TARGET)

        assert (raised.value.limit, raised.value.size) == (4, 5)

    @pytest.mark.parametrize("source_format", [None, "m3u", "pdf"], ids=["unknown", "playlist", "not-audio"])
    async def test_a_format_it_does_not_read_is_refused_before_ffmpeg_runs(self, tmp_path: Path, source_format: str | None) -> None:
        converter = FfmpegConverter(binary_path=tmp_path / "never-run", timeout_seconds=5, max_source_bytes=1_000, max_output_bytes=100_000_000)

        with pytest.raises(AudioUnreadableByConverterError):
            await converter.measure_audio(data=b"bytes", source_format=source_format)

    @pytest.mark.skipif(sys.platform == "win32", reason="The fake FFmpeg is a POSIX shell script")
    async def test_ffmpeg_failing_on_a_recording_is_refused_as_unreadable(self, tmp_path: Path) -> None:
        binary = _fake_ffmpeg(tmp_path=tmp_path, script='echo "Invalid data found when processing input" >&2; exit 1')
        converter = FfmpegConverter(binary_path=binary, timeout_seconds=5, max_source_bytes=1_000, max_output_bytes=100_000_000)

        with pytest.raises(AudioUnreadableByConverterError) as raised:
            await converter.convert_audio(data=b"not audio", source_format="m4a", target=OGG_TARGET)

        assert "Invalid data found" in str(raised.value)

    @pytest.mark.skipif(sys.platform == "win32", reason="The fake FFmpeg is a POSIX shell script")
    @pytest.mark.parametrize(
        ("error_output", "expected_error"),
        [
            ("Unknown encoder 'libopus'", AudioConverterMisconfiguredError),
            ("[aost#0:0 @ 0x1] Encoder not found", AudioConverterMisconfiguredError),
            ("Error selecting an encoder", AudioConverterMisconfiguredError),
            ("Error writing trailer: No space left on device", AudioConverterAnswerError),
        ],
        ids=["unknown-encoder", "encoder-not-found", "no-encoder-selected", "disk-full"],
    )
    async def test_ffmpeg_failing_on_the_machine_blames_no_recording(
        self, tmp_path: Path, error_output: str, expected_error: type[Exception]
    ) -> None:
        binary = _fake_ffmpeg(tmp_path=tmp_path, script=f'echo "{error_output}" >&2; exit 1')
        converter = FfmpegConverter(binary_path=binary, timeout_seconds=5, max_source_bytes=1_000, max_output_bytes=100_000_000)

        with pytest.raises(expected_error) as raised:
            await converter.convert_audio(data=b"a valid recording", source_format="m4a", target=OGG_TARGET)

        assert not isinstance(raised.value, AudioUnreadableByConverterError)

    @pytest.mark.skipif(sys.platform == "win32", reason="The fake FFmpeg is a POSIX shell script")
    @pytest.mark.parametrize("failing_call", ["tempfile.mkdtemp", "pathlib.Path.write_bytes"], ids=["work-dir", "source-write"])
    @pytest.mark.parametrize("operation", ["convert", "measure"])
    async def test_a_full_temporary_filesystem_blames_no_recording(
        self, mocker: MockerFixture, tmp_path: Path, failing_call: str, operation: str
    ) -> None:
        """The machine failing to write FFmpeg's files is the converter's fault, typed, never a raw `OSError`."""
        binary = _fake_ffmpeg(tmp_path=tmp_path, script='printf "out_time_us=1000000\\nprogress=end\\n"; exit 0')
        converter = FfmpegConverter(binary_path=binary, timeout_seconds=5, max_source_bytes=1_000, max_output_bytes=100_000_000)
        await converter.get_converter_version()
        mocker.patch(failing_call, side_effect=OSError(28, "No space left on device"))

        work = (
            converter.convert_audio(data=b"a valid recording", source_format="m4a", target=OGG_TARGET)
            if operation == "convert"
            else converter.measure_audio(data=b"a valid recording", source_format="wav")
        )

        with pytest.raises(AudioConverterAnswerError) as raised:
            await work

        assert isinstance(raised.value.__cause__, OSError)

    @pytest.mark.skipif(sys.platform == "win32", reason="The fake FFmpeg is a POSIX shell script")
    async def test_a_recording_holding_no_sound_is_refused_as_unreadable(self, tmp_path: Path) -> None:
        """FFmpeg decodes a WAV that is only its header without error, and reaches no time: the recording holds no sound."""
        binary = _fake_ffmpeg(tmp_path=tmp_path, script='printf "out_time_us=N/A\\nprogress=end\\n"; exit 0')
        converter = FfmpegConverter(binary_path=binary, timeout_seconds=5, max_source_bytes=1_000, max_output_bytes=100_000_000)

        with pytest.raises(AudioUnreadableByConverterError) as raised:
            await converter.measure_audio(data=b"RIFF header only", source_format="wav")

        assert raised.value.format_key == "wav"

    @pytest.mark.skipif(sys.platform == "win32", reason="The fake FFmpeg is a POSIX shell script")
    async def test_ffmpeg_past_its_time_is_killed_and_refused_as_too_large(self, tmp_path: Path) -> None:
        binary = _fake_ffmpeg(tmp_path=tmp_path, script="sleep 30")
        converter = FfmpegConverter(binary_path=binary, timeout_seconds=0.3, max_source_bytes=1_000, max_output_bytes=100_000_000)

        with pytest.raises(AudioTooLargeToConvertError) as raised:
            await converter.measure_audio(data=b"audio", source_format="wav")

        assert raised.value.limit_kind == ConversionLimitKind.SECONDS

    @pytest.mark.skipif(sys.platform == "win32", reason="The fake FFmpeg is a POSIX shell script")
    async def test_a_measurement_reads_the_length_ffmpeg_reports(self, tmp_path: Path) -> None:
        binary = _fake_ffmpeg(tmp_path=tmp_path, script='printf "out_time_us=N/A\\nout_time_us=61250000\\nprogress=end\\n"; exit 0')
        converter = FfmpegConverter(binary_path=binary, timeout_seconds=5, max_source_bytes=1_000, max_output_bytes=100_000_000)

        measured = await converter.measure_audio(data=b"audio", source_format="wav")

        assert (measured.duration_seconds, measured.converter_name, measured.converter_version) == (61.25, "ffmpeg", "7.1.1")

    @pytest.mark.parametrize(
        ("output_size", "is_refused"), [(7, False), (8, False), (9, True)], ids=["under-the-limit", "at-the-limit", "past-the-limit"]
    )
    async def test_a_conversion_past_the_output_limit_is_refused_rather_than_kept_truncated(
        self, mocker: MockerFixture, tmp_path: Path, output_size: int, is_refused: bool
    ) -> None:
        """FFmpeg's `-fs` stops writing once the file reaches its bound and exits 0, so the size of what it wrote is what tells a truncation.

        The bound is one byte past `max_output_bytes`, so a whole conversion of exactly the limit is kept. The limit is
        `max_output_bytes`, not the source's, since a lossless target writes many times its source.
        """
        converter = FfmpegConverter(binary_path=tmp_path / "never-run", timeout_seconds=5, max_source_bytes=1_000, max_output_bytes=8)
        mocker.patch.object(FfmpegConverter, "get_converter_version", new_callable=mocker.AsyncMock, return_value="7.1.1")
        runs: list[list[str]] = []

        def _write_the_output(*, arguments: list[str], work_dir: Path) -> _FfmpegRun:
            runs.append(arguments)
            (work_dir / Path(arguments[-1]).name).write_bytes(b"x" * output_size)
            return _FfmpegRun(return_code=0, output="out_time_us=2000000\nprogress=end\n", error_output="")

        mocker.patch.object(FfmpegConverter, "_run", side_effect=_write_the_output)

        if is_refused:
            with pytest.raises(AudioTooLargeToConvertError) as raised:
                await converter.convert_audio(data=b"12345", source_format="m4a", target=OGG_TARGET)
            assert (raised.value.limit_kind, raised.value.limit, raised.value.size) == (ConversionLimitKind.BYTES, 8, 9)
        else:
            converted = await converter.convert_audio(data=b"12345", source_format="m4a", target=OGG_TARGET)
            assert (len(converted.data), converted.duration_seconds) == (output_size, 2.0)
        fs_index = runs[0].index("-fs")
        assert runs[0][fs_index + 1] == "9"
