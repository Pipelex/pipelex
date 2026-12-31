from typing import Any, ClassVar

from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.text_and_images_content import TextAndImagesContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.urls import URLs


class PageContentCases:
    # Input content
    SAMPLE_TEXT_AND_IMAGES = TextAndImagesContent(
        text=TextContent(text="Page content text"),
        images=None,
    )
    SAMPLE_PAGE_VIEW = ImageContent(url=URLs.png_example_1)

    # Expected outputs for smart_dump (minimal - without page_view)
    EXPECTED_SMART_DUMP_MINIMAL: ClassVar[dict[str, Any]] = {
        "text_and_images": {
            "text": {"text": "Page content text"},
            "images": None,
            "raw_html": None,
        },
        "page_view": None,
    }

    # Expected outputs for smart_dump (with page_view)
    EXPECTED_SMART_DUMP_FULL: ClassVar[dict[str, Any]] = {
        "text_and_images": {
            "text": {"text": "Page content text"},
            "images": None,
            "raw_html": None,
        },
        "page_view": {
            "url": URLs.png_example_1,
            "public_url": None,
            "source_prompt": None,
            "source_negative_prompt": None,
            "caption": None,
            "mime_type": None,
            "width": None,
            "height": None,
            "filename": None,
        },
    }

    # A page's text renderings are its text alone
    EXPECTED_RENDERED_MARKDOWN = "Page content text"
    EXPECTED_RENDERED_FOR_PROMPT = "Page content text"
    # TextAndImagesContent.rendered_html returns the text content (table format, skips None values)
    EXPECTED_RENDERED_HTML = "<table><tr><th>text_and_images</th><td>Page content text</td></tr></table>"
