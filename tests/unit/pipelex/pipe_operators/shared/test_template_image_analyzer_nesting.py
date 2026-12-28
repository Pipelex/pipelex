from collections.abc import Callable

import pytest
from pytest_mock import MockerFixture

from pipelex.core.pipes.exceptions import PipeLoadRefusalError
from pipelex.core.stuffs import image_field_search
from pipelex.core.stuffs.exceptions import NestedImagePathLimitError
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.interpreter_hub import get_library_manager
from pipelex.kernel.prompt_references import ImageReferenceKind
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.pipe_operators.shared.template_file_references import analyze_template_file_references
from pipelex.pipe_operators.shared.template_image_analyzer import TemplateImageAnalyzer


class _LabeledImage(ImageContent):
    label: str = ""


class _LabeledCard(StructuredContent):
    photo: ImageContent | _LabeledImage


# Every level of the album holds two pages of the level below, so its bottom, which holds a photo, is reached by 2^depth paths.
_DEPTH = 20


def _album_bundle(*, depth: int) -> str:
    levels: list[str] = ['domain = "invented_album"\ndescription = "An invented album whose every level holds two of the level below"\n']
    for index_level in range(depth):
        levels.append(
            f"""
[concept.Level{index_level}]
description = "Level {index_level} of the album"
[concept.Level{index_level}.structure]
left = {{ type = "concept", concept_ref = "invented_album.Level{index_level + 1}", description = "The left page" }}
right = {{ type = "concept", concept_ref = "invented_album.Level{index_level + 1}", description = "The right page" }}
"""
        )
    levels.append(
        f"""
[concept.Level{depth}]
description = "A page of the album"
[concept.Level{depth}.structure]
caption = {{ type = "text", description = "The caption" }}
photo = {{ type = "concept", concept_ref = "native.Image", description = "The photo" }}
"""
    )
    return "".join(levels)


def _load_album(*, library_id: str, depth: int) -> None:
    blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=_album_bundle(depth=depth), mthds_source="album.mthds")
    get_library_manager().load_from_blueprints(library_id=library_id, blueprints=[blueprint])


class TestTemplateImageAnalyzerNesting:
    def test_references_deep_into_a_shared_structure_resolve_by_their_own_path(self, load_empty_library: Callable[[], str]) -> None:
        """Many references into a structure whose levels each hold the level below twice resolve without listing every path."""
        _load_album(library_id=load_empty_library(), depth=_DEPTH)
        photo_paths = [
            "album." + ".".join(["left", "right"][(index_reference >> index_level) & 1] for index_level in range(_DEPTH))
            for index_reference in range(64)
        ]
        near_bottom = "album." + ".".join(["left"] * (_DEPTH - 2))
        template_lines = [f"@{photo_path}.photo" for photo_path in photo_paths] + [
            f"{{{{ {near_bottom}|with_images }}}}",
            "$album.left.right.caption",
        ]

        image_references = TemplateImageAnalyzer.analyze_template_for_images(
            template_source="\n".join(template_lines),
            input_specs={"album": "Level0"},
            domain_code="invented_album",
        )

        references_by_path = {image_reference.variable_path: image_reference for image_reference in image_references}
        assert len(references_by_path) == len(photo_paths) + 1
        for photo_path in photo_paths:
            assert references_by_path[f"{photo_path}.photo"].kind == ImageReferenceKind.DIRECT
        nested_reference = references_by_path[near_bottom]
        assert nested_reference.kind == ImageReferenceKind.NESTED
        assert sorted(nested_reference.nested_image_paths or []) == ["left.left.photo", "left.right.photo", "right.left.photo", "right.right.photo"]

    def test_references_reaching_one_structure_share_the_list_of_its_image_fields(self, load_empty_library: Callable[[], str]) -> None:
        _load_album(library_id=load_empty_library(), depth=2)

        references = analyze_template_file_references(
            template_source="{{ album.left|with_images }} {{ album.right|with_images }}",
            input_specs={"album": "Level0"},
            domain_code="invented_album",
        )

        by_path = {image_reference.variable_path: image_reference.nested_image_paths for image_reference in references.image_references}
        assert by_path["album.left"] == ["left.photo", "right.photo"]
        assert by_path["album.right"] is by_path["album.left"]

    @pytest.mark.parametrize("template_source", ["{{ album.left|with_images }}", "{{ album.right.left|with_images }}"])
    def test_a_structure_holding_more_image_fields_than_the_limit_is_refused(
        self, load_empty_library: Callable[[], str], mocker: MockerFixture, template_source: str
    ) -> None:
        """A template reading a structure that holds more image fields than this runtime analyzes is refused, naming the limit."""
        mocker.patch.object(image_field_search, "get_max_nested_image_paths", return_value=8)
        _load_album(library_id=load_empty_library(), depth=6)

        with pytest.raises(NestedImagePathLimitError) as exc_info:
            TemplateImageAnalyzer.analyze_template_for_images(
                template_source=template_source, input_specs={"album": "Level0"}, domain_code="invented_album"
            )

        assert exc_info.value.problem_params()["limit"] == 8

    @pytest.mark.parametrize("template_source", ["{{ album.left }}", "$album.right.left", "{{ album }}"])
    def test_a_template_printing_such_a_structure_as_text_lists_no_image_field(
        self, load_empty_library: Callable[[], str], mocker: MockerFixture, template_source: str
    ) -> None:
        """Without `| with_images`, a structure past the limit is read as text: its image fields are never listed."""
        mocker.patch.object(image_field_search, "get_max_nested_image_paths", return_value=8)
        _load_album(library_id=load_empty_library(), depth=6)

        image_references = TemplateImageAnalyzer.analyze_template_for_images(
            template_source=template_source, input_specs={"album": "Level0"}, domain_code="invented_album"
        )

        assert image_references == []

    def test_an_image_field_reached_through_several_union_members_counts_once(self) -> None:
        """A field typed as a union of image types is one image field, listed once and counted once against the limit."""
        image_search = image_field_search.NestedImageSearch(max_paths=1)

        assert image_search.image_paths(content_class=_LabeledCard) == ("photo",)

    def test_a_pipe_whose_template_reads_such_a_structure_is_refused_when_it_loads(
        self, load_empty_library: Callable[[], str], mocker: MockerFixture
    ) -> None:
        """The refusal reaches the method's load as a refusal of the pipe, carrying the runtime limit's code."""
        mocker.patch.object(image_field_search, "get_max_nested_image_paths", return_value=8)
        describe_pipe = """
[pipe.describe_album]
type = "PipeLLM"
description = "Describes the photos of the album"
inputs = { album = "Level0" }
output = "Text"
prompt = "Describe the photos: {{ album.left|with_images }}"
"""
        blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=_album_bundle(depth=6) + describe_pipe, mthds_source="album.mthds")

        with pytest.raises(PipeLoadRefusalError) as exc_info:
            get_library_manager().load_from_blueprints(library_id=load_empty_library(), blueprints=[blueprint])

        assert isinstance(exc_info.value.__cause__, NestedImagePathLimitError)
        assert exc_info.value.resolve_error_code() == PipelexErrorCode.DEPLOYMENT_IMAGE_PATHS_OVER_LIMIT
