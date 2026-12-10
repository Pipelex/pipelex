from pathlib import Path

import pytest
from pytest_mock import MockerFixture

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.file_format_sites import FileFormatSites
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.pipeline.exceptions import PipelineInputFileFormatError
from pipelex.pipeline.input_normalizer import prepare_file_inputs
from pipelex.tools.storage.local_storage_provider import LocalStorageProvider

STORAGE_SCOPE = "test/scope"


def _memory(*, local_path: Path) -> WorkingMemory:
    memory = WorkingMemoryFactory.make_empty()
    memory.add_new_stuff(
        name="contract",
        stuff=StuffFactory.make_stuff(
            concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.DOCUMENT),
            content=DocumentContent(url=str(local_path)),
            name="contract",
        ),
    )
    return memory


@pytest.fixture
def storage(mocker: MockerFixture, tmp_path: Path) -> LocalStorageProvider:
    provider = LocalStorageProvider(root_path=tmp_path / "storage")
    mocker.patch("pipelex.pipeline.input_normalizer.get_storage_provider", return_value=provider)
    return provider


@pytest.mark.asyncio(loop_scope="class")
class TestInputNormalizerUnreadableFileFormats:
    async def test_a_local_file_that_cannot_be_read_is_refused_by_a_site_with_formats(
        self,
        storage: LocalStorageProvider,  # ruff: ignore[unused-method-argument]
        tmp_path: Path,
    ):
        """The step judging the file refuses a file it cannot read, so the setup does too, rather than let it through unjudged."""
        memory = _memory(local_path=tmp_path / "missing.pdf")
        with pytest.raises(PipelineInputFileFormatError) as raised:
            await prepare_file_inputs(
                memory,
                storage_scope=STORAGE_SCOPE,
                read_scope=None,
                is_relocation_enabled=False,
                file_format_sites={"contract": FileFormatSites(root_formats=["pdf"], root_fields=None)},
            )
        assert raised.value.problem_params() == {"input": "contract", "field": "mime_type"}
        assert "cannot be read" in str(raised.value)

    async def test_a_local_file_that_cannot_be_read_is_left_to_its_reader_where_no_site_has_formats(
        self,
        storage: LocalStorageProvider,  # ruff: ignore[unused-method-argument]
        tmp_path: Path,
    ):
        memory = _memory(local_path=tmp_path / "missing.pdf")
        prepared = await prepare_file_inputs(memory, storage_scope=STORAGE_SCOPE, read_scope=None, is_relocation_enabled=False)
        content = prepared.get_stuff("contract").content
        assert isinstance(content, DocumentContent)
        assert content.url == str(tmp_path / "missing.pdf")
        assert content.mime_type is None
