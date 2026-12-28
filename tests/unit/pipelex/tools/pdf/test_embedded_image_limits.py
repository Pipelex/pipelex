"""A PDF extraction decodes its embedded images within pixel limits, and stops once it keeps the images it was asked for."""

from typing import Any

import pytest
from pytest_mock import MockerFixture

from pipelex.cogt.extract.extract_output import ExtractedImageFromPage
from pipelex.config import PDF_READING_FALLBACK
from pipelex.providers.pypdfium2.pypdfium2_worker import Pypdfium2Worker
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.work_policy import WorkMeasure, WorkPlace
from pipelex.tools.misc.image_utils import ImageFormat
from pipelex.tools.pdf import pypdfium2_renderer as renderer_module
from pipelex.tools.pdf.pdf_reading_config import PdfReadingConfig
from pipelex.tools.pdf.pypdfium2_renderer import pypdfium2_renderer
from tests.helpers.recorded_work_policy import amounts_asked, recorded_work_policy
from tests.unit.pipelex.tools.pdf.pdf_builder import (
    gray_image_xobject,
    jpeg_2000_image_xobject,
    jpeg_image_xobject,
    pages_with_images_pdf,
    pdf_data_url,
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
        original = renderer_module._extract_image_from_pdf_object  # ruff: ignore[private-member-access] # pyright: ignore[reportPrivateUsage]
        extract_image = mocker.patch.object(renderer_module, "_extract_image_from_pdf_object", side_effect=original)
        pdf = pages_with_images_pdf(page_images=[[gray_image_xobject(width=8, height=8)] for _ in range(4)])

        all_images = await pypdfium2_renderer.extract_embedded_images_from_pdf(pdf_input=pdf, limits=_limits(), max_nb_images=2)

        assert _image_sizes(all_images) == {1: [(8, 8)], 2: [(8, 8)]}
        assert extract_image.call_count == 2

    async def test_without_a_maximum_every_image_is_kept(self):
        pdf = pages_with_images_pdf(page_images=[[gray_image_xobject(width=8, height=8)], [gray_image_xobject(width=6, height=4)]])

        all_images = await pypdfium2_renderer.extract_embedded_images_from_pdf(pdf_input=pdf, limits=_limits(), max_nb_images=None)

        assert _image_sizes(all_images) == {1: [(8, 8)], 2: [(6, 4)]}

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
        get_bitmap = mocker.spy(renderer_module.PdfImage, "get_bitmap")
        pdf = pages_with_images_pdf(
            page_images=[
                [gray_image_xobject(width=20, height=20), gray_image_xobject(width=30, height=30)],
                [gray_image_xobject(width=40, height=40), gray_image_xobject(width=30, height=30)],
            ]
        )

        all_images = await pypdfium2_renderer.extract_embedded_images_from_pdf(pdf_input=pdf, limits=_limits(**limit_overrides), max_nb_images=None)

        assert _image_sizes(all_images) == expected_sizes
        assert get_bitmap.call_count == sum(len(sizes) for sizes in expected_sizes.values())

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
        get_bitmap = mocker.spy(renderer_module.PdfImage, "get_bitmap")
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
        assert get_bitmap.call_count == 1

    async def test_a_jpeg_2000_image_declared_past_the_limits_is_left_out_unread(self, mocker: MockerFixture):
        get_data = mocker.spy(renderer_module.PdfImage, "get_data")
        pdf = pages_with_images_pdf(page_images=[[jpeg_2000_image_xobject(width=4, height=4, declared_width=40, declared_height=30)]])

        all_images = await pypdfium2_renderer.extract_embedded_images_from_pdf(
            pdf_input=pdf, limits=_limits(max_embedded_image_pixels=1_199), max_nb_images=None
        )

        assert _image_sizes(all_images) == {1: []}
        assert get_data.call_count == 0

    async def test_a_jpeg_2000_image_whose_size_cannot_be_read_is_left_out(self, mocker: MockerFixture):
        get_bitmap = mocker.spy(renderer_module.PdfImage, "get_bitmap")
        pdf = pages_with_images_pdf(page_images=[[unreadable_jpeg_2000_image_xobject(declared_width=4, declared_height=4)]])

        all_images = await pypdfium2_renderer.extract_embedded_images_from_pdf(pdf_input=pdf, limits=_limits(), max_nb_images=None)

        assert _image_sizes(all_images) == {1: []}
        assert get_bitmap.call_count == 0

    @pytest.mark.parametrize("image", [jpeg_image_xobject(width=20, height=10), gray_image_xobject(width=20, height=10)], ids=["jpeg", "gray"])
    async def test_an_image_shown_in_several_places_is_held_once(self, image: bytes):
        """A letterhead on each page is one image, which each page lists."""
        pdf = pages_with_images_pdf(page_images=[[image], [image], [image]])

        with recorded_work_policy() as requests:
            all_images = await pypdfium2_renderer.extract_embedded_images_from_pdf(pdf_input=pdf, limits=_limits(), max_nb_images=None)

        [held_bytes] = {id(images[0].actual_bytes): images[0].actual_bytes for images in all_images.values()}.values()
        assert held_bytes is not None
        assert _image_sizes(all_images) == {1: [(20, 10)], 2: [(20, 10)], 3: [(20, 10)]}
        items = amounts_asked(requests=requests, place=WorkPlace.EXTRACTED_IMAGES, measure=WorkMeasure.ITEMS)
        assert sorted(set(items)) == [1, 2, 3]
        assert max(amounts_asked(requests=requests, place=WorkPlace.EXTRACTED_IMAGES, measure=WorkMeasure.BYTES)) == 2 * len(held_bytes)

    async def test_a_refusal_ends_the_extraction_before_the_next_image_is_decoded(self, mocker: MockerFixture):
        decode = mocker.spy(renderer_module.PdfImage, "get_bitmap")
        pdf = pages_with_images_pdf(page_images=[[gray_image_xobject(width=side, height=8) for side in (4, 5, 6)]])

        with (
            recorded_work_policy(limits={(WorkPlace.EXTRACTED_IMAGES, WorkMeasure.ITEMS): 2}),
            pytest.raises(WorkRefusedError, match="At most 2 items here"),
        ):
            await pypdfium2_renderer.extract_embedded_images_from_pdf(pdf_input=pdf, limits=_limits(), max_nb_images=None)

        assert decode.call_count == 2
