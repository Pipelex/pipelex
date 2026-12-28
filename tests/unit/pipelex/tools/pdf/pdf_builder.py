"""Small PDFs written object by object, so a test states exactly the pages and images a file declares."""

import base64
import io
import zlib

from PIL import Image

PDF_CATALOG = b"<</Type/Catalog/Pages 2 0 R>>"


def pdf_bytes(*, objects: dict[int, bytes]) -> bytes:
    """A PDF of exactly these objects, numbered from 1, with a sound cross-reference table so that PDFium opens it."""
    body = bytearray(b"%PDF-1.7\n")
    offsets: dict[int, int] = {}
    for number, content in objects.items():
        offsets[number] = len(body)
        body += f"{number} 0 obj\n".encode() + content + b"\nendobj\n"
    xref_offset = len(body)
    size = max(objects) + 1
    body += f"xref\n0 {size}\n0000000000 65535 f \n".encode()
    for number in range(1, size):
        body += f"{offsets[number]:010d} 00000 n \n".encode()
    body += f"trailer\n<</Size {size}/Root 1 0 R>>\nstartxref\n{xref_offset}\n%%EOF\n".encode()
    return bytes(body)


def pdf_data_url(*, data: bytes) -> str:
    return "data:application/pdf;base64," + base64.b64encode(data).decode("ascii")


def _stream(*, dictionary: bytes, data: bytes) -> bytes:
    return b"<<" + dictionary + f"/Length {len(data)}>>stream\n".encode() + data + b"\nendstream"


def blank_pages_pdf(*, page_sizes: list[tuple[int, int]]) -> bytes:
    """A PDF of blank pages, each of the given width and height in points."""
    first_page = 3
    kids = " ".join(f"{first_page + index} 0 R" for index in range(len(page_sizes)))
    objects: dict[int, bytes] = {1: PDF_CATALOG, 2: f"<</Type/Pages/Kids[{kids}]/Count {len(page_sizes)}>>".encode()}
    for index, (width, height) in enumerate(page_sizes):
        objects[first_page + index] = f"<</Type/Page/Parent 2 0 R/MediaBox[0 0 {width} {height}]>>".encode()
    return pdf_bytes(objects=objects)


def text_pages_pdf(*, page_texts: list[str]) -> bytes:
    """A PDF whose pages each show one line of plain text, without parentheses or backslashes."""
    first_page = 4
    nb_pages = len(page_texts)
    kids = " ".join(f"{first_page + index} 0 R" for index in range(nb_pages))
    objects: dict[int, bytes] = {
        1: PDF_CATALOG,
        2: f"<</Type/Pages/Kids[{kids}]/Count {nb_pages}>>".encode(),
        3: b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    }
    for index in range(nb_pages):
        content_number = first_page + nb_pages + index
        objects[first_page + index] = (
            f"<</Type/Page/Parent 2 0 R/MediaBox[0 0 600 200]/Resources<</Font<</F1 3 0 R>>>>/Contents {content_number} 0 R>>"
        ).encode()
    for index, page_text in enumerate(page_texts):
        objects[first_page + nb_pages + index] = _stream(dictionary=b"", data=f"BT /F1 12 Tf 20 100 Td ({page_text}) Tj ET".encode())
    return pdf_bytes(objects=objects)


def gray_image_xobject(*, width: int, height: int) -> bytes:
    """An 8-bit gray image XObject compressed with FlateDecode, which PDFium decodes into a bitmap of its declared size."""
    return _stream(
        dictionary=f"/Type/XObject/Subtype/Image/Width {width}/Height {height}/ColorSpace/DeviceGray/BitsPerComponent 8/Filter/FlateDecode".encode(),
        data=zlib.compress(bytes(width * height)),
    )


