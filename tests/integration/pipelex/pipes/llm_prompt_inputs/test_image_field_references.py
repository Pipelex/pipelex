"""An image a prompt reads through a field is sent as a document read through one is: single, in a list, or absent."""

from collections.abc import Callable
from typing import Any

import pytest

from pipelex.cogt.image.prompt_image import PromptImageUri
from pipelex.cogt.llm.llm_prompt import LLMPrompt
from pipelex.cogt.templating.prompt_file_registrations import PromptFileRegistrations
from pipelex.cogt.templating.template_blueprint import TemplateBlueprint
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.interpreter_hub import get_concept_library, get_library_manager, get_native_concept, get_required_concept, get_required_pipe
from pipelex.kernel.prompt_assembly import PromptFiles
from pipelex.kernel.prompt_references import ImageReference, ImageReferenceKind
from pipelex.kernel.templating_style_ops import resolve_templating_style
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.pipe_operators.llm.pipe_llm import PipeLLM
from pipelex.tools.jinja2.template_category import TemplateCategory

_COVER = "https://example.com/cover.png"
_HULL = "https://example.com/hull.png"
_MAST = "https://example.com/mast.png"

_BUNDLE = """
domain = "invented_yard"
description = "An invented shipyard"

[concept.Berth]
description = "A berth and its picture"
[concept.Berth.structure]
name = { type = "text", description = "The name", required = true }
picture = { type = "concept", concept_ref = "native.Image", description = "The picture" }

[concept.Boat]
description = "A boat and its pictures"
[concept.Boat.structure]
name = { type = "text", description = "The name", required = true }
cover = { type = "concept", concept_ref = "native.Image", description = "The main picture" }
photos = { type = "list", item_type = "concept", item_concept_ref = "native.Image", description = "Every picture" }
berth = { type = "concept", concept_ref = "invented_yard.Berth", description = "Where it lies" }
berths = { type = "list", item_type = "concept", item_concept_ref = "invented_yard.Berth", description = "Where it lay" }

[pipe.describe_boat]
type = "PipeLLM"
description = "Describes a boat"
inputs = { boat = "INPUT_SPEC" }
output = "Text"
prompt = '''PROMPT'''
"""

_PHOTOS: list[dict[str, Any]] = [{"url": _HULL, "caption": "hull"}, {"url": _MAST, "caption": "mast"}]


class _Boat(StructuredContent):
    photos: list[ImageContent]
    cards: ListContent[ImageContent]
    loose: list[ImageContent] | None = None


async def _prompt(*, library_id: str, prompt: str, boat: dict[str, Any] | list[dict[str, Any]], input_spec: str = "Boat") -> LLMPrompt:
    source = _BUNDLE.replace("INPUT_SPEC", input_spec).replace("PROMPT", prompt)
    blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=source, mthds_source="yard.mthds")
    get_library_manager().load_from_blueprints(library_id=library_id, blueprints=[blueprint])
    pipe_llm = get_required_pipe("invented_yard.describe_boat")
    assert isinstance(pipe_llm, PipeLLM)
    concept = get_required_concept(concept_ref="invented_yard.Boat" if input_spec == "Boat" else "native.Image")
    structure_class = get_concept_library().get_structure_class(concept=concept)
    content = (
        ListContent(items=[structure_class.model_validate(item) for item in boat]) if isinstance(boat, list) else structure_class.model_validate(boat)
    )
    return await pipe_llm.llm_prompt_spec.make_llm_prompt(
        templating_style=resolve_templating_style(authored=pipe_llm.templating_style),
        output_concept_ref="Text",
        context_provider=WorkingMemoryFactory.make_from_single_stuff(stuff=StuffFactory.make_stuff(concept=concept, content=content, name="boat")),
    )


def _sent_urls(*, llm_prompt: LLMPrompt) -> list[str]:
    return [image.uri for image in llm_prompt.user_images or [] if isinstance(image, PromptImageUri)]


