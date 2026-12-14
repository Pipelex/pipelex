from pathlib import Path

import pytest

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.exceptions import WorkingMemoryFileNotHandedOverError
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.core.stuffs.text_content import TextContent
from pipelex.system.entry_file_reads import entry_file_url_digest

BUDGET_URL = "https://files.example.com/budget.xlsx?signature=do-not-leak"
OTHER_URL = "https://files.example.com/other.xlsx?signature=do-not-leak"


def _memory() -> WorkingMemory:
    return WorkingMemoryFactory.make_from_single_stuff(
        StuffFactory.make_stuff(
            concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.DOCUMENT),
            content=DocumentContent(url=BUDGET_URL),
            name="budget",
        )
    )


class TestWorkingMemoryFilePath:
    def test_the_view_of_a_call_gives_the_path_of_a_file_handed_to_it(self) -> None:
        memory = _memory()
        path = Path("/files/1/budget.xlsx")

        call_memory = memory.with_file_paths(file_paths={entry_file_url_digest(url=BUDGET_URL): path})

        assert call_memory.file_path(call_memory.get_stuff_as_document(name="budget")) == path
        # The path goes by the file, whichever content names it.
        assert call_memory.file_path(DocumentContent(url=BUDGET_URL, title="The same file")) == path

    def test_a_file_the_call_was_not_handed_is_refused_without_naming_its_url(self) -> None:
        call_memory = _memory().with_file_paths(file_paths={})

        with pytest.raises(WorkingMemoryFileNotHandedOverError, match="none of the inputs the PipeFunc step declares") as exc_info:
            call_memory.file_path(DocumentContent(url=OTHER_URL))

        assert "do-not-leak" not in str(exc_info.value)

    def test_a_memory_handed_no_files_says_so(self) -> None:
        memory = _memory()
        memory.with_file_paths(file_paths={entry_file_url_digest(url=BUDGET_URL): Path("/files/1/budget.xlsx")})

        # The call's view left the run's memory as it was.
        with pytest.raises(WorkingMemoryFileNotHandedOverError, match="was handed no files") as exc_info:
            memory.file_path(memory.get_stuff_as_document(name="budget"))

        assert "do-not-leak" not in str(exc_info.value)

    def test_the_view_shares_everything_the_memory_holds(self) -> None:
        memory = _memory()
        call_memory = memory.with_file_paths(file_paths={})

        assert call_memory.get_stuff("budget") is memory.get_stuff("budget")
        assert call_memory.get_stuff("budget").content is memory.get_stuff("budget").content

        call_memory.add_new_stuff(
            name="note",
            stuff=StuffFactory.make_stuff(
                concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.TEXT),
                content=TextContent(text="added by the function"),
                name="note",
            ),
        )
        assert memory.get_stuff_as_str("note") == "added by the function"

    def test_the_paths_never_travel(self) -> None:
        memory = _memory()
        call_memory = memory.with_file_paths(file_paths={entry_file_url_digest(url=BUDGET_URL): Path("/files/1/budget.xlsx")})

        assert call_memory.dump_for_transport() == memory.dump_for_transport()
        assert call_memory.model_dump() == memory.model_dump()
