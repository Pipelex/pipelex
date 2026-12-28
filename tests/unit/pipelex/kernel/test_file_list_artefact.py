"""What the render counts for a prompt's list of files."""

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.kernel.file_list_artefact import FileListArtefact
from pipelex.tools.jinja2.jinja2_render_budget import text_size


class TestFileListArtefact:
    def test_a_list_of_files_costs_the_render_the_text_it_prints(self) -> None:
        """An image may hold its whole data in its address, which a prompt joining the list to a text never prints."""
        images = StuffFactory.make_stuff(
            concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.IMAGE),
            content=ListContent[StuffContent](items=[ImageContent(url=f"data:image/png;base64,{'A' * 100_000}")]),
            name="photos",
        )

        assert text_size(FileListArtefact(images, token="[Image 1]"), limit=1_000_000) == len("[Image 1]")
