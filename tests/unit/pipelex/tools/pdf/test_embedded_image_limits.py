"""A PDF extraction decodes its embedded images within pixel limits, and stops once it keeps the images it was asked for."""

import asyncio
from typing import Any

import pytest
from PIL import Image
from pypdfium2 import PdfiumError
from pytest_mock import MockerFixture

from pipelex.cogt.extract import extracted_images_tally
from pipelex.cogt.extract.extract_output import ExtractedImageFromPage
from pipelex.config import PDF_READING_FALLBACK
from pipelex.providers.pypdfium2.pypdfium2_worker import Pypdfium2Worker
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.work_policy import WorkMeasure, WorkPlace
from pipelex.tools.misc.image_utils import ImageFormat
from pipelex.tools.pdf import pdf_reader_program
from pipelex.tools.pdf import pypdfium2_renderer as renderer_module
from pipelex.tools.pdf.pdf_reading_config import PdfReadingConfig
from pipelex.tools.pdf.pypdfium2_renderer import pypdfium2_renderer
from pipelex.tools.pdf.reading_turns import ReadingTurns
from tests.helpers.pdf_reading import ReaderCalls, read_pdfs_here
from tests.helpers.recording_work_policy import recording_work_policy
from tests.unit.pipelex.tools.pdf.pdf_builder import (
    blank_pages_pdf,
    gray_image_xobject,
    jpeg_2000_image_xobject,
    jpeg_image_xobject,
    pages_with_images_pdf,
    pdf_data_url,
    text_pages_pdf,
    unreadable_jpeg_2000_image_xobject,
)


def _limits(**overrides: int) -> PdfReadingConfig:
    return PDF_READING_FALLBACK.model_copy(update=overrides)


def _image_size(image: ExtractedImageFromPage) -> tuple[int, int]:
    assert image.size is not None
    return (image.size.width, image.size.height)


def _image_sizes(all_images: dict[int, list[ExtractedImageFromPage]]) -> dict[int, list[tuple[int, int]]]:
    return {page: [_image_size(image) for image in images] for page, images in all_images.items()}


