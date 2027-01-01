"""Integration tests for image extraction into img_gen prompt input_images list."""

from pathlib import Path
from typing import Callable

import pytest

from pipelex import pretty_print
from pipelex.cogt.image.prompt_image import PromptImageUri
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.page_content import PageContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.core.stuffs.text_and_images_content import TextAndImagesContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.kernel.templating_style_ops import resolve_templating_style
from pipelex.pipe_machinery.pipe_factory import PipeFactory
from pipelex.pipe_operators.img_gen.pipe_img_gen import PipeImgGen
from pipelex.pipe_operators.img_gen.pipe_img_gen_blueprint import PipeImgGenBlueprint
from tests.cases import ImageTestCases


@pytest.mark.asyncio(loop_scope="class")
class TestImgGenPromptImageExtraction:
    """Tests for image extraction into input_images list in img_gen prompts."""

    @pytest.mark.parametrize(
        "prompt",
        [
            pytest.param("Edit this image: {{ page.page_view }}", id="bare_jinja2"),
            pytest.param("Edit this image: $page.page_view", id="dollar"),
            pytest.param("Edit this image:\n@page.page_view", id="at"),
        ],
    )
    async def test_dotted_path_image_produces_placeholder(
        self,
        load_test_library: Callable[[list[Path]], None],
        prompt: str,
    ) -> None:
        """An image field read by its path is attached and produces an [Image N] token, never its URL.

        The bare form goes through the Jinja2 finalize callback, which intercepts the ImageContent before `str()`;
        `$page.page_view` becomes `{{ page.page_view|format() }}` and `@page.page_view` becomes
        `{{ page.page_view|tag("page.page_view") }}`, whose filters detect the registered image.
        """
        load_test_library([Path("tests/integration/pipelex/pipes/pipelines")])

        blueprint = PipeImgGenBlueprint(
            description="Test dotted path image in img_gen prompt",
            inputs={"page": "Page"},
            output="Image",
            prompt=prompt,
        )

        pipe = PipeFactory[PipeImgGen].make_from_blueprint(
            domain_code="test_pipes",
            pipe_code="test_dotted_path_img_gen",
            blueprint=blueprint,
        )

        page_content = PageContent(
            text_and_images=TextAndImagesContent(
                text=TextContent(text="Some text content"),
                images=[],
            ),
            page_view=ImageContent(url=ImageTestCases.IMAGE_FILE_PATH_PNG_1),
        )
        working_memory = WorkingMemoryFactory.make_from_single_stuff(
            stuff=StuffFactory.make_stuff(
                concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.PAGE),
                content=page_content,
                name="page",
            ),
        )

        img_gen_prompt = await pipe.img_gen_prompt_blueprint.make_img_gen_prompt(
            templating_style=resolve_templating_style(authored=None),
            context_provider=working_memory,
        )

        # The nested image should be extracted to input_images
        assert img_gen_prompt.input_images is not None
        assert len(img_gen_prompt.input_images) == 1

        # The prompt text should contain [Image 1] placeholder, NOT the raw URL
        assert "[Image 1]" in img_gen_prompt.positive_text, f"Expected '[Image 1]' in prompt, got: {img_gen_prompt.positive_text}"
        assert ImageTestCases.IMAGE_FILE_PATH_PNG_1 not in img_gen_prompt.positive_text, (
            f"URL should not appear in prompt text: {img_gen_prompt.positive_text}"
        )
        pretty_print(img_gen_prompt.positive_text, title="Dotted path image in img_gen prompt")

    async def test_an_image_printed_in_a_loop_is_attached_in_both_prompts(self, load_test_library: Callable[[list[Path]], None]) -> None:
        """The two prompts number one sequence: an image the negative prompt prints again keeps the number the prompt gave it."""
        load_test_library([Path("tests/integration/pipelex/pipes/pipelines")])
        pipe = PipeFactory[PipeImgGen].make_from_blueprint(
            domain_code="test_pipes",
            pipe_code="test_looped_img_gen",
            blueprint=PipeImgGenBlueprint(
                description="Test images read from the items of a list",
                inputs={"pages": "Page[]"},
                output="Image",
                prompt="{% for page in pages if 'one' not in page.page_view.url %}{{ page.page_view }} {% endfor %}",
                negative_prompt="{% for page in pages %}{{ page.page_view }} {% endfor %}",
            ),
        )
        urls = ["https://example.com/one.png", "https://example.com/two.png", "https://example.com/three.png"]
        pages = ListContent[PageContent](
            items=[
                PageContent(text_and_images=TextAndImagesContent(text=TextContent(text="A page"), images=[]), page_view=ImageContent(url=url))
                for url in urls
            ]
        )
        working_memory = WorkingMemoryFactory.make_from_single_stuff(
            stuff=StuffFactory.make_stuff(
                concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.PAGE), content=pages, name="pages"
            ),
        )

        img_gen_prompt = await pipe.img_gen_prompt_blueprint.make_img_gen_prompt(
            templating_style=resolve_templating_style(authored=None), context_provider=working_memory
        )

        assert img_gen_prompt.positive_text == "[Image 1] [Image 2] "
        assert img_gen_prompt.negative_text == "[Image 3] [Image 1] [Image 2] "
        sent_images = [image for image in img_gen_prompt.input_images or [] if isinstance(image, PromptImageUri)]
        assert [image.uri for image in sent_images] == [urls[1], urls[2], urls[0]]
