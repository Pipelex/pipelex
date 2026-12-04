import pytest

from pipelex.tools.misc.audio_file_types import AUDIO_EXTENSION_BY_MIME_TYPE, canonical_audio_mime_type, sniff_audio_mime_type
from pipelex.tools.misc.filetype_utils import identify_audio_mime_type

_ASF_GUID = bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c")
_ID3_WITHOUT_PAYLOAD = b"ID3\x04\x00\x00\x00\x00\x00\x00"


class TestAudioFileTypes:
    @pytest.mark.parametrize(
        ("head", "expected"),
        [
            (b"RIFF\x24\x00\x00\x00WAVEfmt ", "audio/wav"),
            (b"FORM\x00\x00\x00\x00AIFFCOMM", "audio/aiff"),
            (b"FORM\x00\x00\x00\x00AIFCFVER", "audio/aiff"),
            (b"fLaC\x00\x00\x00\x22", "audio/flac"),
            (_ID3_WITHOUT_PAYLOAD + b"fLaC\x00\x00", "audio/flac"),
            (_ID3_WITHOUT_PAYLOAD + b"\xff\xfb\x90\x00", "audio/mpeg"),
            (b"\xff\xfb\x90\x00", "audio/mpeg"),
            (b"\xff\xf1\x50\x80", "audio/aac"),
            (b"OggS\x00\x02\x00\x00", "audio/ogg"),
            (b"caff\x00\x01\x00\x00", "audio/x-caf"),
            (b"#!AMR\n", "audio/amr"),
            (b"\x00\x00\x00\x20ftypM4A \x00\x00", "audio/mp4"),
            (b"\x00\x00\x00\x20ftypiso5\x00\x00", "audio/mp4"),
            (b"\x00\x00\x00\x14ftyp3gp4\x00\x00", "audio/3gpp"),
            (b"\x00\x00\x00\x14ftyp3g2a\x00\x00", "audio/3gpp2"),
            (b"\x1a\x45\xdf\xa3\x9f\x42\x86\x81\x01\x42\x82\x84webm", "audio/webm"),
            (b"\x1a\x45\xdf\xa3\x9f\x42\x86\x81\x01\x42\x82\x88matroska", "audio/x-matroska"),
            (_ASF_GUID + b"\x00\x00", "audio/x-ms-wma"),
            (b"%PDF-1.7\n", None),
            (b"\x89PNG\r\n\x1a\n", None),
            (b"\xff\xe1\x00\x00", None),
            ("Hello".encode("utf-16"), None),
            (b"\xff\xfb\xf0\x00", None),
            (b"\xff\xfb\x9c\x00", None),
            (b"\x00\x00\x00\x18ftypheic\x00\x00", None),
            (b"\x00\x00\x00\x1cftypavif\x00\x00", None),
            (b"\x00\x00\x00\x14ftypqt  \x00\x00", None),
            (b"", None),
        ],
    )
    def test_sniff_audio_mime_type(self, head: bytes, expected: str | None):
        assert sniff_audio_mime_type(head=head) == expected

    def test_every_sniffed_type_is_canonical(self):
        for mime_type in AUDIO_EXTENSION_BY_MIME_TYPE:
            assert canonical_audio_mime_type(mime_type=mime_type) == mime_type

    @pytest.mark.parametrize(
        ("mime_type", "expected"),
        [("audio/x-wav", "audio/wav"), ("audio/mp3", "audio/mpeg"), ("video/webm", "audio/webm"), ("application/pdf", "application/pdf")],
    )
    def test_canonical_audio_mime_type(self, mime_type: str, expected: str):
        assert canonical_audio_mime_type(mime_type=mime_type) == expected

    @pytest.mark.parametrize(
        ("head", "declared_mime_type", "file_name", "expected"),
        [
            (b"RIFF\x24\x00\x00\x00WAVEfmt ", "audio/mpeg", "meeting.mp3", "audio/wav"),
            (None, "audio/x-wav", None, "audio/wav"),
            (None, "video/webm", None, "audio/webm"),
            (b"%PDF-1.7\n%\xe2\xe3", "audio/wav", "meeting.wav", "application/pdf"),
            (None, None, None, None),
            ("Hello".encode("utf-16"), "text/plain", "notes.txt", "text/plain"),
            (b"\x00\x00\x00\x18ftypheic\x00\x00", "image/heic", "harbour.heic", "image/heic"),
        ],
        ids=["sniff-wins", "declared-alias", "video-twin", "not-audio-kept", "unknown", "utf16-text-kept", "heic-image-kept"],
    )
    def test_identify_audio_mime_type(self, head: bytes | None, declared_mime_type: str | None, file_name: str | None, expected: str | None):
        assert identify_audio_mime_type(head=head, declared_mime_type=declared_mime_type, file_name=file_name) == expected
