import io
from enum import StrEnum
from typing import Final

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


def without_repeated_exif(*, data: bytes) -> bytes:
    """The bytes of an image, those of a JPEG with its first Exif segment alone when it has several.

    A JPEG holds its Exif in one segment. Pillow joins every other one it finds to the first as it opens the file, and
    copies what it has joined each time, so a file made of small ones takes long to open. The segments are read here as
    Pillow reads them, up to the start of the image's data. Any other image is returned as it is.
    """
    if not data.startswith(_JPEG_START):
        return data
    kept: list[bytes] = []
    kept_from = 0
    has_exif = False
    position = len(_JPEG_START) - 1
    while (start := data.find(b"\xff", position)) >= 0:
        marker_index = start + 1
        while data.startswith(b"\xff", marker_index):
            marker_index += 1
        if marker_index == len(data):
            break
        marker = data[marker_index]
        position = marker_index + 1
        if marker == 0 or marker in _JPEG_LONE_MARKERS:
            continue
        if marker < _JPEG_FIRST_MARKER or marker == _JPEG_START_OF_SCAN:
            break
        # The length counts its own two bytes.
        end = position + max(int.from_bytes(data[position : position + 2]), 2)
        if end > len(data):
            break
        if marker == _JPEG_EXIF and data.startswith(_JPEG_EXIF_START, position + 2, end):
            if has_exif:
                kept.append(data[kept_from:start])
                kept_from = end
            has_exif = True
        position = end
    if not kept:
        return data
    kept.append(data[kept_from:])
    return b"".join(kept)


def read_image_dimensions(*, image_bytes: bytes) -> tuple[int, int]:
    """Read an encoded image's width and height from its header, without decoding its pixels.

    Raises:
        OSError: When the bytes are not an image Pillow can identify (`PIL.UnidentifiedImageError` is an OSError).

    """
    with Image.open(io.BytesIO(image_bytes)) as pil_image:
        width, height = pil_image.size
    return width, height
