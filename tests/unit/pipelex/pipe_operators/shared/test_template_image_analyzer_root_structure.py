"""`| with_images` on a whole input: the structure is searched for images in its lists and at any depth."""

from collections.abc import Callable

import pytest
from pytest_mock import MockerFixture

from pipelex.core.stuffs import image_field_search
from pipelex.core.stuffs.exceptions import NestedImagePathLimitError
from pipelex.interpreter_hub import get_library_manager
from pipelex.kernel.prompt_references import ImageReference, ImageReferenceKind
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.pipe_operators.shared.exceptions import WithImagesFilterError
from pipelex.pipe_operators.shared.template_image_analyzer import TemplateImageAnalyzer

_BUNDLE = """
domain = "invented_fair"
description = "An invented fair, whose stands show pictures"

[concept.Stand]
description = "A stand showing one picture"
[concept.Stand.structure]
name = { type = "text", description = "The name" }
picture = { type = "concept", concept_ref = "native.Image", description = "The picture", required = true }

[concept.Gallery]
description = "A list of pictures"
[concept.Gallery.structure]
pictures = { type = "list", item_type = "concept", item_concept_ref = "native.Image", description = "The pictures", required = true }

[concept.Alley]
description = "A structure holding a stand"
[concept.Alley.structure]
stand = { type = "concept", concept_ref = "invented_fair.Stand", description = "The stand", required = true }

[concept.Hall]
description = "A list of stands"
[concept.Hall.structure]
stands = { type = "list", item_type = "concept", item_concept_ref = "invented_fair.Stand", description = "The stands", required = true }

[concept.Twin]
description = "A structure holding two stands"
[concept.Twin.structure]
left = { type = "concept", concept_ref = "invented_fair.Stand", description = "The left stand", required = true }
right = { type = "concept", concept_ref = "invented_fair.Stand", description = "The right stand", required = true }

[concept.Notice]
description = "A text, some lines and no picture"
[concept.Notice.structure]
title = { type = "text", description = "The title" }
lines = { type = "list", item_type = "text", description = "The lines" }

[concept.Board]
description = "Notices, one alone and some in a list, and no picture"
[concept.Board.structure]
main = { type = "concept", concept_ref = "invented_fair.Notice", description = "The main notice" }
others = { type = "list", item_type = "concept", item_concept_ref = "invented_fair.Notice", description = "The other notices" }
"""


def _analyze(*, library_id: str, template_source: str, input_spec: str) -> list[ImageReference]:
    blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=_BUNDLE, mthds_source="fair.mthds")
    get_library_manager().load_from_blueprints(library_id=library_id, blueprints=[blueprint])
    return TemplateImageAnalyzer.analyze_template_for_images(
        template_source=template_source, input_specs={"shown": input_spec}, domain_code="invented_fair"
    )


class TestTemplateImageAnalyzerRootStructure:
    @pytest.mark.parametrize(
        "input_spec",
        [
            pytest.param("Gallery", id="list_of_images"),
            pytest.param("Alley", id="image_two_levels_down"),
            pytest.param("Hall", id="list_of_structures_holding_images"),
            pytest.param("Hall[]", id="several_of_them"),
            pytest.param("TextAndImages", id="native_list_of_images"),
        ],
    )
    def test_images_in_a_list_or_deeper_are_found(self, load_empty_library: Callable[[], str], input_spec: str) -> None:
        """The filter is accepted wherever the structure holds its images."""
        image_references = _analyze(library_id=load_empty_library(), template_source="{{ shown|with_images }}", input_spec=input_spec)

        assert [(reference.variable_path, reference.kind) for reference in image_references] == [("shown", ImageReferenceKind.NESTED)]

    @pytest.mark.parametrize("input_spec", ["Notice", "Board", "Anything"])
    def test_a_type_with_no_known_image_is_refused(self, load_empty_library: Callable[[], str], input_spec: str) -> None:
        """The filter is refused on a structure with no image in its lists or levels, and on one that declares no structure."""
        with pytest.raises(WithImagesFilterError, match="has no nested images"):
            _analyze(library_id=load_empty_library(), template_source="{{ shown|with_images }}", input_spec=input_spec)

    def test_images_below_the_first_level_count_against_the_limit(self, load_empty_library: Callable[[], str], mocker: MockerFixture) -> None:
        """A structure whose images are all below its first level is held to the limit too."""
        mocker.patch.object(image_field_search, "get_max_nested_image_paths", return_value=1)

        with pytest.raises(NestedImagePathLimitError) as exc_info:
            _analyze(library_id=load_empty_library(), template_source="{{ shown|with_images }}", input_spec="Twin")

        assert exc_info.value.problem_params()["limit"] == 1

    @pytest.mark.parametrize("input_spec", ["Twin", "Gallery", "Anything"])
    def test_without_the_filter_it_is_text_and_unbounded(self, load_empty_library: Callable[[], str], mocker: MockerFixture, input_spec: str) -> None:
        """Without the filter, a structure past the limit is read as text."""
        mocker.patch.object(image_field_search, "get_max_nested_image_paths", return_value=1)

        assert _analyze(library_id=load_empty_library(), template_source="{{ shown }}", input_spec=input_spec) == []
