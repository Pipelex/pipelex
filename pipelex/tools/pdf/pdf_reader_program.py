"""Reads one PDF with PDFium, one request at a time: the program of the process a PDF is read in.

It is run as a file by ``pipelex.system.child_process``, so it imports nothing of Pipelex, which would take longer than reading
most documents. The other side is ``pipelex.tools.pdf.pdf_session``, which decides everything: which pages to read, what the
limits and the work policy let through, and what to keep. Where no process can be started, that side calls `PdfReader` itself.

The program first writes a mark, which tells its frames from what the interpreter may have printed as it started. A frame is
the lengths of its two parts, then a JSON object, then bytes. A request names one of `PdfReader`'s calls in `call`,
with its arguments beside it. Its answer holds what the call returns, or `failure` and `message` when it failed.
"""

from __future__ import annotations

import ctypes
import json
import os
import struct
import sys
from io import BufferedWriter, BytesIO, FileIO
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any, NamedTuple, cast

import pypdfium2 as pdfium
from pypdfium2 import PdfImage
from pypdfium2.raw import FPDFBitmap_BGRA

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

_START_MARK = b"\x00pipelex-pdf-reader\x00"
_LENGTHS = struct.Struct(">IQ")

PDFIUM_FAILURE = "pdfium"
VALUE_FAILURE = "value"
SYSTEM_FAILURE = "system"
MEMORY_FAILURE = "memory"
OTHER_FAILURE = "other"

# How a JPEG 2000 file starts, before its boxes, and how the image inside it does: its first marker, then its size's.
_JP2_SIGNATURE = b"\x00\x00\x00\x0cjP  \r\n\x87\n"
_CODESTREAM_START = b"\xff\x4f\xff\x51"
# The components an ordinary image has at most: four inks and a transparency.
_MAX_ORDINARY_COMPONENTS = 5


class Frame(NamedTuple):
    """What one side sends the other: a JSON object, and bytes."""

    header: dict[str, Any]
    body: bytes | memoryview = b""


def write_start(*, stream: IO[bytes]) -> None:
    """Say that frames follow, the first of them that the program is ready, before it has read anything.

    So the other side tells a process that never ran the program from one its document ended.
    """
    stream.write(_START_MARK)
    write_frame(Frame(header={"is_ready": True}), stream=stream)


def skip_to_start(*, stream: IO[bytes]) -> None:
    """Read up to the first frame, past anything written before the program ran.

    Raises:
        EOFError: The stream ended first.
    """
    last_read = b""
    while last_read != _START_MARK:
        byte = stream.read(1)
        if not byte:
            msg = "The stream ended before its first frame."
            raise EOFError(msg)
        last_read = (last_read + byte)[-len(_START_MARK) :]


def write_frame(frame: Frame, *, stream: IO[bytes]) -> None:
    # Escaped to ASCII, so a path that is not valid text crosses as it is.
    header = json.dumps(frame.header).encode("ascii")
    stream.write(_LENGTHS.pack(len(header), len(frame.body)))
    stream.write(header)
    stream.write(frame.body)
    stream.flush()


def read_frame(*, stream: IO[bytes]) -> Frame:
    """Read the next frame.

    Raises:
        EOFError: The stream ended, before a frame or in the middle of one: the other side has gone.
    """
    header_length, body_length = _LENGTHS.unpack(_read_exactly(stream=stream, length=_LENGTHS.size))
    header = json.loads(_read_exactly(stream=stream, length=header_length))
    return Frame(header=header, body=_read_exactly(stream=stream, length=body_length))


def _read_exactly(*, stream: IO[bytes], length: int) -> bytes:
    data = stream.read(length)
    if len(data) < length:
        msg = f"The stream ended {length - len(data)} bytes short of a frame."
        raise EOFError(msg)
    return data


def jpeg_2000_pixels(*, data: bytes) -> int | None:
    """The pixels a JPEG 2000 image decodes into, read from its header, or None when it has no header to read.

    Every component the image holds is decoded, whatever the colours the page shows of it, so in an image with more of them
    than an ordinary one has, the pixels of each component are counted.
    """
    start = 0
    if data.startswith(_JP2_SIGNATURE):
        # A file is a series of boxes, each its length, its type and its content; the image is in the first `jp2c`.
        while data[start + 4 : start + 8] != b"jp2c":
            box_length = int.from_bytes(data[start : start + 4])
            if box_length == 1:
                box_length = int.from_bytes(data[start + 8 : start + 16])
            if box_length < 8:
                return None
            start += box_length
        start += 16 if int.from_bytes(data[start : start + 4]) == 1 else 8
    # The markers, the length of the size's segment and its capabilities, then the image's area and where it starts, its
    # tiles' own, and how many components it has.
    sizes = data[start + 8 : start + 24]
    nb_components = int.from_bytes(data[start + 40 : start + 42])
    if not data.startswith(_CODESTREAM_START, start) or not nb_components:
        return None
    right, bottom, left, top = (int.from_bytes(sizes[index : index + 4]) for index in range(0, 16, 4))
    pixels = max(right - left, 0) * max(bottom - top, 0)
    return pixels if nb_components <= _MAX_ORDINARY_COMPONENTS else pixels * nb_components


