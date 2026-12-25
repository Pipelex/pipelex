"""Unit tests for URL validation in ImageContent."""

import pytest
from pytest_mock import MockerFixture

from pipelex.core.stuffs.image_content import ImageContent


class TestImageContentUrlValidation:
    """Test that ImageContent.validate_resources() validates URLs correctly."""

    def test_construction_does_not_validate_url(self) -> None:
        """Construction with any URL succeeds without validation."""
        img = ImageContent(url="https://this-domain-cannot-exist.invalid/image.png")
        assert img.url == "https://this-domain-cannot-exist.invalid/image.png"

    def test_validate_resources_remote_url_is_not_probed(self, mocker: MockerFixture) -> None:
        """validate_resources() makes no HTTP request for a remote URL: the downstream extractor is the source of truth."""
        mock_head = mocker.patch("httpx.head")
        img = ImageContent(url="https://this-domain-cannot-exist.invalid/image.png")
        img.validate_resources()
        mock_head.assert_not_called()

    def test_validate_resources_nonexistent_local_file(self) -> None:
        """validate_resources() raises ValueError for a non-existent local file."""
        img = ImageContent(url="/nonexistent/path/to/image.png")
        with pytest.raises(ValueError, match="does not exist"):
            img.validate_resources()

    @pytest.mark.parametrize(
        "url",
        ["pyproject.toml", "data:image/png;base64,abc123", "pipelex-storage://bucket/image.png"],
        ids=["existing-local-file", "base64-data-url", "pipelex-storage"],
    )
    def test_validate_resources_accepts(self, url: str) -> None:
        """validate_resources() passes for an existing local file and skips base64 data URLs and pipelex-storage URIs."""
        img = ImageContent(url=url)
        img.validate_resources()
