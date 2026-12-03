import sys
from pathlib import Path

import pytest

from pipelex.tools.audio_conversion.audio_converter_protocol import AudioTarget, AudioTargetFormat
from pipelex.tools.audio_conversion.exceptions import AudioTooLargeToConvertError, AudioUnreadableByConverterError
from pipelex.tools.audio_conversion.ffmpeg_converter import (
    FfmpegConverter,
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
        converter = FfmpegConverter(binary_path=tmp_path / "never-run", timeout_seconds=5, max_source_bytes=4)

        with pytest.raises(AudioTooLargeToConvertError) as raised:
            await converter.convert_audio(data=b"12345", source_format="m4a", target=OGG_TARGET)

        assert (raised.value.limit, raised.value.size) == (4, 5)

    @pytest.mark.parametrize("source_format", [None, "m3u", "pdf"], ids=["unknown", "playlist", "not-audio"])
    async def test_a_format_it_does_not_read_is_refused_before_ffmpeg_runs(self, tmp_path: Path, source_format: str | None) -> None:
        converter = FfmpegConverter(binary_path=tmp_path / "never-run", timeout_seconds=5, max_source_bytes=1_000)

        with pytest.raises(AudioUnreadableByConverterError):
            await converter.measure_audio(data=b"bytes", source_format=source_format)

    @pytest.mark.skipif(sys.platform == "win32", reason="The fake FFmpeg is a POSIX shell script")
    async def test_ffmpeg_failing_on_a_recording_is_refused_as_unreadable(self, tmp_path: Path) -> None:
        binary = _fake_ffmpeg(tmp_path=tmp_path, script='echo "Invalid data found when processing input" >&2; exit 1')
        converter = FfmpegConverter(binary_path=binary, timeout_seconds=5, max_source_bytes=1_000)

        with pytest.raises(AudioUnreadableByConverterError) as raised:
            await converter.convert_audio(data=b"not audio", source_format="m4a", target=OGG_TARGET)

        assert "Invalid data found" in str(raised.value)

    @pytest.mark.skipif(sys.platform == "win32", reason="The fake FFmpeg is a POSIX shell script")
    async def test_ffmpeg_past_its_time_is_killed_and_refused_as_too_large(self, tmp_path: Path) -> None:
        binary = _fake_ffmpeg(tmp_path=tmp_path, script="sleep 30")
        converter = FfmpegConverter(binary_path=binary, timeout_seconds=0.3, max_source_bytes=1_000)

        with pytest.raises(AudioTooLargeToConvertError) as raised:
            await converter.measure_audio(data=b"audio", source_format="wav")

        assert raised.value.limit_kind == ConversionLimitKind.SECONDS

    @pytest.mark.skipif(sys.platform == "win32", reason="The fake FFmpeg is a POSIX shell script")
    async def test_a_measurement_reads_the_length_ffmpeg_reports(self, tmp_path: Path) -> None:
        binary = _fake_ffmpeg(tmp_path=tmp_path, script='printf "out_time_us=N/A\\nout_time_us=61250000\\nprogress=end\\n"; exit 0')
        converter = FfmpegConverter(binary_path=binary, timeout_seconds=5, max_source_bytes=1_000)

        measured = await converter.measure_audio(data=b"audio", source_format="wav")

        assert (measured.duration_seconds, measured.converter_name, measured.converter_version) == (61.25, "ffmpeg", "7.1.1")
