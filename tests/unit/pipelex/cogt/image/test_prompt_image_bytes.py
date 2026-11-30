from pathlib import Path

import pytest
from mthds.protocol.problem.registry import CoreCode
from pytest_mock import MockerFixture

from pipelex.cogt.exceptions import PromptImageTooLargeError
from pipelex.cogt.image.prompt_image import PromptImageBinary, PromptImageUri
from pipelex.cogt.image.prompt_image_utils import load_prompt_image_bytes


@pytest.mark.asyncio
class TestLoadPromptImageBytes:
    async def test_a_local_file_within_the_limit_is_read(self, tmp_path: Path) -> None:
        image_path = tmp_path / "photo.png"
        image_path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 100)

        loaded = await load_prompt_image_bytes(prompt_image=PromptImageUri(uri=str(image_path), input_name="photo"), max_bytes=1000)

        assert loaded == image_path.read_bytes()

    async def test_a_local_file_past_the_limit_is_refused_by_its_size_without_being_read(self, tmp_path: Path, mocker: MockerFixture) -> None:
        image_path = tmp_path / "photo.png"
        image_path.write_bytes(b"\0" * 2000)
        reader = mocker.patch("pipelex.cogt.image.prompt_image_utils.load_binary_async")

        with pytest.raises(PromptImageTooLargeError, match="2,000 bytes") as exc_info:
            await load_prompt_image_bytes(prompt_image=PromptImageUri(uri=str(image_path), input_name="photo"), max_bytes=1000)

        reader.assert_not_called()
        assert exc_info.value.resolve_error_code() == CoreCode.INPUT_TOO_LARGE
        assert "'photo'" in str(exc_info.value)

    async def test_an_image_already_in_memory_is_returned_whatever_its_size(self) -> None:
        """Its bytes are already held, so there is nothing to spare by refusing it here: the backend's own check judges it."""
        loaded = await load_prompt_image_bytes(prompt_image=PromptImageBinary(raw_bytes=b"\0" * 2000), max_bytes=1000)

        assert len(loaded) == 2000
