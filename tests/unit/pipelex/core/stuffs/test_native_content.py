import pytest

from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.native_content import native_content_of
from pipelex.core.stuffs.number_content import NumberContent


class _RefinedImage(ImageContent):
    """Stands for the class a concept refining `Image` generates: a subclass adding nothing."""


class _RefinedRefinedImage(_RefinedImage):
    """Stands for a concept refining a concept that refines `Image`."""


class TestNativeContentOf:
    def test_a_content_already_of_the_native_class_is_returned_unchanged(self) -> None:
        image = ImageContent(url="https://example.com/a.png")

        assert native_content_of(content=image, native_class=ImageContent) is image

    @pytest.mark.parametrize("refined_class", [_RefinedImage, _RefinedRefinedImage])
    def test_a_refined_content_is_rebuilt_as_the_native_class_with_every_field(self, refined_class: type[ImageContent]) -> None:
        refined = refined_class(
            url="pipelex-storage://s/a.png",
            public_url="https://example.com/a.png",
            caption="A capture",
            mime_type="image/png",
            width=640,
            height=480,
            filename="a.png",
        )

        native = native_content_of(content=refined, native_class=ImageContent)

        assert type(native) is ImageContent
        assert native.model_dump() == refined.model_dump()

    def test_a_number_is_rebuilt_too(self) -> None:
        class _RefinedNumber(NumberContent):
            pass

        native = native_content_of(content=_RefinedNumber(number=4.5), native_class=NumberContent)

        assert type(native) is NumberContent
        assert native.number == 4.5

    def test_a_content_of_another_class_is_refused(self) -> None:
        audio = AudioContent(url="https://example.com/a.m4a")

        with pytest.raises(TypeError, match="does not subclass"):
            native_content_of(content=audio, native_class=ImageContent)  # pyright: ignore[reportArgumentType]
