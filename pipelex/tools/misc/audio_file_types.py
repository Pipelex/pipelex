"""The file types of audio recordings, read by our own sniffer.

`filetype`, which identifies every other file input, is not enough for audio: it calls an audio-only WebM, a WMA file and
a fragmented MP4 a video, does not recognise CAF at all, nor the WebM Azure Speech writes, and names WAV and FLAC,
which it does recognise, `audio/x-wav` and `audio/x-flac`. An `Audio` input is a recording whatever its container says, so its
type is read here first, from the container's own signature, and always under one canonical name per format, which is
the name every format check and every model's declared formats compare.

The sniffer reads containers, never codecs: an Ogg file is `audio/ogg` whether it holds Opus or Vorbis, and an ISO base
media file under an MP4, 3GP or 3GPP2 brand is audio whatever the brand, an M4A recording and a fragmented MP4 alike, and an
image or movie brand (HEIC, AVIF, QuickTime) is not. A file the sniffer does not
recognise is left to `filetype` and to what the caller declared (`identify_audio_mime_type` in `filetype_utils`).
"""

from typing import Final

# The canonical MIME type of each audio format, and the extension, which is also its format key.
AUDIO_EXTENSION_BY_MIME_TYPE: Final[dict[str, str]] = {
    "audio/wav": "wav",
    "audio/mpeg": "mp3",
    "audio/flac": "flac",
    "audio/ogg": "ogg",
    "audio/mp4": "m4a",
    "audio/aac": "aac",
    "audio/aiff": "aiff",
    "audio/x-caf": "caf",
    "audio/webm": "webm",
    "audio/x-matroska": "mka",
    "audio/x-ms-wma": "wma",
    "audio/3gpp": "3gp",
    "audio/3gpp2": "3g2",
    "audio/amr": "amr",
}

# The MIME type a file name's extension gives an audio file, for the extensions Python's own table lacks or names
# otherwise on some of the versions this package supports. `.webm`, `.3gp` and `.3g2` are left to that table, since a file of
# either name is as often a video, and an `Audio` input reads the video name as its audio twin anyway.
AUDIO_MIME_TYPE_BY_EXTENSION: Final[dict[str, str]] = {
    ".wav": "audio/wav",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/ogg",
    ".m4a": "audio/mp4",
    ".aif": "audio/aiff",
    ".aiff": "audio/aiff",
    ".caf": "audio/x-caf",
    ".weba": "audio/webm",
    ".mka": "audio/x-matroska",
    ".wma": "audio/x-ms-wma",
    ".amr": "audio/amr",
}

# The other names of each format, which a caller may declare, `filetype` may give, or a video container's name takes,
# read at an `Audio` input as the canonical name of the recording's format. These aliases serve identification only: a
# `file_formats` check reads a declared type as written, and a codec name such as `audio/opus` or `audio/vorbis` names no
# format there (spec: mthds-format.md, "File Formats"), so the input gate keeps the caller's declaration for that check.
AUDIO_MIME_TYPE_ALIASES: Final[dict[str, str]] = {
    "audio/x-wav": "audio/wav",
    "audio/wave": "audio/wav",
    "audio/vnd.wave": "audio/wav",
    "audio/x-pn-wav": "audio/wav",
    "audio/mp3": "audio/mpeg",
    "audio/x-mp3": "audio/mpeg",
    "audio/mpeg3": "audio/mpeg",
    "audio/x-mpeg": "audio/mpeg",
    "audio/x-flac": "audio/flac",
    "application/ogg": "audio/ogg",
    "video/ogg": "audio/ogg",
    "audio/opus": "audio/ogg",
    "audio/vorbis": "audio/ogg",
    "audio/m4a": "audio/mp4",
    "audio/x-m4a": "audio/mp4",
    "video/mp4": "audio/mp4",
    "audio/aacp": "audio/aac",
    "audio/x-aac": "audio/aac",
    "audio/x-aiff": "audio/aiff",
    "video/webm": "audio/webm",
    "video/x-matroska": "audio/x-matroska",
    "video/x-ms-asf": "audio/x-ms-wma",
    "video/x-ms-wma": "audio/x-ms-wma",
    "video/3gpp": "audio/3gpp",
    "video/3gpp2": "audio/3gpp2",
}

# The format keys of the audio formats, which a transcription model's `inputs` declare to say it reads them.
AUDIO_FORMAT_KEYS: Final[frozenset[str]] = frozenset(AUDIO_EXTENSION_BY_MIME_TYPE.values())

