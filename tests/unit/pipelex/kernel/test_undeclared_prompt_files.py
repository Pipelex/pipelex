"""A file held by an input declared `Dynamic` is refused where a template prints it, and nowhere else."""

import pytest

from pipelex.cogt.templating.prompt_file_registrations import PromptFileRegistrations
from pipelex.cogt.templating.template_blueprint import TemplateBlueprint
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.page_content import PageContent
from pipelex.core.stuffs.search_result_content import SearchResultContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.core.stuffs.text_and_images_content import TextAndImagesContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.kernel.exceptions import UndeclaredPromptFileError
from pipelex.kernel.llm_prompt_content import LlmPromptContent, prepare_llm_prompt, render_llm_prompt
from pipelex.kernel.prompt_assembly import UserPromptContent, assemble_user_prompt
from pipelex.kernel.prompt_references import ImageReference, ImageReferenceKind
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.tools.templating.templating_style import TagStyle, TemplatingStyle
from pipelex.tools.templating.text_format import TextFormat

_STYLE = TemplatingStyle(tag_style=TagStyle.NO_TAG, text_format=TextFormat.PLAIN)
_PHOTO = "pipelex-storage://org/photo.png"
_FORM = "pipelex-storage://org/form.pdf"

_IMAGE = ImageContent(url=_PHOTO, mime_type="image/png", caption="A crushed corner")
_IMAGES = ListContent[ImageContent](items=[_IMAGE, ImageContent(url="pipelex-storage://org/other.png")])
_MIXED = ListContent[StuffContent](items=[TextContent(text="A note."), DocumentContent(url=_FORM)])
_PAGE = PageContent(
    text_and_images=TextAndImagesContent(text=TextContent(text="page text"), images=[ImageContent(url="pipelex-storage://org/figure.png")]),
    page_view=ImageContent(url=_PHOTO),
)
_PAGES = ListContent[PageContent](items=[_PAGE])
_SEARCH = SearchResultContent(answer="It rained.", sources=[DocumentContent(url="https://weather.example.com", title="Weather")])


def _memory(*, evidence: StuffContent, concept_code: NativeConceptCode) -> WorkingMemory:
    concept = ConceptFactory.make_native_concept(native_concept_code=concept_code)
    return WorkingMemoryFactory.make_from_single_stuff(stuff=StuffFactory.make_stuff(concept=concept, content=evidence, name="evidence"))


def _template(source: str) -> TemplateBlueprint:
    return TemplateBlueprint(template=source, category=TemplateCategory.LLM_PROMPT)


async def _text(*, template: str, evidence: StuffContent, concept_code: NativeConceptCode) -> str:
    assembled = await assemble_user_prompt(
        prompt_content=UserPromptContent(template=_template(template), dynamic_input_names=["evidence"]),
        context_provider=_memory(evidence=evidence, concept_code=concept_code),
        templating_style=_STYLE,
    )
    assert assembled.images == []
    assert assembled.documents == []
    return assembled.text


