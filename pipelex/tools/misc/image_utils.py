import io
from collections.abc import Iterator
from enum import StrEnum
from typing import Final, NamedTuple

from PIL import Image

from pipelex.tools.misc.exceptions import UnsupportedImageMimeTypeError

# The formats a caller's image is opened in, by Pillow's names, which reads the size of each from its header alone.
OPENED_IMAGE_FORMATS: Final = ("PNG", "JPEG", "GIF", "WEBP")

_JPEG_START = b"\xff\xd8\xff"
_JPEG_START_OF_SCAN = 0xDA
_JPEG_EXIF = 0xE1
_JPEG_EXIF_START = b"Exif\0\0"
# The markers under this one name no segment, and the ones after hold nothing: the restarts, the start and the end of
# the image, and the reserved extensions.
_JPEG_FIRST_MARKER = 0xC0
_JPEG_LONE_MARKERS = frozenset({0xC8, *range(0xD0, 0xDA), *range(0xF0, 0xFE)})

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# The length, the type and the checksum of a chunk, around its content.
_PNG_CHUNK_FRAME_BYTES = 12
# The chunks Pillow reads a picture from: its pixels, palette and transparency, its colours, resolution and orientation, and
# the frames of an animated one.
_PNG_PICTURE_CHUNKS = frozenset(
    {b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"gAMA", b"cHRM", b"sRGB", b"iCCP", b"pHYs", b"eXIf", b"acTL", b"fcTL", b"fdAT"}
)


class ImageFormat(StrEnum):
    PNG = "png"
    JPEG = "jpeg"
    WEBP = "webp"

    @property
    def is_transparent_compatible(self) -> bool:
        match self:
            case ImageFormat.PNG:
                return True
            case ImageFormat.JPEG | ImageFormat.WEBP:
                return False

    @property
    def is_png(self) -> bool:
        match self:
            case ImageFormat.PNG:
                return True
            case ImageFormat.JPEG | ImageFormat.WEBP:
                return False

    @property
    def is_jpeg(self) -> bool:
        match self:
            case ImageFormat.JPEG:
                return True
            case ImageFormat.PNG | ImageFormat.WEBP:
                return False

    @property
    def as_file_extension(self) -> str:
        match self:
            case ImageFormat.PNG:
                return "png"
            case ImageFormat.JPEG:
                return "jpg"
            case ImageFormat.WEBP:
                return "webp"

    @property
    def as_mime_type(self) -> str:
        match self:
            case ImageFormat.PNG:
                return "image/png"
            case ImageFormat.JPEG:
                return "image/jpeg"
            case ImageFormat.WEBP:
                return "image/webp"

    @classmethod
    def from_mime_type(cls, mime_type: str) -> "ImageFormat":
        for fmt in cls:
            if fmt.as_mime_type == mime_type:
                return fmt
        cls.raise_if_unsupported_mime_type(mime_type)
        msg = f"Unsupported MIME type: {mime_type}"
        raise UnsupportedImageMimeTypeError(msg)

    @classmethod
    def get_supported_mime_types(cls) -> frozenset[str]:
        """Return the set of supported image MIME types."""
        return frozenset(fmt.as_mime_type for fmt in cls)

    @classmethod
    def is_supported_mime_type(cls, mime_type: str) -> bool:
        """Check if a string is a supported image MIME type."""
        return mime_type in cls.get_supported_mime_types()

    @classmethod
    def raise_if_unsupported_mime_type(cls, mime_type: str) -> None:
        """Validate that a MIME type is supported.

        Args:
            mime_type: The MIME type to validate.

        Raises:
            UnsupportedImageMimeTypeError: If the MIME type is not supported.
        """
        if not cls.is_supported_mime_type(mime_type):
            supported = ", ".join(sorted(cls.get_supported_mime_types()))
            if mime_type.startswith("image/"):
                msg = f"Unsupported image MIME type: {mime_type}. Supported types are: {supported}"
            else:
                msg = f"Invalid image MIME type: {mime_type}. Expected format 'image/<subtype>'. Supported types are: {supported}"
            raise UnsupportedImageMimeTypeError(msg)


def pil_image_to_bytes(pil_image: Image.Image, *, image_format: ImageFormat | None) -> bytes:
    """Convert a PIL Image to bytes in the specified format.

    Args:
        pil_image: The PIL Image to convert
        image_format: The desired output format (PNG, JPEG, or WEBP)

    Returns:
        The image as bytes in the specified format
    """
    buffer = io.BytesIO()
    pil_format: str
    image_format = image_format or ImageFormat.PNG
    match image_format:
        case ImageFormat.PNG:
            pil_format = "PNG"
        case ImageFormat.JPEG:
            pil_format = "JPEG"
        case ImageFormat.WEBP:
            pil_format = "WEBP"

    pil_image.save(buffer, format=pil_format)
    return buffer.getvalue()


