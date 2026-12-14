from typing import Any

import pytest

from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.composite_content import CompositeContent
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.file_content import format_file_value_path, iter_every_file_content, iter_file_contents
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.page_content import PageContent
from pipelex.core.stuffs.search_result_content import SearchResultContent
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.text_and_images_content import TextAndImagesContent
from pipelex.core.stuffs.text_content import TextContent

REPORT = DocumentContent(url="https://files.example.com/report.pdf")
PICTURE = ImageContent(url="https://files.example.com/picture.png")
VIEW = ImageContent(url="https://files.example.com/view.png")
RECORDING = AudioContent(url="https://files.example.com/recording.mp3")


class Claim(StructuredContent):
    title: str
    attachments: list[DocumentContent]
    photos_by_room: dict[str, ImageContent]
    notes: ListContent[TextContent] | None = None


def _found(value: Any) -> list[tuple[str, str]]:
    return [(format_file_value_path(path), content.url) for path, content in iter_every_file_content(value=value, path=("thing",))]


class TestIterEveryFileContent:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            pytest.param(REPORT, [("thing", REPORT.url)], id="a_document"),
            pytest.param(RECORDING, [("thing", RECORDING.url)], id="an_audio"),
            pytest.param(ListContent(items=[REPORT, PICTURE]), [("thing[0]", REPORT.url), ("thing[1]", PICTURE.url)], id="a_list"),
            pytest.param(
                ListContent(items=[Claim(title="Roof", attachments=[REPORT], photos_by_room={"attic": PICTURE})]),
                [("thing[0].attachments[0]", REPORT.url), ("thing[0].photos_by_room.attic", PICTURE.url)],
                id="a_structured_concept_in_a_list",
            ),
            pytest.param(
                PageContent(text_and_images=TextAndImagesContent(text=TextContent(text="Page"), images=[PICTURE]), page_view=VIEW),
                [("thing.text_and_images.images[0]", PICTURE.url), ("thing.page_view", VIEW.url)],
                id="a_page",
            ),
            pytest.param(
                CompositeContent.model_validate({"cover": PICTURE, "body": REPORT}),
                [("thing.cover", PICTURE.url), ("thing.body", REPORT.url)],
                id="a_composite",
            ),
            pytest.param(SearchResultContent(answer="Yes", sources=[REPORT]), [], id="the_citations_of_a_search"),
            pytest.param(TextContent(text="https://files.example.com/report.pdf"), [], id="a_text"),
        ],
    )
    def test_every_file_is_found_with_its_path(self, value: Any, expected: list[tuple[str, str]]) -> None:
        assert _found(value) == expected

    def test_the_walk_of_the_preparation_still_leaves_the_images_of_a_text_alone(self) -> None:
        page = PageContent(text_and_images=TextAndImagesContent(images=[PICTURE]), page_view=VIEW)

        assert [content.url for _, content in iter_file_contents(value=page, path=("page",))] == [VIEW.url]
