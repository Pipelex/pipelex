"""A page reads as its text, and a file held in a structure or a composite is written without its public link."""

from collections.abc import Callable
from enum import StrEnum

import pytest
from pydantic import Field, field_serializer

from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.composite_content import CompositeContent
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.exceptions import StoredValueNotLoadedError
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.page_content import PageContent
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.text_and_images_content import TextAndImagesContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.tools.typing.pydantic_utils import ExtraFieldAttribute
from tests.unit.pipelex.core.stuffs.stored_value.cases import STORED_TEXT, StoredValueCases

_TOKEN = "FAKE-SESSION-TOKEN"
_SIGNED_LINK = f"https://bucket.example.com/file?X-Amz-Security-Token={_TOKEN}"
_IMAGE_URL = "pipelex-storage://org/strap.png"
_DOCUMENT_URL = "pipelex-storage://org/sheet.pdf"
_AUDIO_URL = "pipelex-storage://org/call.wav"
_PAGE_TEXT = "# Straps\n\nLeather strap: 12 EUR"
_IMAGE_BYTES = "aGVsbG8gd29ybGQ="


def _make_image(*, caption: str | None = None) -> ImageContent:
    return ImageContent(url=_IMAGE_URL, public_url=_SIGNED_LINK, caption=caption, mime_type="image/png")


def _make_page(*, text: TextContent | None = None) -> PageContent:
    return PageContent(
        text_and_images=TextAndImagesContent(text=text or TextContent(text=_PAGE_TEXT), images=[_make_image(caption="strap"), _make_image()]),
        page_view=_make_image(),
    )


def _make_stored_text() -> TextContent:
    return TextContent.model_validate(StoredValueCases.TEXT_REFERENCE)


class _RefinedPage(PageContent):
    """What a concept refining `Page` is given: a class adding no field."""


class _NumberedPage(PageContent):
    number: int
    note: str | None = None


class _PhotoOfPlace(ImageContent):
    place: str
    secret: str = Field(json_schema_extra={ExtraFieldAttribute.IS_HIDDEN: True})


class _SignedTextAndImages(TextAndImagesContent):
    author: str


class _Material(StrEnum):
    RAW = "raw"

    def display_name(self) -> str:
        return "Raw metal"


class _PageOfMaterial(PageContent):
    material: _Material


class _PhotoOfMaterial(ImageContent):
    material: _Material


class _PageKeepingItsText(PageContent):
    text_and_images: TextAndImagesContent = Field(json_schema_extra={ExtraFieldAttribute.IS_HIDDEN: True})


class _TextAndImagesKeepingItsText(TextAndImagesContent):
    text: TextContent | None = Field(default=None, json_schema_extra={ExtraFieldAttribute.IS_HIDDEN: True})


class _PageLeavingItsTextOut(PageContent):
    text_and_images: TextAndImagesContent = Field(exclude=True)


class _PageWithSecret(PageContent):
    secret: str = Field(exclude=True)


class _PhotoWithSecret(ImageContent):
    secret: str = Field(exclude=True)


class _Product(StructuredContent):
    name: str
    note: str | None = None
    photo: ImageContent
    sheet: DocumentContent
    recording: AudioContent
    pages: list[PageContent]
    gallery: dict[str, ImageContent]
    extract: TextAndImagesContent


class _PageHolder(StructuredContent):
    page: PageContent


class _ImageHolder(StructuredContent):
    photo: ImageContent


class _SerializingHolder(StructuredContent):
    photo: ImageContent

    @field_serializer("photo")
    def serialize_photo(self, photo: ImageContent) -> dict[str, str | None]:
        return {"seen_as": photo.caption}


def _make_product() -> _Product:
    return _Product(
        name="Strap",
        photo=_make_image(caption="front"),
        sheet=DocumentContent(url=_DOCUMENT_URL, public_url=_SIGNED_LINK, title="Spec sheet"),
        recording=AudioContent(url=_AUDIO_URL, public_url=_SIGNED_LINK, title="Sales call"),
        pages=[_make_page()],
        gallery={"side": _make_image(caption="side view")},
        extract=TextAndImagesContent(text=TextContent(text="Extracted words"), images=[_make_image()]),
    )