_ASF_HEADER_GUID: Final[bytes] = bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c")
_EBML_MAGIC: Final[bytes] = b"\x1a\x45\xdf\xa3"
# The major brands of an ISO base media file that holds MP4 audio, or MP4 video whose sound track a provider reads.
_MP4_AUDIO_BRANDS: Final[frozenset[bytes]] = frozenset(
    {b"M4A ", b"M4B ", b"M4P ", b"F4A ", b"F4B ", b"isom", b"iso2", b"iso3", b"iso4", b"iso5", b"iso6", b"mp41", b"mp42", b"dash", b"avc1"}
)
_ID3_HEADER_LENGTH: Final[int] = 10


def canonical_audio_mime_type(*, mime_type: str) -> str:
    """The canonical name of an audio format, given any of its names: `audio/x-wav` → `audio/wav`.

    A type that names no audio format this module knows is returned as it is.
    """
    return AUDIO_MIME_TYPE_ALIASES.get(mime_type, mime_type)


def audio_format_key(*, mime_type: str | None) -> str | None:
    """The format key of a recording of this type, under any of its names: `audio/x-wav` → `wav`, `audio/mp4` → `m4a`.

    `None` for no type, or a type that names no audio format this module knows, whose format is then unknown.
    """
    if mime_type is None:
        return None
    base_type = mime_type.split(";", 1)[0].strip().lower()
    return AUDIO_EXTENSION_BY_MIME_TYPE.get(canonical_audio_mime_type(mime_type=base_type))


def sniff_audio_mime_type(*, head: bytes) -> str | None:
    """The canonical type of the audio container the leading bytes open, or `None` when they open none this sniffer knows.

    An ID3 tag, which MP3 files and some FLAC files begin with, is skipped when the head holds what follows it; when it
    does not, the file is taken for an MP3, by far the most common file to carry one.
    """
    if head.startswith(b"ID3") and len(head) >= _ID3_HEADER_LENGTH:
        tag_length = _ID3_HEADER_LENGTH + _synchsafe_integer(raw_bytes=head[6:10])
        after_tag = head[tag_length:]
        if after_tag.startswith(b"fLaC"):
            return "audio/flac"
        return "audio/mpeg"
    return _sniff_container(head=head)


def _sniff_container(*, head: bytes) -> str | None:
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "audio/wav"
    if head[:4] == b"FORM" and head[8:12] in {b"AIFF", b"AIFC"}:
        return "audio/aiff"
    if head.startswith(b"fLaC"):
        return "audio/flac"
    if head.startswith(b"OggS"):
        return "audio/ogg"
    if head.startswith(b"caff"):
        return "audio/x-caf"
    if head.startswith(b"#!AMR"):
        return "audio/amr"
    if head[4:8] == b"ftyp":
        # An ISO base media file is told apart by its major brand: HEIC and AVIF images, and QuickTime, are no recording.
        major_brand = head[8:12]
        if major_brand.startswith(b"3g2"):
            return "audio/3gpp2"
        if major_brand.startswith(b"3g"):
            return "audio/3gpp"
        if major_brand in _MP4_AUDIO_BRANDS:
            return "audio/mp4"
        return None
    if head.startswith(_EBML_MAGIC):
        # The DocType sits in the EBML header, within the first few dozen bytes.
        if b"webm" in head[:64]:
            return "audio/webm"
        return "audio/x-matroska"
    if head.startswith(_ASF_HEADER_GUID):
        return "audio/x-ms-wma"
    return _sniff_frame_sync(head=head)


def _sniff_frame_sync(*, head: bytes) -> str | None:
    """An MPEG audio frame or an ADTS frame: both open with eleven set bits, told apart by the layer bits."""
    if len(head) < 3 or head[0] != 0xFF or (head[1] & 0xE0) != 0xE0:
        return None
    if head[1] == 0xFE:
        # The UTF-16LE byte-order mark, which text opens with; it also reads as an MPEG-1 Layer I frame with a CRC, a
        # format no recording uses today, so the text reading wins.
        return None
    layer_bits = (head[1] >> 1) & 0b11
    if layer_bits == 0:
        # ADTS, which carries AAC, has twelve set bits and a layer of zero; a version field of `01` is reserved.
        if (head[1] & 0xF0) == 0xF0:
            return "audio/aac"
        return None
    version_bits = (head[1] >> 3) & 0b11
    bitrate_index = head[2] >> 4
    sample_rate_index = (head[2] >> 2) & 0b11
    if version_bits == 0b01 or bitrate_index == 0b1111 or sample_rate_index == 0b11:
        # A reserved version, a forbidden bitrate or a reserved sample rate: these bytes are no MPEG audio frame.
        return None
    return "audio/mpeg"


def _synchsafe_integer(*, raw_bytes: bytes) -> int:
    """An ID3 size: four bytes of seven bits each."""
    value = 0
    for byte in raw_bytes:
        value = (value << 7) | (byte & 0x7F)
    return value
