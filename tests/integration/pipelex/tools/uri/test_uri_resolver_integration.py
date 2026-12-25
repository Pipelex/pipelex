import base64

import pytest

from pipelex.tools.uri.resolved_uri import ResolvedHttpUrl, UriKind
from pipelex.tools.uri.uri_base64 import make_base64_url_from_any_uri, make_base64_url_from_http_url
from pipelex.tools.uri.uri_resolver import resolve_uri
from tests.cases import URLCases


@pytest.mark.codex_disabled
@pytest.mark.asyncio(loop_scope="class")
class TestUriResolverIntegration:
    """Integration tests for URI resolution with real network calls."""

    @pytest.mark.parametrize("url", URLCases.PUBLIC_URLS)
    async def test_make_base64_url_from_http_url_async_real_network(self, url: str) -> None:
        """Test fetching and converting real HTTP URLs to base64 data URLs."""
        result = await make_base64_url_from_http_url(url=url)

        # Should start with data URL prefix
        assert result.startswith("data:")
        assert ";base64," in result

        # Verify the base64 part is valid
        base64_part = result.split(",", 1)[1]
        decoded = base64.b64decode(base64_part)
        # Should have some content
        assert len(decoded) > 0

    @pytest.mark.parametrize("url", URLCases.PUBLIC_URLS)
    async def test_make_base64_url_from_uri_async_with_http_url(self, url: str) -> None:
        """Test full URI resolution workflow with HTTP URLs."""
        # First verify the URL resolves correctly
        resolved = resolve_uri(url)
        assert resolved.kind == UriKind.HTTP_URL
        assert isinstance(resolved, ResolvedHttpUrl)
        assert resolved.url == url

        # Then test the full conversion workflow
        result = await make_base64_url_from_any_uri(url)

        assert result.startswith("data:")
        assert ";base64," in result
        base64_part = result.split(",", 1)[1]
        decoded = base64.b64decode(base64_part)
        assert len(decoded) > 0

    async def test_gcp_public_url_returns_png(self) -> None:
        """Test that GCP public URL returns a valid PNG image."""
        url = URLCases.GCP_PUBLIC

        result = await make_base64_url_from_any_uri(url)

        assert result.startswith("data:image/png;base64,")
        base64_part = result.split(",", 1)[1]
        decoded = base64.b64decode(base64_part)
        # PNG magic bytes
        assert decoded[:8] == b"\x89PNG\r\n\x1a\n"

    async def test_aws_cloudfront_url_returns_jpeg(self) -> None:
        """Test that AWS CloudFront URL returns a valid JPEG image."""
        url = URLCases.AWS_CLOUDFRONT

        result = await make_base64_url_from_any_uri(url)

        assert result.startswith("data:image/jpeg;base64,")
        base64_part = result.split(",", 1)[1]
        decoded = base64.b64decode(base64_part)
        # JPEG magic bytes
        assert decoded[:2] == b"\xff\xd8"
