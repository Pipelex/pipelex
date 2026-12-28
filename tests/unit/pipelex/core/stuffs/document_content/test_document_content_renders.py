import pytest

from pipelex.core.stuffs.document_content import DocumentContent
from tests.unit.pipelex.core.stuffs.document_content.cases import DocumentContentCases


class TestDocumentContentRenders:
    """Tests for DocumentContent render methods."""

    def test_rendered_plain(self):
        """Verify rendered_plain returns the URL."""
        content = DocumentContent(url=DocumentContentCases.SAMPLE_URL)
        assert content.rendered_plain() == DocumentContentCases.EXPECTED_RENDERED_PLAIN

    def test_rendered_markdown(self):
        """Verify rendered_markdown returns markdown link format."""
        content = DocumentContent(url=DocumentContentCases.SAMPLE_URL)
        assert content.rendered_markdown() == DocumentContentCases.EXPECTED_RENDERED_MARKDOWN

    def test_rendered_markdown_with_public_url(self):
        """Verify rendered_markdown uses public_url when available."""
        content = DocumentContent(url=DocumentContentCases.SAMPLE_URL, public_url=DocumentContentCases.SAMPLE_PUBLIC_URL)
        assert content.rendered_markdown() == DocumentContentCases.EXPECTED_RENDERED_MARKDOWN_WITH_DISPLAY_LINK

    def test_rendered_html(self):
        """Verify rendered_html returns anchor tag."""
        content = DocumentContent(url=DocumentContentCases.SAMPLE_URL)
        assert content.rendered_html() == DocumentContentCases.EXPECTED_RENDERED_HTML

    def test_rendered_html_with_public_url(self):
        """Verify rendered_html uses public_url when available."""
        content = DocumentContent(url=DocumentContentCases.SAMPLE_URL, public_url=DocumentContentCases.SAMPLE_PUBLIC_URL)
        assert content.rendered_html() == DocumentContentCases.EXPECTED_RENDERED_HTML_WITH_PUBLIC_URL

    @pytest.mark.parametrize(
        ("url", "is_link"),
        [
            ("https://example.com/report.pdf", True),
            ("HTTP://example.com/report.pdf", True),
            ("pipelex-storage://run/report.pdf", False),
            ("file:///home/me/report.pdf", False),
            ("/home/me/report.pdf", False),
            ("mailto:me@example.com", False),
        ],
    )
    def test_rendered_html_links_a_web_address_only(self, url: str, is_link: bool):
        """An address a browser cannot open as a web page is written as text, with the snippet after it as for a link."""
        rendered = DocumentContent(url=url, snippet="First page").rendered_html()

        tag = f'<a href="{url}" class="msg-document">{url}</a>' if is_link else f'<span class="msg-document">{url}</span>'
        assert rendered == f"{tag}<br/><small>First page</small>"

    def test_rendered_for_prompt(self):
        """Verify rendered_for_prompt returns markdown format."""
        content = DocumentContent(url=DocumentContentCases.SAMPLE_URL)
        assert content.rendered_for_prompt() == DocumentContentCases.EXPECTED_RENDERED_FOR_PROMPT

    @pytest.mark.asyncio
    async def test_rendered_plain_async(self):
        """Verify async rendered_plain returns the same as sync version."""
        content = DocumentContent(url=DocumentContentCases.SAMPLE_URL)
        result = await content.rendered_plain_async()
        assert result == DocumentContentCases.EXPECTED_RENDERED_PLAIN

    @pytest.mark.asyncio
    async def test_rendered_markdown_async(self):
        """Verify async rendered_markdown returns the same as sync version."""
        content = DocumentContent(url=DocumentContentCases.SAMPLE_URL)
        result = await content.rendered_markdown_async()
        assert result == DocumentContentCases.EXPECTED_RENDERED_MARKDOWN

    @pytest.mark.asyncio
    async def test_rendered_html_async(self):
        """Verify async rendered_html returns the same as sync version."""
        content = DocumentContent(url=DocumentContentCases.SAMPLE_URL)
        result = await content.rendered_html_async()
        assert result == DocumentContentCases.EXPECTED_RENDERED_HTML

    @pytest.mark.asyncio
    async def test_rendered_json_async(self):
        """Verify async rendered_json returns the same as sync version."""
        content = DocumentContent(url=DocumentContentCases.SAMPLE_URL)
        result = await content.rendered_json_async()
        assert result == content.rendered_json()