@pytest.mark.asyncio(loop_scope="class")
class TestImageFieldReferences:
    @pytest.mark.parametrize(
        ("topic", "prompt", "boat", "expected_text", "expected_urls"),
        [
            ("list inline", "See $boat.photos", {"photos": _PHOTOS}, "See [Image 1], [Image 2]", [_HULL, _MAST]),
            ("list as a block", "@boat.photos", {"photos": _PHOTOS}, "<boat.photos>\n[Image 1], [Image 2]\n</boat.photos>", [_HULL, _MAST]),
            ("list in plain Jinja", "{{ boat.photos }}", {"photos": _PHOTOS}, "[Image 1], [Image 2]", [_HULL, _MAST]),
            (
                "list printed and looped over",
                "$boat.photos:{% for photo in boat.photos %} {{ photo.caption }} {{ photo }}{% endfor %}",
                {"photos": _PHOTOS},
                "[Image 1], [Image 2]: hull [Image 1] mast [Image 2]",
                [_HULL, _MAST],
            ),
            ("captions of a list", "{% for photo in boat.photos %}{{ photo.caption }} {% endfor %}", {"photos": _PHOTOS}, "hull mast ", []),
            ("count of a list", "{{ boat.photos|length }} pictures", {"photos": _PHOTOS}, "2 pictures", []),
            ("absent list under its guard", "{% if boat.photos %}$boat.photos{% else %}none{% endif %}", {}, "none", []),
            ("absent image under its guard", "{% if boat.cover %}$boat.cover{% else %}none{% endif %}", {}, "none", []),
            ("present image under its guard", "{% if boat.cover %}$boat.cover{% endif %}", {"cover": {"url": _COVER}}, "[Image 1]", [_COVER]),
            ("image only asked for", "{% if boat.cover %}pictured{% endif %}", {"cover": {"url": _COVER}}, "pictured", []),
            (
                "image of an absent structure",
                "{% if boat.berth %}$boat.berth.picture{% else %}at sea{% endif %}",
                {},
                "at sea",
                [],
            ),
            (
                "absent image leaves no hole in the numbers",
                "{% if boat.cover %}$boat.cover{% endif %}$boat.photos",
                {"photos": _PHOTOS},
                "[Image 1], [Image 2]",
                [_HULL, _MAST],
            ),
            (
                "list of structures holding images",
                "{{ boat.berths|with_images }}",
                {"berths": [{"name": "Quay", "picture": {"url": _HULL}}]},
                "name: Quay\npicture: [Image 1]",
                [_HULL],
            ),
        ],
    )
    async def test_an_image_field_is_sent_where_the_prompt_prints_it(
        self,
        load_empty_library: Callable[[], str],
        topic: str,
        prompt: str,
        boat: dict[str, Any],
        expected_text: str,
        expected_urls: list[str],
    ) -> None:
        llm_prompt = await _prompt(library_id=load_empty_library(), prompt=prompt, boat={"name": "Heron", **boat})

        assert llm_prompt.user_text == expected_text, topic
        assert _sent_urls(llm_prompt=llm_prompt) == expected_urls, topic

    async def test_a_list_of_structures_printed_without_the_filter_sends_no_image(self, load_empty_library: Callable[[], str]) -> None:
        """Printing a structure writes text, held in a list or not: it used to fail the step, being taken for one image."""
        boat = {"name": "Heron", "berths": [{"name": "Quay", "picture": {"url": _HULL}}]}

        llm_prompt = await _prompt(library_id=load_empty_library(), prompt="$boat.berths", boat=boat)

        assert "Quay" in (llm_prompt.user_text or "")
        assert _sent_urls(llm_prompt=llm_prompt) == []

    async def test_a_loop_over_an_image_list_input_prints_each_token(self, load_empty_library: Callable[[], str]) -> None:
        llm_prompt = await _prompt(
            library_id=load_empty_library(),
            prompt="{% for photo in boat %}{{ photo.caption }} {{ photo }} {% endfor %}",
            boat=_PHOTOS,
            input_spec="Image[]",
        )

        assert llm_prompt.user_text == "hull [Image 1] mast [Image 2] "
        assert _sent_urls(llm_prompt=llm_prompt) == [_HULL, _MAST]

    async def test_the_leaf_renders_the_numbers_the_operator_registered(self, load_empty_library: Callable[[], str]) -> None:
        """The registrations cross to the leaf as JSON, and the leaf finds the list again in its own memory."""
        load_empty_library()
        boat = _Boat(photos=[ImageContent(url=_HULL), ImageContent(url=_MAST)], cards=ListContent(items=[ImageContent(url=_COVER)]))
        memory = WorkingMemoryFactory.make_from_single_stuff(
            stuff=StuffFactory.make_stuff(concept=get_native_concept(NativeConceptCode.ANYTHING), content=boat, name="boat")
        )
        references = [ImageReference(variable_path=path, kind=ImageReferenceKind.DIRECT_LIST) for path in ("boat.photos", "boat.cards", "boat.loose")]
        registered = PromptFiles.make_from_references(context_provider=memory, image_references=references, document_references=[])

        leaf_files = PromptFiles.make_from_registrations(
            registrations=PromptFileRegistrations.model_validate_json(registered.to_registrations().model_dump_json())
        )
        text = await leaf_files.render(
            template_blueprint=TemplateBlueprint(
                template="{{ boat.photos }} | {{ boat.cards }} | {{ boat.loose }}", category=TemplateCategory.LLM_PROMPT
            ),
            context_provider=memory,
            extra_params={},
            templating_style=resolve_templating_style(authored=None),
        )

        assert text == "[Image 1], [Image 2] | [Image 3] | None"
        assert [image.uri for image in leaf_files.prompt_images() if isinstance(image, PromptImageUri)] == [_HULL, _MAST, _COVER]