def jpeg_image_xobject(*, width: int, height: int) -> bytes:
    """An RGB image XObject holding a JPEG, under the DCTDecode filter alone."""
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color=(200, 30, 30)).save(buffer, format="JPEG")
    return _stream(
        dictionary=f"/Type/XObject/Subtype/Image/Width {width}/Height {height}/ColorSpace/DeviceRGB/BitsPerComponent 8/Filter/DCTDecode".encode(),
        data=buffer.getvalue(),
    )


def pages_with_images_pdf(*, page_images: list[list[bytes]]) -> bytes:
    """A PDF whose pages each draw the given image XObjects, one after the other, on a 200-point square page."""
    nb_pages = len(page_images)
    first_page = 3
    next_number = first_page + nb_pages
    objects: dict[int, bytes] = {1: PDF_CATALOG}
    kids: list[str] = []
    for page_index, images in enumerate(page_images):
        page_number = first_page + page_index
        kids.append(f"{page_number} 0 R")
        xobject_entries: list[str] = []
        drawing = bytearray()
        for image_index, image_xobject in enumerate(images):
            objects[next_number] = image_xobject
            xobject_entries.append(f"/Im{image_index} {next_number} 0 R")
            drawing += f"q 20 0 0 20 {image_index * 25} 0 cm /Im{image_index} Do Q\n".encode()
            next_number += 1
        content_number = next_number
        objects[content_number] = _stream(dictionary=b"", data=bytes(drawing))
        next_number += 1
        objects[page_number] = (
            f"<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]/Resources<</XObject<<{''.join(xobject_entries)}>>>>/Contents {content_number} 0 R>>"
        ).encode()
    objects[2] = f"<</Type/Pages/Kids[{' '.join(kids)}]/Count {nb_pages}>>".encode()
    return pdf_bytes(objects=dict(sorted(objects.items())))


def jpeg_2000_image_xobject(
    *, width: int, height: int, declared_width: int, declared_height: int, is_bare: bool = False, mode: str = "L", nb_components: int | None = None
) -> bytes:
    """A JPEG 2000 image XObject that declares a size of its own, in its file or as the bare image such a file holds.

    `mode` is its colours, gray unless given, and `nb_components` has its header state that many components instead.
    """
    buffer = io.BytesIO()
    Image.new(mode, (width, height), color=90 if mode == "L" else (90, 90, 90, 90)[: len(mode)]).save(buffer, format="JPEG2000", no_jp2=is_bare)
    data = buffer.getvalue()
    if nb_components is not None:
        # The size's segment: its marker, its length, what the image is, how many components it has, then three bytes for each.
        start = data.index(b"\xff\x51")
        end = start + 2 + int.from_bytes(data[start + 2 : start + 4])
        length = (38 + 3 * nb_components).to_bytes(2)
        segment = b"\xff\x51" + length + data[start + 4 : start + 38] + nb_components.to_bytes(2) + data[start + 40 : start + 43] * nb_components
        data = data[:start] + segment + data[end:]
    return _jpeg_2000_xobject(data=data, declared_width=declared_width, declared_height=declared_height)


def unreadable_jpeg_2000_image_xobject(*, declared_width: int, declared_height: int) -> bytes:
    return _jpeg_2000_xobject(data=b"not an image", declared_width=declared_width, declared_height=declared_height)


def _jpeg_2000_xobject(*, data: bytes, declared_width: int, declared_height: int) -> bytes:
    size = f"/Width {declared_width}/Height {declared_height}"
    return _stream(dictionary=f"/Type/XObject/Subtype/Image{size}/ColorSpace/DeviceGray/BitsPerComponent 8/Filter/JPXDecode".encode(), data=data)


def pdf_with_a_page_that_does_not_load() -> bytes:
    """A PDF that opens, and whose page tree counts two pages where the second is no page."""
    return pdf_bytes(
        objects={
            1: PDF_CATALOG,
            2: b"<</Type/Pages/Kids[3 0 R 4 0 R]/Count 2>>",
            3: b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>",
            4: b"null",
        }
    )