class PdfReader:
    """One PDF, read by calls that each return the header and the bytes of an answer.

    The text of a page takes two calls, and its images several, so that what the first tells can be judged before the next
    does the rest. A page stays loaded in between, until its text is taken, it is left or another page is asked for.
    """

    def __init__(self) -> None:
        self._pdf_doc: pdfium.PdfDocument | None = None
        self._page: pdfium.PdfPage | None = None
        self._text_page: pdfium.PdfTextPage | None = None
        self._page_objects: Iterator[Any] = iter(())
        self._next_object: Any = None
        self._image: PdfImage | None = None
        self._calls: dict[str, Callable[..., Frame]] = {
            "open": self._open,
            "page_sizes": self._page_sizes,
            "draw_page": self._draw_page,
            "load_text": self._load_text,
            "take_text": self._take_text,
            "load_images": self._load_images,
            "next_image": self._next_image,
            "image_data": self._image_data,
            "image_jpeg_2000_pixels": self._image_jpeg_2000_pixels,
            "image_encoded": self._image_encoded,
            "leave_page": self._leave_page,
        }

    def answer(self, request: Frame) -> Frame:
        """Do what the request's `call` names, whatever it raises being raised."""
        arguments = dict(request.header)
        call = self._calls[arguments.pop("call")]
        if request.body:
            arguments["data"] = request.body
        return call(**arguments)

    def close(self) -> None:
        self._close_page()
        if self._pdf_doc is not None:
            self._pdf_doc.close()
            self._pdf_doc = None

    def _leave_page(self) -> Frame:
        self._close_page()
        return Frame(header={})

    def _close_page(self) -> None:
        self._image = None
        self._next_object = None
        self._page_objects = iter(())
        if self._text_page is not None:
            self._text_page.close()
            self._text_page = None
        if self._page is not None:
            self._page.close()
            self._page = None

    @property
    def has_page(self) -> bool:
        """Whether a page is loaded."""
        return self._page is not None

    @property
    def _document(self) -> pdfium.PdfDocument:
        if self._pdf_doc is None:
            msg = "No PDF is open."
            raise LookupError(msg)
        return self._pdf_doc

    @property
    def _current_image(self) -> PdfImage:
        if self._image is None:
            msg = "No image was found."
            raise LookupError(msg)
        return self._image

    def _load_page(self, *, page_index: int) -> pdfium.PdfPage:
        self._close_page()
        self._page = self._document[page_index]
        return self._page

    def _open(self, *, path: str | None = None, data: bytes = b"") -> Frame:
        self._pdf_doc = pdfium.PdfDocument(data if path is None else Path(path))
        return Frame(header={"nb_pages": len(self._pdf_doc)})

    def _page_sizes(self) -> Frame:
        """The size of each page, read from the page tree without loading the pages, up to the first that has none to read."""
        page_sizes: list[tuple[float, float]] = []
        unreadable: str | None = None
        for page_index in range(len(self._document)):
            try:
                page_sizes.append(self._document.get_page_size(page_index))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
            except pdfium.PdfiumError as exc:
                unreadable = str(exc)
                break
        return Frame(header={"page_sizes": page_sizes, "unreadable": unreadable})

    def _draw_page(self, *, page_index: int, scale: float) -> Frame:
        page = self._load_page(page_index=page_index)
        try:
            # The bitmap is one block of memory of Python's, with no gap between its rows, which is sent as it is.
            bitmap = page.render(  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
                scale=scale,  # pyright: ignore[reportArgumentType]
                force_bitmap_format=FPDFBitmap_BGRA,  # always 4-channel
                rev_byteorder=True,  # so we get RGBA
            )
        finally:
            self._close_page()
        return Frame(header={"width": bitmap.width, "height": bitmap.height}, body=memoryview(bitmap.buffer).cast("B"))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]

    def _load_text(self, *, page_index: int) -> Frame:
        self._text_page = self._load_page(page_index=page_index).get_textpage()
        return Frame(header={"nb_characters": self._text_page.count_chars()})

    def _take_text(self) -> Frame:
        if self._text_page is None:
            msg = "No page's text is loaded."
            raise LookupError(msg)
        text: str = self._text_page.get_text_bounded()  # pyright: ignore[reportUnknownMemberType]
        self._close_page()
        return Frame(header={}, body=text.encode("utf-8", errors="surrogatepass"))

    def _load_images(self, *, page_index: int, max_depth: int) -> Frame:
        page = self._load_page(page_index=page_index)
        page_objects = cast("Iterator[Any]", page.get_objects(max_depth=max_depth))  # pyright: ignore[reportUnknownMemberType]
        self._page_objects = page_objects
        self._next_object = next(page_objects, None)
        return Frame(header={"is_over": self._next_object is None})

    def _next_image(self, *, max_objects: int) -> Frame:
        """Go through the page's objects up to its next image, or through `max_objects` of them."""
        self._image = None
        nb_objects = 0
        while self._next_object is not None and nb_objects < max_objects and self._image is None:
            if isinstance(self._next_object, PdfImage):
                self._image = self._next_object
            self._next_object = next(self._page_objects, None)
            nb_objects += 1
        image: dict[str, Any] | None = None
        if self._image is not None:
            width, height = self._image.get_px_size()
            image = {"width": width, "height": height, "position": self._image.get_bounds(), "filters": self._image.get_filters()}
        return Frame(header={"nb_objects": nb_objects, "image": image, "is_over": self._next_object is None})

    def _image_data(self) -> Frame:
        """The image's own data, with its simple filters undone: the file itself for a JPEG."""
        return Frame(header={}, body=self._current_image_data())

    def _current_image_data(self) -> bytes:
        return bytes(self._current_image.get_data(decode_simple=True))  # pyright: ignore[reportUnknownArgumentType]

    def _image_jpeg_2000_pixels(self) -> Frame:
        return Frame(header={"pixels": jpeg_2000_pixels(data=self._current_image_data())})

    def _image_encoded(self, *, image_format: str) -> Frame:
        """The image decoded by PDFium, then encoded by Pillow in one of its formats."""
        try:
            pil_image = self._current_image.get_bitmap().to_pil()
        except pdfium.PdfiumError as exc:
            # pypdfium2 names the image by its address in memory, which changes from one reading of a document to the next.
            msg = "Failed to get bitmap buffer (null pointer returned)"
            raise pdfium.PdfiumError(msg) from exc
        encoded = BytesIO()
        pil_image.save(encoded, format=image_format)
        pil_image.close()
        return Frame(header={}, body=encoded.getvalue())