@pytest.mark.asyncio(loop_scope="class")
class TestUndeclaredPromptFiles:
    @pytest.mark.parametrize(
        ("template", "evidence", "concept_code", "expected_finding", "expected_remedy"),
        [
            pytest.param(
                "@evidence", _IMAGE, NativeConceptCode.IMAGE, "holds an image in this run,", "declare 'evidence' as `Image`, or", id="block"
            ),
            pytest.param(
                "$evidence", _IMAGE, NativeConceptCode.IMAGE, "holds an image in this run,", "declare 'evidence' as `Image`, or", id="inline"
            ),
            pytest.param(
                "{{ evidence }}", _IMAGE, NativeConceptCode.IMAGE, "holds an image in this run,", "declare 'evidence' as `Image`, or", id="jinja2"
            ),
            pytest.param(
                "{% set shown = evidence %}{{ shown or 'nothing' }}",
                _IMAGE,
                NativeConceptCode.IMAGE,
                "holds an image",
                "declare 'evidence' as `Image`, or",
                id="renamed",
            ),
            pytest.param("$evidence", _IMAGES, NativeConceptCode.IMAGE, "at 'evidence[1]'", "declare 'evidence' as `Image[]`, or", id="list"),
            pytest.param(
                "{{ evidence[1:] }}", _IMAGES, NativeConceptCode.IMAGE, "at 'evidence[2]'", "declare 'evidence' as `Image[]`, or", id="slice"
            ),
            pytest.param(
                "{% for item in evidence %}{{ item }}{% endfor %}",
                _MIXED,
                NativeConceptCode.ANYTHING,
                "at 'evidence[2]'",
                "give its documents an input of their own, declared `Document[]`.",
                id="loop_over_a_mixed_list",
            ),
            pytest.param(
                "$evidence.page_view", _PAGE, NativeConceptCode.PAGE, "at 'evidence.page_view'", "declare 'evidence' as `native.Page`", id="field"
            ),
            pytest.param(
                "$evidence.text_and_images.images",
                _PAGE,
                NativeConceptCode.PAGE,
                "at 'evidence.text_and_images.images[1]'",
                "and print the field itself, `$evidence.text_and_images.images`.",
                id="list_field",
            ),
            pytest.param(
                "{% for page in evidence %}{{ page.page_view }}{% endfor %}",
                _PAGES,
                NativeConceptCode.PAGE,
                "at 'evidence[1].page_view'",
                "declare 'evidence' as `native.Page[]`, a list of the concept its items hold,",
                id="field_of_a_list_item",
            ),
            pytest.param(
                "{{ [evidence[1:]] }}",
                _IMAGES,
                NativeConceptCode.IMAGE,
                "at 'evidence[2]'",
                "declare 'evidence' as `Image[]`, or",
                id="inside_a_list_the_template_writes",
            ),
            pytest.param(
                "{{ {'file': evidence} }}",
                _IMAGE,
                NativeConceptCode.IMAGE,
                "holds an image in this run,",
                "declare 'evidence' as `Image`, or",
                id="inside_a_mapping_the_template_writes",
            ),
            pytest.param(
                "$evidence.page_view",
                _PAGE,
                NativeConceptCode.ANYTHING,
                "at 'evidence.page_view'",
                "declare 'evidence' as a concept whose structure declares that field as `Image`",
                id="field_of_an_unnamed_structure",
            ),
        ],
    )
    async def test_a_printed_file_is_refused(
        self, template: str, evidence: StuffContent, concept_code: NativeConceptCode, expected_finding: str, expected_remedy: str
    ) -> None:
        with pytest.raises(UndeclaredPromptFileError) as exc_info:
            await _text(template=template, evidence=evidence, concept_code=concept_code)

        message = str(exc_info.value)
        assert message.startswith("The input 'evidence' is declared `Dynamic` and holds")
        assert expected_finding in message
        assert expected_remedy in message
        assert "pipelex-storage://" not in message

    @pytest.mark.parametrize(
        ("template", "evidence", "concept_code", "expected_text"),
        [
            pytest.param("{% if evidence %}Given.{% endif %}", _IMAGE, NativeConceptCode.IMAGE, "Given.", id="presence"),
            pytest.param("$evidence.caption", _IMAGE, NativeConceptCode.IMAGE, "A crushed corner", id="caption"),
            pytest.param("{{ evidence.url }}", _IMAGE, NativeConceptCode.IMAGE, _PHOTO, id="url"),
            pytest.param("{{ evidence|length }}", _IMAGES, NativeConceptCode.IMAGE, "2", id="count"),
            pytest.param(
                "{% if evidence.caption %}$evidence.caption{% else %}$evidence{% endif %}",
                _IMAGE,
                NativeConceptCode.IMAGE,
                "A crushed corner",
                id="a_branch_not_taken",
            ),
            pytest.param("{{ evidence[0] }}", _MIXED, NativeConceptCode.ANYTHING, "A note.", id="a_text_beside_a_file"),
            pytest.param("$evidence.text_and_images.text", _PAGE, NativeConceptCode.PAGE, "page text", id="text_field"),
            pytest.param("$evidence", TextContent(text="Hello."), NativeConceptCode.TEXT, "Hello.", id="no_file"),
        ],
    )
    async def test_a_read_that_prints_no_file_renders(
        self, template: str, evidence: StuffContent, concept_code: NativeConceptCode, expected_text: str
    ) -> None:
        assert await _text(template=template, evidence=evidence, concept_code=concept_code) == expected_text

    async def test_a_structure_printed_whole_is_text(self) -> None:
        """As it is when the input is declared `Page`: only a field read by the template sends its file."""
        assert "page text" in await _text(template="$evidence", evidence=_PAGE, concept_code=NativeConceptCode.PAGE)

    async def test_the_sources_of_a_search_are_text(self) -> None:
        template = "{% for source in evidence.sources %}{{ source }}{% endfor %} $evidence.sources"
        assert "weather.example.com" in await _text(template=template, evidence=_SEARCH, concept_code=NativeConceptCode.SEARCH_RESULT)

    async def test_an_image_another_input_sends_prints_its_token(self) -> None:
        memory = _memory(evidence=_IMAGE, concept_code=NativeConceptCode.IMAGE)
        image_concept = ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.IMAGE)
        memory.add_new_stuff(name="photo", stuff=StuffFactory.make_stuff(concept=image_concept, content=_IMAGE.model_copy(), name="photo"))

        assembled = await assemble_user_prompt(
            prompt_content=UserPromptContent(
                template=_template("$photo $evidence, {{ evidence }}"),
                image_references=[ImageReference(variable_path="photo", kind=ImageReferenceKind.DIRECT)],
                dynamic_input_names=["evidence"],
            ),
            context_provider=memory,
            templating_style=_STYLE,
        )

        assert assembled.text == "[Image 1] [Image 1], [Image 1]"
        assert len(assembled.images) == 1

    async def test_the_leaf_rendering_an_llm_prompt_refuses_too(self) -> None:
        """The operator hands the names of its `Dynamic` inputs to the leaf, which may run in another process."""
        unrendered_prompt = prepare_llm_prompt(
            prompt_content=LlmPromptContent(user_template=_template("@evidence"), dynamic_input_names=["evidence"]),
            memory=_memory(evidence=_IMAGE, concept_code=NativeConceptCode.IMAGE),
            templating_style=_STYLE,
        )
        crossed_files = PromptFileRegistrations.model_validate_json(unrendered_prompt.files.model_dump_json())

        with pytest.raises(UndeclaredPromptFileError):
            await render_llm_prompt(
                unrendered_prompt=unrendered_prompt.model_copy(update={"files": crossed_files}), read_scope=None, storage_provider=None
            )
