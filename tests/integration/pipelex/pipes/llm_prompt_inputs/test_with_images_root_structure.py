"""`{{ x|with_images }}` attaches the images a whole input holds in a list or below its first level, in reading order."""

from collections.abc import Callable
from typing import Any

import pytest

from pipelex.cogt.image.prompt_image import PromptImageUri
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.interpreter_hub import get_concept_library, get_library_manager, get_required_concept, get_required_pipe
from pipelex.kernel.templating_style_ops import resolve_templating_style
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.pipe_operators.llm.pipe_llm import PipeLLM
from tests.cases import ImageTestCases

_FIRST_URL = ImageTestCases.IMAGE_FILE_PATH_PNG_1
_SECOND_URL = ImageTestCases.IMAGE_FILE_PATH_JPG_1

_BUNDLE = """
domain = "invented_show"
description = "An invented show of pictures"

[concept.Stand]
description = "A stand showing one picture"
[concept.Stand.structure]
name = {{ type = "text", description = "The name", required = true }}
picture = {{ type = "concept", concept_ref = "native.Image", description = "The picture", required = true }}

[concept.Gallery]
description = "A list of pictures"
[concept.Gallery.structure]
pictures = {{ type = "list", item_type = "concept", item_concept_ref = "native.Image", description = "The pictures", required = true }}

[concept.Alley]
description = "A structure holding a stand"
[concept.Alley.structure]
stand = {{ type = "concept", concept_ref = "invented_show.Stand", description = "The stand", required = true }}

[concept.Hall]
description = "A list of stands"
[concept.Hall.structure]
stands = {{ type = "list", item_type = "concept", item_concept_ref = "invented_show.Stand", description = "The stands", required = true }}

[pipe.describe_shown]
type = "PipeLLM"
description = "Describes what is shown"
inputs = {{ shown = "{concept_code}" }}
output = "Text"
prompt = "Describe {{{{ shown|with_images }}}}"
"""


@pytest.mark.asyncio(loop_scope="class")
class TestWithImagesRootStructure:
    @pytest.mark.parametrize(
        ("concept_code", "content", "expected_text", "expected_urls"),
        [
            pytest.param(
                "Gallery",
                {"pictures": [{"url": _FIRST_URL}, {"url": _SECOND_URL}]},
                "Describe pictures: [Image 1]\n[Image 2]",
                [_FIRST_URL, _SECOND_URL],
                id="list_of_images",
            ),
            pytest.param(
                "Alley",
                {"stand": {"name": "Oak", "picture": {"url": _FIRST_URL}}},
                "Describe stand: name: Oak\npicture: [Image 1]",
                [_FIRST_URL],
                id="image_two_levels_down",
            ),
            pytest.param(
                "Hall",
                {"stands": [{"name": "Oak", "picture": {"url": _FIRST_URL}}, {"name": "Elm", "picture": {"url": _SECOND_URL}}]},
                "Describe stands: name: Oak\npicture: [Image 1]\nname: Elm\npicture: [Image 2]",
                [_FIRST_URL, _SECOND_URL],
                id="list_of_structures_holding_images",
            ),
        ],
    )
    async def test_the_images_are_attached_to_the_prompt(
        self,
        load_empty_library: Callable[[], str],
        concept_code: str,
        content: dict[str, Any],
        expected_text: str,
        expected_urls: list[str],
    ) -> None:
        """The method loads, and its prompt numbers and carries each image."""
        blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=_BUNDLE.format(concept_code=concept_code), mthds_source="show.mthds")
        get_library_manager().load_from_blueprints(library_id=load_empty_library(), blueprints=[blueprint])
        pipe_llm = get_required_pipe("invented_show.describe_shown")
        assert isinstance(pipe_llm, PipeLLM)
        concept = get_required_concept(concept_ref=f"invented_show.{concept_code}")
        structure_class = get_concept_library().get_structure_class(concept=concept)
        working_memory = WorkingMemoryFactory.make_from_single_stuff(
            stuff=StuffFactory.make_stuff(concept=concept, content=structure_class.model_validate(content), name="shown")
        )

        llm_prompt = await pipe_llm.llm_prompt_spec.make_llm_prompt(
            templating_style=resolve_templating_style(authored=pipe_llm.templating_style),
            output_concept_ref="Text",
            context_provider=working_memory,
        )

        assert llm_prompt.user_text == expected_text
        assert llm_prompt.user_images is not None
        assert [image.uri for image in llm_prompt.user_images if isinstance(image, PromptImageUri)] == expected_urls
