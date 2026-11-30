import pytest

from pipelex.cogt.document.prompt_document import PromptDocumentBase64
from pipelex.cogt.image.prompt_image import PromptImageBase64

# Bad padding, which the decoder refuses with a `binascii.Error`, and a character outside ASCII, which it refuses
# with a plain `ValueError`.
_UNDECODABLE_BASE64 = [
    pytest.param("abcde", id="badly_padded"),
    pytest.param("aGVsbG8é", id="outside_ascii"),
]


class TestPromptFileBase64KnownMimeType:
    @pytest.mark.parametrize("base64_data", _UNDECODABLE_BASE64)
    def test_an_image_whose_base64_does_not_decode_has_no_known_type(self, base64_data: str) -> None:
        assert PromptImageBase64(base64_data=base64_data).known_mime_type() is None

    @pytest.mark.parametrize("base64_data", _UNDECODABLE_BASE64)
    def test_a_document_whose_base64_does_not_decode_has_no_known_type(self, base64_data: str) -> None:
        assert PromptDocumentBase64(base64_data=base64_data).known_mime_type() is None
