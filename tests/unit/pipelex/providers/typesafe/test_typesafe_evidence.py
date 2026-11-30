import pytest
from mthds.protocol.problem.registry import CoreCode
from typesafe_sdk import Image as TypesafeImage

from pipelex.cogt.exceptions import InferenceErrorCategory
from pipelex.cogt.inference.error_classification import UserActionKind
from pipelex.providers.typesafe.typesafe_exceptions import TypesafeImageUnsupportedError
from pipelex.providers.typesafe.typesafe_translation import (
    TYPESAFE_DANGER_ZONE_IMAGES_HEADER,
    TYPESAFE_IMAGE_MAX_BYTES,
    TYPESAFE_IMAGE_MAX_SIDE_PX,
    TYPESAFE_IMAGE_MIN_SIDE_PX,
    TYPESAFE_REQUEST_MAX_BYTES,
    to_typesafe_evidence,
    typesafe_asset_key,
)
from tests.unit.pipelex.providers.typesafe.cases import encode_animated_png, encode_test_image

PROMPT_TEXT = "Compare the two photos: [Image 1] and [Image 2]."


class TestTypesafeEvidence:
    def test_a_text_prompt_goes_out_as_its_text_alone(self) -> None:
        """No image, no asset and no danger-zone header: a text judgment's request is what it always was."""
        evidence = to_typesafe_evidence(text="A message from a customer.", images=[])

        assert evidence.state == "A message from a customer."
        assert evidence.assets == {}
        assert evidence.headers == {}

    def test_each_image_is_an_asset_referenced_once_from_the_state_beside_its_token(self) -> None:
        """Every image goes out under its own key, written in the state once, on a line naming the token the text uses for it."""
        first_image = encode_test_image(width=400, height=300)
        second_image = encode_test_image(width=300, height=400, image_format="JPEG")

        evidence = to_typesafe_evidence(text=PROMPT_TEXT, images=[first_image, second_image])

        first_key = typesafe_asset_key(image_number=1)
        second_key = typesafe_asset_key(image_number=2)
        assert first_key != second_key
        assert set(evidence.assets) == {first_key, second_key}
        assert all(isinstance(asset, TypesafeImage) for asset in evidence.assets.values())
        assert evidence.assets[first_key].data == first_image
        assert evidence.assets[second_key].data == second_image
        # The text is kept whole, and the images are laid out after it, each key once, beside its token.
        assert evidence.state.startswith(PROMPT_TEXT)
        assert evidence.state.count(first_key) == 1
        assert evidence.state.count(second_key) == 1
        assert f"[Image 1]: {first_key}" in evidence.state
        assert f"[Image 2]: {second_key}" in evidence.state
        assert evidence.headers == {TYPESAFE_DANGER_ZONE_IMAGES_HEADER: "true"}

    @pytest.mark.parametrize(
        ("width", "height"),
        [
            pytest.param(TYPESAFE_IMAGE_MIN_SIDE_PX, TYPESAFE_IMAGE_MIN_SIDE_PX, id="smallest"),
            pytest.param(TYPESAFE_IMAGE_MAX_SIDE_PX, TYPESAFE_IMAGE_MAX_SIDE_PX, id="largest"),
            pytest.param(TYPESAFE_IMAGE_MIN_SIDE_PX, TYPESAFE_IMAGE_MAX_SIDE_PX, id="tallest"),
        ],
    )
    def test_an_image_at_the_size_limits_is_accepted(self, width: int, height: int) -> None:
        evidence = to_typesafe_evidence(text="[Image 1]", images=[encode_test_image(width=width, height=height)])

        assert set(evidence.assets) == {typesafe_asset_key(image_number=1)}

    @pytest.mark.parametrize(
        ("image", "error_code", "named_limit"),
        [
            pytest.param(
                encode_test_image(width=400, height=300, image_format="WEBP"), CoreCode.INPUT_FILE_TYPE_UNSUPPORTED, "PNG or JPEG", id="webp"
            ),
            pytest.param(encode_test_image(width=400, height=300, image_format="GIF"), CoreCode.INPUT_FILE_TYPE_UNSUPPORTED, "PNG or JPEG", id="gif"),
            pytest.param(encode_animated_png(width=400, height=300), CoreCode.INPUT_FILE_TYPE_UNSUPPORTED, "still", id="animated_png"),
            pytest.param(b"\x89PNG\r\n\x1a\n not a picture", CoreCode.INPUT_FILE_UNREADABLE, "PNG", id="damaged_png"),
            pytest.param(
                encode_test_image(width=TYPESAFE_IMAGE_MIN_SIDE_PX - 1, height=400),
                CoreCode.INPUT_INVALID,
                f"{TYPESAFE_IMAGE_MIN_SIDE_PX}",
                id="one_pixel_too_narrow",
            ),
            pytest.param(
                encode_test_image(width=400, height=TYPESAFE_IMAGE_MAX_SIDE_PX + 1),
                CoreCode.INPUT_TOO_LARGE,
                f"{TYPESAFE_IMAGE_MAX_SIDE_PX}",
                id="one_pixel_too_tall",
            ),
            pytest.param(
                encode_test_image(width=400, height=300, padding=TYPESAFE_IMAGE_MAX_BYTES),
                CoreCode.INPUT_TOO_LARGE,
                "16 MiB",
                id="file_past_16_mib",
            ),
        ],
    )
    def test_an_image_jev_does_not_read_is_refused_naming_the_limit(self, image: bytes, error_code: CoreCode, named_limit: str) -> None:
        """Refused here, before any request, with the limit named, rather than left to the vendor's bare 400 or 413."""
        good_image = encode_test_image(width=400, height=300)

        with pytest.raises(TypesafeImageUnsupportedError) as exc_info:
            to_typesafe_evidence(text=PROMPT_TEXT, images=[good_image, image])

        refusal = exc_info.value
        assert refusal.resolve_error_code() == error_code
        assert "[Image 2]" in str(refusal), "The refusal names which image, by the token the prompt uses for it"
        assert named_limit in str(refusal)
        assert refusal.error_category == InferenceErrorCategory.CONTENT
        assert refusal.user_action is not None
        assert refusal.user_action.kind == UserActionKind.CHANGE_INPUT

    def test_images_that_each_fit_but_together_pass_the_request_limit_are_refused(self) -> None:
        """Three images under the per-image limit whose bytes add up past the request's."""
        nb_images = 3
        padding = TYPESAFE_REQUEST_MAX_BYTES // nb_images
        assert padding < TYPESAFE_IMAGE_MAX_BYTES
        images = [encode_test_image(width=400, height=300, padding=padding) for _ in range(nb_images)]

        with pytest.raises(TypesafeImageUnsupportedError) as exc_info:
            to_typesafe_evidence(text="[Image 1] [Image 2] [Image 3]", images=images)

        assert exc_info.value.resolve_error_code() == CoreCode.INPUT_TOO_LARGE
        assert "32 MiB" in str(exc_info.value)
