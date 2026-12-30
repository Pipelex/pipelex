"""What a prompt says of an input declared `X?[]`: each value as usual, and each missing item's reason in its place."""

from collections.abc import Callable
from pathlib import Path
from typing import ClassVar

import pytest

from pipelex.cogt.document.prompt_document import PromptDocumentUri
from pipelex.cogt.image.prompt_image import PromptImageUri
from pipelex.cogt.llm.llm_prompt import LLMPrompt
from pipelex.core.memory.absence import AbsenceKind, AbsenceRecord
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.gap_content import GapContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.page_content import PageContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.core.stuffs.text_and_images_content import TextAndImagesContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.interpreter_hub import get_required_concept
from pipelex.kernel.templating_style_ops import resolve_templating_style
from pipelex.pipe_machinery.pipe_factory import PipeFactory
from pipelex.pipe_operators.llm.pipe_llm import PipeLLM
from pipelex.pipe_operators.llm.pipe_llm_blueprint import PipeLLMBlueprint

_REFUSED = "The model refused."
_GAP = GapContent(record=AbsenceRecord(variable_name="items", kind=AbsenceKind.NOT_PROVIDED, reason=_REFUSED))
_HARBOUR = "https://example.com/harbour.png"
_LIGHTHOUSE = "https://example.com/lighthouse.png"
_CLAIM = "https://example.com/claim.pdf"
_ANNEX = "https://example.com/annex.pdf"
_IMAGE_LOOP = (
    "{% for item in items %}{% if item %}{{ loop.index }} {{ item.caption }} $item; {% else %}{{ loop.index }} {{ item }} {% endif %}{% endfor %}"
)
_DOCUMENT_LOOP = "{% for item in items if item %}{{ item.url }} $item; {% endfor %}"


async def _prompt(*, concept_code: str, brackets: str, prompt: str, items: list[StuffContent]) -> LLMPrompt:
    blueprint = PipeLLMBlueprint(
        description="Reads a list and what it is missing", inputs={"items": f"{concept_code}{brackets}"}, output="Text", prompt=prompt
    )
    pipe_llm = PipeFactory[PipeLLM].make_from_blueprint(domain_code="test_pipes", pipe_code="read_items", blueprint=blueprint)
    stuff = StuffFactory.make_stuff(
        concept=get_required_concept(concept_ref=f"native.{concept_code}"), content=ListContent[StuffContent](items=items), name="items"
    )
    return await pipe_llm.llm_prompt_spec.make_llm_prompt(
        templating_style=resolve_templating_style(authored=pipe_llm.templating_style),
        output_concept_ref="Text",
        context_provider=WorkingMemoryFactory.make_from_single_stuff(stuff=stuff),
    )