@pytest.mark.asyncio(loop_scope="class")
class TestEmbeddedImageLimits:
    async def test_extraction_stops_once_it_keeps_the_images_asked_for(self, mocker: MockerFixture):
        reader_calls = ReaderCalls(mocker=mocker)
        pdf = pages_with_images_pdf(page_images=[[gray_image_xobject(width=8, height=8)] for _ in range(4)])

        all_images = await pypdfium2_renderer.extract_embedded_images_from_pdf(pdf_input=pdf, limits=_limits(), max_nb_images=2)

        assert _image_sizes(all_images) == {1: [(8, 8)], 2: [(8, 8)]}
        assert reader_calls.count("image_encoded") == 2

    async def test_without_a_maximum_every_image_is_kept(self):
        pdf = pages_with_images_pdf(page_images=[[gray_image_xobject(width=8, height=8)], [gray_image_xobject(width=6, height=4)]])

        all_images = await pypdfium2_renderer.extract_embedded_images_from_pdf(pdf_input=pdf, limits=_limits(), max_nb_images=None)

        assert _image_sizes(all_images) == {1: [(8, 8)], 2: [(6, 4)]}

    async def test_an_image_is_placed_where_its_page_draws_it(self):
        pdf = pages_with_images_pdf(page_images=[[gray_image_xobject(width=8, height=6), jpeg_image_xobject(width=16, height=8)]])

        all_images = await pypdfium2_renderer.extract_embedded_images_from_pdf(pdf_input=pdf, limits=_limits(), max_nb_images=None)

        assert _image_sizes(all_images) == {1: [(8, 6), (16, 8)]}
        places = [image.bounding_box for image in all_images[1]]
        assert [(place.top_left_x, place.top_left_y, place.bottom_right_x, place.bottom_right_y) for place in places if place is not None] == [
            (0, 20, 20, 0),
            (25, 20, 45, 0),
        ]

    async def test_an_image_that_cannot_be_decoded_fails_with_the_same_words_at_each_reading(self):
        # A JPEG 2000 image in colours, which its page declares gray.
        image = jpeg_2000_image_xobject(width=20, height=20, declared_width=20, declared_height=20, mode="RGB")
        pdf = pages_with_images_pdf(page_images=[[image]])

        for _ in range(2):
            with pytest.raises(PdfiumError, match=r"^Failed to get bitmap buffer \(null pointer returned\)$"):
                await pypdfium2_renderer.extract_embedded_images_from_pdf(pdf_input=pdf, limits=_limits(), max_nb_images=None)

    @pytest.mark.parametrize(
        ("limit_overrides", "expected_sizes"),
        [
            pytest.param(
                {"max_embedded_image_pixels": 1_000}, {1: [(20, 20), (30, 30)], 2: [(30, 30)]}, id="an-image-past-its-own-limit-is-left-out"
            ),
            pytest.param(
                {"max_embedded_images_pixels": 1_500},
                {1: [(20, 20), (30, 30)], 2: []},
                id="the-images-past-the-document-limit-are-left-out",
            ),
        ],
    )
    async def test_images_past_the_pixel_limits_are_left_out_undecoded(
        self,
        mocker: MockerFixture,
        limit_overrides: dict[str, int],
        expected_sizes: dict[int, list[tuple[int, int]]],
    ):
        reader_calls = ReaderCalls(mocker=mocker)
        pdf = pages_with_images_pdf(
            page_images=[
                [gray_image_xobject(width=20, height=20), gray_image_xobject(width=30, height=30)],
                [gray_image_xobject(width=40, height=40), gray_image_xobject(width=30, height=30)],
            ]
        )

        all_images = await pypdfium2_renderer.extract_embedded_images_from_pdf(pdf_input=pdf, limits=_limits(**limit_overrides), max_nb_images=None)

        assert _image_sizes(all_images) == expected_sizes
        assert reader_calls.count("image_encoded") == sum(len(sizes) for sizes in expected_sizes.values())

    async def test_a_jpeg_kept_as_it_is_is_not_counted_against_the_pixel_limits(self):
        pdf = pages_with_images_pdf(page_images=[[jpeg_image_xobject(width=40, height=30)]])

        all_images = await pypdfium2_renderer.extract_embedded_images_from_pdf(
            pdf_input=pdf,
            limits=_limits(max_embedded_image_pixels=1, max_embedded_images_pixels=1),
            max_nb_images=None,
        )

        [image] = all_images[1]
        assert image.image_format == ImageFormat.JPEG
        assert _image_size(image) == (40, 30)
        assert image.actual_bytes is not None
        assert image.actual_bytes.startswith(b"\xff\xd8")

    async def test_the_extract_worker_keeps_the_images_asked_for_on_the_first_pages(self, mocker: MockerFixture):
        worker = object.__new__(Pypdfium2Worker)
        job: Any = mocker.MagicMock()
        job.extract_input.image_uri = None
        job.extract_input.document_uri = pdf_data_url(
            data=pages_with_images_pdf(page_images=[[gray_image_xobject(width=8, height=8)] for _ in range(3)]),
        )
        job.job_params.max_nb_images = 1

        output = await worker._extract_pages(extract_job=job)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert sorted(output.pages) == [1, 2, 3]
        assert [len(page.extracted_images) for page in output.pages.values()] == [1, 0, 0]

    @pytest.mark.parametrize("is_bare", [False, True], ids=["file", "bare-image"])
    async def test_a_jpeg_2000_image_is_counted_at_the_size_it_decodes_into(self, mocker: MockerFixture, is_bare: bool):
        reader_calls = ReaderCalls(mocker=mocker)
        pdf = pages_with_images_pdf(
            page_images=[
                [
                    jpeg_2000_image_xobject(width=40, height=30, declared_width=1, declared_height=1, is_bare=is_bare),
                    jpeg_2000_image_xobject(width=20, height=30, declared_width=20, declared_height=30, is_bare=is_bare),
                ]
            ]
        )

        all_images = await pypdfium2_renderer.extract_embedded_images_from_pdf(
            pdf_input=pdf, limits=_limits(max_embedded_image_pixels=1_199), max_nb_images=None
        )

        assert _image_sizes(all_images) == {1: [(20, 30)]}
        assert reader_calls.count("image_encoded") == 1

    @pytest.mark.parametrize(
        ("mode", "nb_components", "counted_pixels"),
        [
            pytest.param("RGB", None, 200, id="colours"),
            pytest.param("RGBA", None, 200, id="colours-and-transparency"),
            pytest.param("L", 5, 200, id="four-inks-and-transparency"),
            pytest.param("L", 8, 1_600, id="eight-components"),
        ],
    )
    async def test_the_components_of_a_jpeg_2000_image_are_counted_past_those_of_an_ordinary_one(
        self, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch, mode: str, nb_components: int | None, counted_pixels: int
    ):
        # Read here, where the decoding can be replaced: the image holds more components than it has data for.
        read_pdfs_here(monkeypatch=monkeypatch)
        decode = mocker.patch.object(pdf_reader_program.PdfImage, "get_bitmap")
        decode.return_value.to_pil.return_value = Image.new("L", (20, 10))
        image = jpeg_2000_image_xobject(width=20, height=10, declared_width=20, declared_height=10, mode=mode, nb_components=nb_components)
        pdf = pages_with_images_pdf(page_images=[[image]])

        for max_pixels in (counted_pixels - 1, counted_pixels):
            await pypdfium2_renderer.extract_embedded_images_from_pdf(
                pdf_input=pdf, limits=_limits(max_embedded_image_pixels=max_pixels), max_nb_images=None
            )

        assert decode.call_count == 1

    async def test_a_jpeg_2000_image_declared_past_the_limits_is_left_out_unread(self, mocker: MockerFixture):
        reader_calls = ReaderCalls(mocker=mocker)
        pdf = pages_with_images_pdf(page_images=[[jpeg_2000_image_xobject(width=4, height=4, declared_width=40, declared_height=30)]])

        all_images = await pypdfium2_renderer.extract_embedded_images_from_pdf(
            pdf_input=pdf, limits=_limits(max_embedded_image_pixels=1_199), max_nb_images=None
        )

        assert _image_sizes(all_images) == {1: []}
        assert reader_calls.count("image_jpeg_2000_pixels") == 0

    async def test_a_jpeg_2000_image_whose_size_cannot_be_read_is_left_out(self, mocker: MockerFixture):
        reader_calls = ReaderCalls(mocker=mocker)
        pdf = pages_with_images_pdf(page_images=[[unreadable_jpeg_2000_image_xobject(declared_width=4, declared_height=4)]])

        all_images = await pypdfium2_renderer.extract_embedded_images_from_pdf(pdf_input=pdf, limits=_limits(), max_nb_images=None)

        assert _image_sizes(all_images) == {1: []}
        assert reader_calls.count("image_encoded") == 0

    @pytest.mark.parametrize("image", [jpeg_image_xobject(width=20, height=10), gray_image_xobject(width=20, height=10)], ids=["jpeg", "gray"])
    async def test_an_image_shown_in_several_places_is_held_once(self, image: bytes):
        """A letterhead on each page is one image, which each page lists."""
        pdf = pages_with_images_pdf(page_images=[[image], [image], [image]])

        with recording_work_policy() as policy:
            all_images = await pypdfium2_renderer.extract_embedded_images_from_pdf(pdf_input=pdf, limits=_limits(), max_nb_images=None)

        [held_bytes] = {id(images[0].actual_bytes): images[0].actual_bytes for images in all_images.values()}.values()
        assert held_bytes is not None
        assert _image_sizes(all_images) == {1: [(20, 10)], 2: [(20, 10)], 3: [(20, 10)]}
        items = policy.amounts_at(place=WorkPlace.EXTRACTED_IMAGES, measure=WorkMeasure.ITEMS)
        assert sorted(set(items)) == [0, 1, 2, 3]
        assert max(policy.amounts_at(place=WorkPlace.EXTRACTED_IMAGES, measure=WorkMeasure.BYTES)) == len(held_bytes)

    async def test_a_refusal_ends_the_extraction_before_the_next_image_is_decoded(self, mocker: MockerFixture):
        reader_calls = ReaderCalls(mocker=mocker)
        pdf = pages_with_images_pdf(page_images=[[gray_image_xobject(width=side, height=8) for side in (4, 5, 6)]])

        with (
            recording_work_policy(limits={WorkPlace.EXTRACTED_IMAGES: 2}, limited_measure=WorkMeasure.ITEMS),
            pytest.raises(WorkRefusedError),
        ):
            await pypdfium2_renderer.extract_embedded_images_from_pdf(pdf_input=pdf, limits=_limits(), max_nb_images=None)

        assert reader_calls.count("image_encoded") == 2

    async def test_every_page_of_a_document_showing_no_image_is_asked_about_read_once_and_listed(
        self, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch
    ):
        # Read here, since waiting a second on the reading process asks the policy once more.
        read_pdfs_here(monkeypatch=monkeypatch)
        reader_calls = ReaderCalls(mocker=mocker)
        pdf = blank_pages_pdf(page_sizes=[(100, 100)] * 3)

        with recording_work_policy() as policy:
            all_images = await pypdfium2_renderer.extract_embedded_images_from_pdf(pdf_input=pdf, limits=_limits(), max_nb_images=None)

        assert all_images == {1: [], 2: [], 3: []}
        assert policy.amounts_at(place=WorkPlace.EXTRACTED_IMAGES, measure=WorkMeasure.ITEMS) == [0, 0, 0]
        assert reader_calls.count("load_images") == 3

    async def test_the_time_a_page_takes_is_stated_before_the_next_one(self, mocker: MockerFixture):
        clock = iter(range(0, 1_000, 10))
        mocker.patch.object(extracted_images_tally.time, "monotonic", side_effect=lambda: next(clock))
        reader_calls = ReaderCalls(mocker=mocker)
        pdf = blank_pages_pdf(page_sizes=[(100, 100)] * 5)

        with (
            recording_work_policy(limits={WorkPlace.EXTRACTED_IMAGES: 35}, limited_measure=WorkMeasure.SECONDS) as policy,
            pytest.raises(WorkRefusedError),
        ):
            await pypdfium2_renderer.extract_embedded_images_from_pdf(pdf_input=pdf, limits=_limits(), max_nb_images=None)

        # Each page reads the clock as it begins, as it asks and as it ends, and the time between two pages is not counted.
        assert policy.amounts_at(place=WorkPlace.EXTRACTED_IMAGES, measure=WorkMeasure.SECONDS) == [10, 30, 50]
        assert policy.amounts_at(place=WorkPlace.EXTRACTED_IMAGES, measure=WorkMeasure.ITEMS) == [0, 0, 0]
        assert reader_calls.count("load_images") == 2
        assert reader_calls.nb_closed == 1

    async def test_the_work_policy_is_asked_as_the_objects_of_a_page_are_gone_through(self, mocker: MockerFixture):
        mocker.patch.object(renderer_module, "_PAGE_OBJECTS_BETWEEN_QUESTIONS", 2)
        pdf = pages_with_images_pdf(page_images=[[gray_image_xobject(width=8, height=8)] * 5])

        with recording_work_policy() as policy:
            await pypdfium2_renderer.extract_embedded_images_from_pdf(pdf_input=pdf, limits=_limits(), max_nb_images=None)

        # Before the page and at every second object of it, beside the one before each image and the one about the bytes they share.
        assert policy.amounts_at(place=WorkPlace.EXTRACTED_IMAGES, measure=WorkMeasure.ITEMS) == [0, 0, 1, 1, 2, 2, 3, 4, 4, 5]

    async def test_another_document_is_read_between_the_pages_of_a_long_one(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(renderer_module, "_PAGE_TURNS", ReadingTurns(max_turns=1))
        ended: list[str] = []

        async def read_images() -> None:
            pdf = blank_pages_pdf(page_sizes=[(100, 100)] * 200)
            await pypdfium2_renderer.extract_embedded_images_from_pdf(pdf_input=pdf, limits=_limits(), max_nb_images=None)
            ended.append("images of the long one")

        async def read_text() -> None:
            await pypdfium2_renderer.extract_text_from_pdf_pages(pdf_input=text_pages_pdf(page_texts=["Note"]))
            ended.append("text of the short one")

        images_read = asyncio.create_task(read_images())
        await asyncio.sleep(0)
        await asyncio.gather(images_read, read_text())

        assert ended == ["text of the short one", "images of the long one"]