class _JpegSegment(NamedTuple):
    """A segment of a JPEG: its marker, where the segment and its content start in the file, and where it ends."""

    marker: int
    start: int
    content_start: int
    end: int


def _jpeg_segments(*, data: bytes) -> Iterator[_JpegSegment]:
    """The segments of a JPEG as Pillow reads them, up to the one that starts its first scan; none for any other file."""
    if not data.startswith(_JPEG_START):
        return
    position = len(_JPEG_START) - 1
    while (start := data.find(b"\xff", position)) >= 0:
        marker_index = start + 1
        while data.startswith(b"\xff", marker_index):
            marker_index += 1
        if marker_index == len(data):
            return
        marker = data[marker_index]
        position = marker_index + 1
        if marker == 0 or marker in _JPEG_LONE_MARKERS:
            continue
        if marker < _JPEG_FIRST_MARKER:
            return
        # The length counts its own two bytes.
        end = position + max(int.from_bytes(data[position : position + 2]), 2)
        if end > len(data):
            return
        yield _JpegSegment(marker=marker, start=start, content_start=position + 2, end=end)
        if marker == _JPEG_START_OF_SCAN:
            return
        position = end


def _without_spans(*, data: bytes, spans: Iterator[tuple[int, int]]) -> bytes:
    """The bytes without the spans given, each its start and its end, in order: the same object when there is none.

    What is kept is copied into one buffer as it goes, so a file cut in many places takes no more memory than its size.
    """
    kept: io.BytesIO | None = None
    kept_from = 0
    with memoryview(data) as view:
        for start, end in spans:
            if kept is None:
                kept = io.BytesIO()
            kept.write(view[kept_from:start])
            kept_from = end
        if kept is None:
            return data
        kept.write(view[kept_from:])
    return kept.getvalue()


def _repeated_exif_spans(*, data: bytes) -> Iterator[tuple[int, int]]:
    has_exif = False
    for segment in _jpeg_segments(data=data):
        if segment.marker == _JPEG_EXIF and data.startswith(_JPEG_EXIF_START, segment.content_start, segment.end):
            if has_exif:
                yield segment.start, segment.end
            has_exif = True


def without_repeated_exif(*, data: bytes) -> bytes:
    """The bytes of an image, those of a JPEG with its first Exif segment alone when it has several.

    A JPEG holds its Exif in one segment. Pillow joins every other one it finds to the first as it opens the file, and
    copies what it has joined each time, so a file made of small ones takes long to open. The segments are read here as
    Pillow reads them, up to the start of the image's data. Any other image is returned as it is.
    """
    return _without_spans(data=data, spans=_repeated_exif_spans(data=data))


def jpeg_first_scan_components(*, data: bytes) -> int | None:
    """How many of its components a JPEG's first scan holds, or `None` for a file that is not a JPEG or has no scan."""
    for segment in _jpeg_segments(data=data):
        if segment.marker == _JPEG_START_OF_SCAN and segment.content_start < segment.end:
            return data[segment.content_start]
    return None


def _png_side_data_spans(*, data: bytes) -> Iterator[tuple[int, int]]:
    if not data.startswith(PNG_SIGNATURE):
        return
    start = len(PNG_SIGNATURE)
    while start + _PNG_CHUNK_FRAME_BYTES <= len(data):
        # A chunk is the length of its content, its type, its content and a checksum.
        end = start + int.from_bytes(data[start : start + 4]) + _PNG_CHUNK_FRAME_BYTES
        if end > len(data):
            return
        chunk_type = data[start + 4 : start + 8]
        # A type that is not four letters is a broken file, left for Pillow to report.
        if chunk_type not in _PNG_PICTURE_CHUNKS and chunk_type.isalpha():
            yield start, end
        start = end


def without_png_side_data(*, data: bytes) -> bytes:
    """The bytes of an image, those of a PNG with the chunks its picture is read from alone.

    The others, such as its texts and those a program adds for itself, change none of its pixels. Pillow keeps them
    beside the image as it opens the file, the texts decompressed, and they can take far more memory than the image
    itself. Any other image is returned as it is.
    """
    return _without_spans(data=data, spans=_png_side_data_spans(data=data))


def read_image_dimensions(*, image_bytes: bytes) -> tuple[int, int]:
    """Read an encoded image's width and height from its header, without decoding its pixels.

    Raises:
        OSError: When the bytes are not an image Pillow can identify (`PIL.UnidentifiedImageError` is an OSError).

    """
    with Image.open(io.BytesIO(image_bytes)) as pil_image:
        width, height = pil_image.size
    return width, height