@pytest.mark.asyncio(loop_scope="class")
class TestPromptMissingItems:
    IMAGES: ClassVar[list[StuffContent]] = [ImageContent(url=_HARBOUR, caption="harbour"), _GAP, ImageContent(url=_LIGHTHOUSE, caption="lighthouse")]
    DOCUMENTS: ClassVar[list[StuffContent]] = [_GAP, DocumentContent(url=_CLAIM), DocumentContent(url=_ANNEX)]
    PAGES: ClassVar[list[StuffContent]] = [
        PageContent(text_and_images=TextAndImagesContent(text=TextContent(text="first page")), page_view=ImageContent(url=_HARBOUR)),
        _GAP,
    ]
    TEXTS: ClassVar[list[StuffContent]] = [TextContent(text="one"), _GAP, TextContent(text="two")]

    @pytest.mark.parametrize(
        ("topic", "concept_code", "prompt", "items", "expected_text", "expected_urls"),
        [
            ("images inserted whole", "Image", "$items", IMAGES, f"[Image 1], {_REFUSED}, [Image 2]", [_HARBOUR, _LIGHTHOUSE]),
            (
                "images in a loop beside the list",
                "Image",
                _IMAGE_LOOP + "All: $items",
                IMAGES,
                f"1 harbour [Image 1]; 2 {_REFUSED} 3 lighthouse [Image 2]; All: [Image 1], {_REFUSED}, [Image 2]",
                [_HARBOUR, _LIGHTHOUSE],
            ),
            ("no image left", "Image", "$items", [_GAP, _GAP], f"{_REFUSED}, {_REFUSED}", []),
            ("documents inserted whole", "Document", "$items", DOCUMENTS, f"{_REFUSED}\n[Document 1]\n[Document 2]", [_CLAIM, _ANNEX]),
            (
                "documents in a loop beside the list",
                "Document",
                _DOCUMENT_LOOP + "All: $items",
                DOCUMENTS,
                f"{_CLAIM} [Document 1]; {_ANNEX} [Document 2]; All: {_REFUSED}\n[Document 1]\n[Document 2]",
                [_CLAIM, _ANNEX],
            ),
            (
                "pages sent with their images",
                "Page",
                "{{ items | with_images }}",
                PAGES,
                f"text_and_images: first page\npage_view: [Image 1]\n{_REFUSED}",
                [_HARBOUR],
            ),
            ("texts inserted whole", "Text", "$items", TEXTS, f" • one\n • {_REFUSED}\n • two\n", []),
        ],
    )
    async def test_each_reason_stands_in_the_place_of_its_item(
        self,
        load_test_library: Callable[[list[Path]], None],
        topic: str,
        concept_code: str,
        prompt: str,
        items: list[StuffContent],
        expected_text: str,
        expected_urls: list[str],
    ) -> None:
        load_test_library([Path("tests/integration/pipelex/pipes/pipelines")])

        llm_prompt = await _prompt(concept_code=concept_code, brackets="?[]", prompt=prompt, items=items)

        assert llm_prompt.user_text == expected_text, topic
        sent_files = [*(llm_prompt.user_images or []), *(llm_prompt.user_documents or [])]
        assert [sent_file.uri for sent_file in sent_files if isinstance(sent_file, (PromptImageUri, PromptDocumentUri))] == expected_urls, topic

    @pytest.mark.parametrize(
        ("topic", "prompt", "expected_text"),
        [
            (
                "in a loop beside the list",
                "{% for item in items %}{{ item.caption }} $item; {% endfor %}All: $items",
                "harbour [Image 1]; lighthouse [Image 2]; All: [Image 1], [Image 2]",
            ),
            ("joined to a text", "{{ 'All: ' ~ items ~ '.' }}", "All: [Image 1], [Image 2]."),
            ("added to a text", "{{ 'All: ' + items }}", "All: [Image 1], [Image 2]"),
            ("indented", "{{ items | indent(2, true) }}", "  [Image 1], [Image 2]"),
            ("written as JSON", "{{ items | tojson }}", '"[Image 1], [Image 2]"'),
            (
                "written in a JSON object",
                "{{ items }} {{ {'files': items | string} | tojson }}",
                '[Image 1], [Image 2] {"files": "[Image 1], [Image 2]"}',
            ),
            ("held in another value", "{{ [items] }}", "['[Image 1], [Image 2]']"),
            ("searched", "{{ '[Image 2]' in items }} {{ 'url' in items }} {{ items[0] in items }}", "True False True"),
            ("read with the methods of a text", "{{ items }} {{ items.replace('Image', 'Photo') }}", "[Image 1], [Image 2] [Photo 1], [Photo 2]"),
            ("formatted to a width", "{{ '{:>24}'.format(items) }}", "    [Image 1], [Image 2]"),
            ("wrapped", "{{ items | wordwrap(10) }}", "[Image 1],\n[Image 2]"),
            ("shortened", "{{ items | truncate(12, true, '...', 0) }}", "[Image 1]..."),
            ("printed in lower case and counted", "{{ items | lower }} {{ items | length }}", "[image 1], [image 2] 2"),
        ],
    )
    async def test_a_plain_list_of_images_reads_as_its_tokens_and_its_items(
        self, load_test_library: Callable[[list[Path]], None], topic: str, prompt: str, expected_text: str
    ) -> None:
        load_test_library([Path("tests/integration/pipelex/pipes/pipelines")])

        items: list[StuffContent] = [ImageContent(url=_HARBOUR, caption="harbour"), ImageContent(url=_LIGHTHOUSE, caption="lighthouse")]

        llm_prompt = await _prompt(concept_code="Image", brackets="[]", prompt=prompt, items=items)

        assert llm_prompt.user_text == expected_text, topic

    @pytest.mark.parametrize(("concept_code", "brackets"), [("Image", "?[]"), ("Document", "[]")])
    async def test_an_empty_list_of_files_sends_none(self, load_test_library: Callable[[list[Path]], None], concept_code: str, brackets: str) -> None:
        load_test_library([Path("tests/integration/pipelex/pipes/pipelines")])
        prompt = "{% if items %}$items{% else %}nothing{% endif %} {{ items | tojson }}"

        llm_prompt = await _prompt(concept_code=concept_code, brackets=brackets, prompt=prompt, items=[])

        assert llm_prompt.user_text == 'nothing ""'
        assert not llm_prompt.user_images
        assert not llm_prompt.user_documents
