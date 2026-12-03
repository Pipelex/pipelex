import asyncio
import shutil
from pathlib import Path

import pytest

from pipelex.tools.audio_conversion.audio_converter_protocol import AudioTarget, AudioTargetFormat
from pipelex.tools.audio_conversion.exceptions import AudioUnreadableByConverterError
from pipelex.tools.audio_conversion.ffmpeg_converter import FfmpegConverter

_FFMPEG = shutil.which("ffmpeg")
_TONE_SECONDS = 2


async def _tone(*, binary: Path, tmp_path: Path, extension: str) -> bytes:
    """Two seconds of a sine tone, written by FFmpeg itself, so the suite needs no recording on disk."""
    output_path = tmp_path / f"tone.{extension}"
    process = await asyncio.create_subprocess_exec(
        str(binary),
        "-nostdin",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=440:duration={_TONE_SECONDS}",
        "-ac",
        "2",
        "-y",
        str(output_path),
    )
    await process.wait()
    if process.returncode != 0:
        pytest.skip(f"This FFmpeg cannot write a .{extension} tone")
    return output_path.read_bytes()


@pytest.mark.skipif(_FFMPEG is None, reason="FFmpeg is not installed on this machine")
@pytest.mark.asyncio(loop_scope="class")
class TestFfmpegBackend:
    @pytest.mark.parametrize(
        ("source_extension", "source_format", "target_format", "magic"),
        [
            ("m4a", "m4a", AudioTargetFormat.OGG, b"OggS"),
            ("wav", "wav", AudioTargetFormat.MP3, None),
            ("m4a", "m4a", AudioTargetFormat.WAV, b"RIFF"),
            ("wav", "wav", AudioTargetFormat.FLAC, b"fLaC"),
        ],
        ids=["m4a-to-ogg", "wav-to-mp3", "m4a-to-wav", "wav-to-flac"],
    )
    async def test_a_recording_is_converted_with_its_length(
        self, tmp_path: Path, source_extension: str, source_format: str, target_format: AudioTargetFormat, magic: bytes | None
    ) -> None:
        assert _FFMPEG is not None
        binary = Path(_FFMPEG)
        source = await _tone(binary=binary, tmp_path=tmp_path, extension=source_extension)
        converter = FfmpegConverter(binary_path=binary, timeout_seconds=60, max_source_bytes=10_000_000, max_output_bytes=100_000_000)

        converted = await converter.convert_audio(
            data=source, source_format=source_format, target=AudioTarget.for_transcription(target_format=target_format)
        )

        assert converted.data
        if magic is not None:
            assert converted.data.startswith(magic)
        assert abs(converted.duration_seconds - _TONE_SECONDS) <= 0.2
        assert converted.converter_name == "ffmpeg"
        assert converted.converter_version
        measured = await converter.measure_audio(data=converted.data, source_format=target_format)
        assert abs(measured.duration_seconds - _TONE_SECONDS) <= 0.2

    async def test_bytes_that_are_no_recording_are_refused_as_unreadable(self) -> None:
        assert _FFMPEG is not None
        converter = FfmpegConverter(binary_path=Path(_FFMPEG), timeout_seconds=60, max_source_bytes=10_000_000, max_output_bytes=100_000_000)

        with pytest.raises(AudioUnreadableByConverterError):
            await converter.convert_audio(
                data=b"this is not a recording" * 100, source_format="m4a", target=AudioTarget.for_transcription(target_format=AudioTargetFormat.OGG)
            )