def _failure_of(*, exc: Exception) -> Frame:
    match exc:
        case pdfium.PdfiumError():
            failure = PDFIUM_FAILURE
        case MemoryError():
            failure = MEMORY_FAILURE
        case ValueError():
            failure = VALUE_FAILURE
        case OSError():
            failure = SYSTEM_FAILURE
        case _:
            failure = OTHER_FAILURE
    message = f"{type(exc).__name__}: {exc}" if failure == OTHER_FAILURE else str(exc)
    return Frame(header={"failure": failure, "message": message})


def _answer_of(*, reader: PdfReader, request: Frame) -> Frame:
    try:
        return reader.answer(request)
    except Exception as exc:  # ruff: ignore[blind-except] - whatever PDFium's bindings and Pillow raise is the other side's to judge
        return _failure_of(exc=exc)


def _memory_returner() -> Callable[[], object]:
    """What gives the system back the memory this process has freed, where its allocator keeps it, as Linux's usual one does.

    A document stays open while its page views are stored, and between two pages its process then holds little, however much
    a page took.
    """
    malloc_trim = getattr(ctypes.CDLL(None), "malloc_trim", None) if sys.platform == "linux" else None
    return lambda: None if malloc_trim is None else malloc_trim(0)


def main() -> None:
    requests = sys.stdin.buffer
    # The standard output under another number, the number itself leading nowhere from now on, so that nothing a library prints
    # comes between two frames. Nor is it `sys.stdout.buffer`, which with PYTHONUNBUFFERED set may write a part of what it is
    # given and leave the rest.
    answers = BufferedWriter(FileIO(os.dup(sys.stdout.fileno()), "w"))
    with open(os.devnull, "wb") as nowhere:
        os.dup2(nowhere.fileno(), sys.stdout.fileno())
    return_memory = _memory_returner()
    write_start(stream=answers)
    reader = PdfReader()
    while True:
        try:
            request = read_frame(stream=requests)
        except EOFError:
            return
        # The answer is given no name, so that a page's pixels are gone before the next page is drawn.
        write_frame(_answer_of(reader=reader, request=request), stream=answers)
        if not reader.has_page:
            return_memory()


if __name__ == "__main__":
    main()