def _as_is(content: StructuredContent) -> StuffContent:
    return content


def _page_in_structure(page: PageContent) -> StuffContent:
    return _PageHolder(page=page)


def _page_in_composite(page: PageContent) -> StuffContent:
    return CompositeContent.model_validate({"page": page})


def _as_composite(content: StructuredContent) -> CompositeContent:
    return CompositeContent.model_validate({field_name: getattr(content, field_name) for field_name in type(content).model_fields})


class TestHeldFormRendering:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("page_class", [PageContent, _RefinedPage])
    async def test_a_page_reads_as_its_text(self, page_class: type[PageContent]) -> None:
        page = page_class.model_validate(dict(_make_page()))
        assert page.rendered_plain() == _PAGE_TEXT
        assert page.rendered_markdown() == _PAGE_TEXT
        assert await page.rendered_plain_async() == _PAGE_TEXT
        assert await page.rendered_markdown_async() == _PAGE_TEXT

    def test_a_list_of_pages_reads_as_their_texts(self) -> None:
        pages: ListContent[PageContent] = ListContent(items=[_make_page(), _make_page()])
        rendered = pages.rendered_plain()
        assert rendered == f"\n • item #1:\n\n{_PAGE_TEXT}\n\n • item #2:\n\n{_PAGE_TEXT}\n"

    def test_a_page_without_text_is_empty(self) -> None:
        page = PageContent(text_and_images=TextAndImagesContent(images=[_make_image()]), page_view=_make_image())
        assert not page.rendered_plain()

    def test_a_page_class_adding_fields_keeps_them(self) -> None:
        page = _NumberedPage(number=7, **dict(_make_page()))
        rendered = page.rendered_markdown()
        assert "# number: 7" in rendered
        assert "# note: None" in rendered
        assert f"# text_and_images\n\n{_PAGE_TEXT}" in rendered
        assert _IMAGE_URL in rendered, "The page view is a file like any other the structure holds"
        assert _TOKEN not in rendered
        assert "number: 7" in _PageHolder(page=page).rendered_markdown()

    @pytest.mark.parametrize("make_holder", [_as_is, _as_composite], ids=["structure", "composite"])
    def test_files_and_pages_held_by_another_value(self, make_holder: Callable[[StructuredContent], StuffContent]) -> None:
        rendered = make_holder(_make_product()).rendered_markdown()

        assert _TOKEN not in rendered
        assert "public_url" not in rendered
        # The holder's own empty field still tells the model that it is empty; a file's do not.
        assert rendered.count("None") == 1
        assert "# note: None" in rendered
        assert f"# photo\n\n## url: {_IMAGE_URL}\n\n## caption: front\n\n## mime_type: image/png" in rendered
        assert f"## url: {_DOCUMENT_URL}\n\n## title: Spec sheet" in rendered
        assert f"## url: {_AUDIO_URL}\n\n## title: Sales call" in rendered
        assert "### caption: side view" in rendered
        assert "Leather strap: 12 EUR" in rendered
        assert "text_and_images" not in rendered
        assert "# extract: Extracted words" in rendered

    @pytest.mark.parametrize("make_holder", [_as_is, _as_composite], ids=["structure", "composite"])
    def test_the_bytes_of_a_data_url_are_not_written(self, make_holder: Callable[[StructuredContent], StuffContent]) -> None:
        photo = ImageContent(url=f"data:image/png;base64,{_IMAGE_BYTES}", caption="inline")
        rendered = make_holder(_ImageHolder(photo=photo)).rendered_markdown()
        assert _IMAGE_BYTES not in rendered
        assert "inline" in rendered

    def test_a_file_class_keeps_its_own_fields_and_hides_its_hidden_ones(self) -> None:
        photo = _PhotoOfPlace(url=_IMAGE_URL, public_url=_SIGNED_LINK, place="Lyon", secret="unseen")
        rendered = _ImageHolder(photo=photo).rendered_markdown()
        assert "## place: Lyon" in rendered
        assert "unseen" not in rendered

    @pytest.mark.parametrize("make_holder", [_as_is, _as_composite], ids=["structure", "composite"])
    def test_a_text_and_images_class_keeps_its_own_fields(self, make_holder: Callable[[StructuredContent], StuffContent]) -> None:
        extract = _SignedTextAndImages(text=TextContent(text="Words"), images=[_make_image()], author="Ana")
        rendered = make_holder(_make_product().model_copy(update={"extract": extract})).rendered_markdown()
        assert "author: Ana" in rendered
        assert "Words" in rendered
        assert _TOKEN not in rendered

    def test_a_hidden_text_is_not_written(self) -> None:
        kept_page = _PageKeepingItsText.model_validate(dict(_make_page()))
        kept_text = _TextAndImagesKeepingItsText(text=TextContent(text=_PAGE_TEXT), images=[_make_image()])
        page_of_kept_text = PageContent(text_and_images=kept_text, page_view=_make_image())
        for page in (kept_page, page_of_kept_text):
            for rendered in (page.rendered_markdown(), _PageHolder(page=page).rendered_markdown()):
                assert "Leather strap" not in rendered
                assert _IMAGE_URL in rendered
                assert _TOKEN not in rendered

    def test_a_composite_leaves_out_what_a_model_leaves_out_of_its_dump(self) -> None:
        composite = CompositeContent.model_validate(
            {
                "photo": _PhotoWithSecret(url=_IMAGE_URL, public_url=_SIGNED_LINK, caption="front", secret="unseen"),
                "page": _PageWithSecret(secret="unseen", **dict(_make_page())),
                "other": _PageLeavingItsTextOut(text_and_images=TextAndImagesContent(text=TextContent(text="unseen")), page_view=_make_image()),
            }
        )
        rendered = composite.rendered_markdown()
        assert "unseen" not in rendered
        assert "caption: front" in rendered
        assert "Leather strap" in rendered
        assert _TOKEN not in rendered

    def test_a_choice_is_written_by_its_display_name(self) -> None:
        page = _PageOfMaterial(material=_Material.RAW, **dict(_make_page()))
        photo = _PhotoOfMaterial(url=_IMAGE_URL, material=_Material.RAW)
        for content in (page, _PageHolder(page=page), _ImageHolder(photo=photo)):
            assert "material: Raw metal" in content.rendered_markdown()

    def test_a_composite_keeps_what_a_model_writes_in_its_own_way(self) -> None:
        composite = CompositeContent.model_validate({"holder": _SerializingHolder(photo=_make_image(caption="front"))})
        assert "seen_as: front" in composite.rendered_markdown()

    @pytest.mark.parametrize(
        "make_holder",
        [_as_is, _page_in_structure, _page_in_composite],
        ids=["alone", "structure", "composite"],
    )
    def test_a_page_whose_text_is_stored(self, make_holder: Callable[[PageContent], StuffContent]) -> None:
        with pytest.raises(StoredValueNotLoadedError):
            make_holder(_make_page(text=_make_stored_text())).rendered_plain()

        loaded_text = _make_stored_text()
        loaded_text.accept_loaded_text(text=STORED_TEXT)
        assert STORED_TEXT in make_holder(_make_page(text=loaded_text)).rendered_plain()

    def test_the_data_of_a_value_keeps_the_public_link(self) -> None:
        """JSON and HTML are asked for by name, and an application reads the link there."""
        product = _make_product()
        assert product.smart_dump()["photo"]["public_url"] == _SIGNED_LINK
        assert _TOKEN in product.rendered_json()
        assert _TOKEN in product.rendered_html()
        assert _TOKEN in _make_page().rendered_json()
        assert _TOKEN in _make_page().rendered_html()
