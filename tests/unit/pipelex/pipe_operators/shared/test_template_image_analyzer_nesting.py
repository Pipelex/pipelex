from collections.abc import Callable
from typing import Any

import pytest
from pydantic import create_model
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


class _FrontPage(StructuredContent):
    cover: ImageContent
    photo: ImageContent


class _BackPage(StructuredContent):
    photo: ImageContent
    back: ImageContent


class _FramedPage(StructuredContent):
    logo: ImageContent
    page: _FrontPage | _BackPage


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
        assert len(image_references) == len(references_by_path) == len(photo_paths) + 1
        for photo_path in photo_paths:
            assert references_by_path[f"{photo_path}.photo"].kind == ImageReferenceKind.DIRECT
        assert references_by_path[near_bottom].kind == ImageReferenceKind.NESTED

    def test_references_into_structures_that_wrap_one_another_list_no_path(
        self, load_empty_library: Callable[[], str], mocker: MockerFixture
    ) -> None:
        """Each reference reaches a structure of its own, and is judged on how many image fields it holds, never on their paths."""
        _load_album(library_id=load_empty_library(), depth=6)
        listed_paths = mocker.spy(image_field_search._HeldImages.paths, "func")  # ruff: ignore[private-member-access] # pyright: ignore[reportPrivateUsage]
        variable_paths = ["album.right", "album.left", "album.left.right", "album.left.right.left"]

        references = analyze_template_file_references(
            template_source=" ".join(f"{{{{ {variable_path}|with_images }}}}" for variable_path in variable_paths),
            input_specs={"album": "Level0"},
            domain_code="invented_album",
        )

        assert [image_reference.variable_path for image_reference in references.image_references] == variable_paths
        assert {image_reference.kind for image_reference in references.image_references} == {ImageReferenceKind.NESTED}
        assert listed_paths.call_count == 0

    @pytest.mark.parametrize("template_source", ["{{ album.left|with_images }}", "{{ album.right.left|with_images }}"])
    def test_a_structure_holding_more_image_fields_than_the_limit_is_refused(
        self, load_empty_library: Callable[[], str], mocker: MockerFixture, template_source: str
    ) -> None:
        """A template reading, through one field or several, a structure that holds more image fields than this runtime analyzes is
        refused, naming the limit.
        """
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

        assert image_search.image_path_count(content_class=_LabeledCard) == 1
        assert image_search.image_paths(content_class=_LabeledCard) == ("photo",)

    def test_an_image_field_held_by_several_structures_of_a_union_counts_once(self) -> None:
        """The structures of a union field share the paths they both hold, so the count is that of the distinct paths."""
        image_search = image_field_search.NestedImageSearch(max_paths=5)

        assert image_search.image_path_count(content_class=_FramedPage) == 4
        assert image_search.image_paths(content_class=_FramedPage) == ("logo", "page.cover", "page.photo", "page.back")

    def test_the_structures_of_a_union_are_held_to_the_limit_before_their_shared_paths_are_set_aside(self) -> None:
        """The limit is asked about the paths of both structures of a union field, the shared one twice, before they are compared."""
        image_search = image_field_search.NestedImageSearch(max_paths=4)

        with pytest.raises(NestedImagePathLimitError) as exc_info:
            image_search.image_path_count(content_class=_FramedPage)

        assert exc_info.value.problem_params() == {"structure": "_FramedPage", "limit": 4}

    def test_a_structure_nested_by_several_unions_has_its_paths_written_out_once(self, mocker: MockerFixture) -> None:
        """Pages holding a choice between two pages, level after level, are compared from what was already written out."""
        front_page: type[StructuredContent] = _FrontPage
        back_page: type[StructuredContent] = _BackPage
        level_count = 10
        for index_level in range(level_count):
            page_type: Any = front_page | back_page
            front_page = create_model(f"FrontPage{index_level}", __base__=StructuredContent, page=(page_type, ...))
            back_page = create_model(f"BackPage{index_level}", __base__=StructuredContent, page=(page_type, ...))
        written_paths = mocker.spy(image_field_search._HeldImages.paths, "func")  # ruff: ignore[private-member-access] # pyright: ignore[reportPrivateUsage]
        image_search = image_field_search.NestedImageSearch(max_paths=6)

        assert image_search.image_path_count(content_class=front_page) == 3
        assert written_paths.call_count == 2 * level_count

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
