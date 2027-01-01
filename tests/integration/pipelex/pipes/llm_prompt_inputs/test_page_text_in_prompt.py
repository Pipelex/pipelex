"""A `Page` written into a prompt is its text, and its images reach the model only under `| with_images`."""

from collections.abc import Callable

import pytest

from pipelex.cogt.image.prompt_image import PromptImageUri
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.page_content import PageContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.core.stuffs.text_and_images_content import TextAndImagesContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.interpreter_hub import get_library_manager, get_required_concept, get_required_pipe
from pipelex.kernel.templating_style_ops import resolve_templating_style
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.pipe_operators.llm.pipe_llm import PipeLLM
from tests.cases import ImageTestCases

_TOKEN = "FAKE-SESSION-TOKEN"
_SIGNED_LINK = f"https://bucket.example.com/file?X-Amz-Security-Token={_TOKEN}"
_IMAGE_URL = ImageTestCases.IMAGE_FILE_PATH_PNG_1
_VIEW_URL = ImageTestCases.IMAGE_FILE_PATH_JPG_1

_BUNDLE = """
domain = "invented_prices"
description = "Invented price pages"

[pipe.read_prices]
type = "PipeLLM"
description = "Reads the prices"
inputs = {{ pages = "Page[]" }}
output = "Text"
prompt = "Read {prompt}"
"""


@pytest.mark.asyncio(loop_scope="class")
class TestPageTextInPrompt:
    @pytest.mark.parametrize(
        ("prompt", "expected_urls"),
        [
            pytest.param("$pages", [], id="format"),
            pytest.param("{{{{ pages|tag }}}}", [], id="tag"),
            pytest.param("{{% for page in pages %}}$page{{% endfor %}}", [], id="loop"),
            pytest.param("{{{{ pages|with_images }}}}", [_IMAGE_URL, _VIEW_URL], id="with_images"),
        ],
    )
    async def test_a_page_reads_as_its_text(self, load_empty_library: Callable[[], str], prompt: str, expected_urls: list[str]) -> None:
        mthds_content = _BUNDLE.format(prompt=prompt.format())
        blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=mthds_content, mthds_source="prices.mthds")
        get_library_manager().load_from_blueprints(library_id=load_empty_library(), blueprints=[blueprint])
        pipe_llm = get_required_pipe("invented_prices.read_prices")
        assert isinstance(pipe_llm, PipeLLM)
        page = PageContent(
            text_and_images=TextAndImagesContent(
                text=TextContent(text="Strap: 12 EUR"),
                images=[ImageContent(url=_IMAGE_URL, public_url=_SIGNED_LINK)],
            ),
            page_view=ImageContent(url=_VIEW_URL, public_url=_SIGNED_LINK),
        )
        pages: ListContent[PageContent] = ListContent(items=[page])
        working_memory = WorkingMemoryFactory.make_from_single_stuff(
            stuff=StuffFactory.make_stuff(concept=get_required_concept(concept_ref="native.Page"), content=pages, name="pages")
        )

        llm_prompt = await pipe_llm.llm_prompt_spec.make_llm_prompt(
            templating_style=resolve_templating_style(authored=pipe_llm.templating_style),
            output_concept_ref="Text",
            context_provider=working_memory,
        )

        assert llm_prompt.user_text is not None
        assert "Strap: 12 EUR" in llm_prompt.user_text
        assert _TOKEN not in llm_prompt.user_text
        assert _IMAGE_URL not in llm_prompt.user_text
        assert "None" not in llm_prompt.user_text
        sent_urls = [image.uri for image in llm_prompt.user_images or [] if isinstance(image, PromptImageUri)]
        assert sent_urls == expected_urls
