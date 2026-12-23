import base64
from pathlib import Path
from typing import Any

import pytest
from pytest_mock import MockerFixture

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.file_content import FileContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.pipeline.exceptions import PipelineInputContentError
from pipelex.pipeline.input_normalizer import prepare_file_inputs
from pipelex.tools.storage.exceptions import StorageInvalidUriError
from pipelex.tools.storage.storage_provider_abstract import StorageProviderAbstract, StoredData
from tests.unit.pipelex.tools.storage.address_choosing_provider import AddressChoosingStorageProvider

STORED_INPUT_URI = "pipelex-storage://org/uploads/moodboard.png"
FRESH_SIGNED_URL = "https://pipelex-app-dev.s3.us-west-2.amazonaws.com/org/uploads/moodboard.png?X-Amz-Signature=fresh"
STALE_SIGNED_URL = "https://pipelex-app-dev.s3.us-west-2.amazonaws.com/org/uploads/moodboard.png?X-Amz-Signature=expired"
HTTP_INPUT_URL = "https://example.com/moodboard.png"
CALLER_PUBLIC_URL = "https://cdn.example.com/moodboard.png"
# The leading bytes of a PNG file, which is what the stored moodboard's head read returns.
STORED_INPUT_HEAD = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"

CONTENT_CLASSES = [ImageContent, DocumentContent]


def _memory_with_content(content: FileContent) -> WorkingMemory:
    native_concept_code = NativeConceptCode.IMAGE if isinstance(content, ImageContent) else NativeConceptCode.DOCUMENT
    stuff = StuffFactory.make_stuff(
        concept=ConceptFactory.make_native_concept(native_concept_code=native_concept_code),
        content=content,
        name="visual",
    )
    return WorkingMemoryFactory.make_from_single_stuff(stuff)


async def _normalized_content(content: FileContent) -> Any:
    memory = await prepare_file_inputs(_memory_with_content(content), storage_scope="test/scope", read_scope=None, is_relocation_enabled=True)
    return memory.get_stuff("visual").content


@pytest.mark.asyncio(loop_scope="class")
class TestInputNormalizerPublicUrl:
    @pytest.fixture
    def mock_storage(self, mocker: MockerFixture) -> Any:
        """A storage provider whose signing returns a fresh link, installed where the normalizer looks it up."""
        storage = mocker.Mock(spec=StorageProviderAbstract)
        storage.load_head_with_metadata = mocker.AsyncMock(return_value=StoredData(data=STORED_INPUT_HEAD))
        storage.public_url = mocker.AsyncMock(return_value=FRESH_SIGNED_URL)
        mocker.patch("pipelex.pipeline.input_normalizer.get_storage_provider", return_value=storage)
        return storage

    @pytest.mark.parametrize("content_class", CONTENT_CLASSES)
    async def test_stored_reference_gets_a_signed_public_url(self, mock_storage: Any, content_class: type[FileContent]) -> None:
        """A pipelex-storage:// input is signed through the storage provider, and its url stays the durable reference."""
        normalized = await _normalized_content(content_class(url=STORED_INPUT_URI))

        assert isinstance(normalized, content_class)
        assert normalized.url == STORED_INPUT_URI
        assert normalized.public_url == FRESH_SIGNED_URL
        mock_storage.public_url.assert_awaited_once_with(uri=STORED_INPUT_URI)
        mock_storage.store.assert_not_called()

    @pytest.mark.parametrize("content_class", CONTENT_CLASSES)
    @pytest.mark.usefixtures("mock_storage")
    async def test_stored_reference_replaces_a_carried_public_url(self, content_class: type[FileContent]) -> None:
        """A link carried beside a reference, as a previous run's output passed back in carries one, may have expired: it is re-signed."""
        normalized = await _normalized_content(content_class(url=STORED_INPUT_URI, public_url=STALE_SIGNED_URL))

        assert normalized.url == STORED_INPUT_URI
        assert normalized.public_url == FRESH_SIGNED_URL

    @pytest.mark.parametrize("content_class", CONTENT_CLASSES)
    async def test_stored_reference_keeps_its_link_when_the_provider_has_none(
        self,
        mock_storage: Any,
        content_class: type[FileContent],
    ) -> None:
        """A provider that cannot link, in-memory storage for one, leaves whatever link the input carried."""
        mock_storage.public_url.return_value = None

        carrying = await _normalized_content(content_class(url=STORED_INPUT_URI, public_url=STALE_SIGNED_URL))
        bare = await _normalized_content(content_class(url=STORED_INPUT_URI))

        assert carrying.public_url == STALE_SIGNED_URL
        assert bare.public_url is None

    @pytest.mark.parametrize("content_class", CONTENT_CLASSES)
    async def test_stored_reference_the_provider_refuses_is_an_input_error(
        self,
        mock_storage: Any,
        content_class: type[FileContent],
    ) -> None:
        """A reference the provider refuses as a key, a path escaping local storage for one, is the caller's input fault."""
        mock_storage.public_url.side_effect = StorageInvalidUriError("Invalid key '../../etc/passwd': path traversal detected")

        with pytest.raises(PipelineInputContentError, match="cannot be linked") as exc_info:
            await _normalized_content(content_class(url="pipelex-storage://../../etc/passwd"))

        assert isinstance(exc_info.value.__cause__, StorageInvalidUriError)

    @pytest.mark.parametrize("content_class", CONTENT_CLASSES)
    async def test_http_url_is_its_own_public_url(self, mock_storage: Any, content_class: type[FileContent]) -> None:
        """An http(s) input with no public_url is already public: the url itself becomes the link, with no storage call."""
        normalized = await _normalized_content(content_class(url=HTTP_INPUT_URL))

        assert isinstance(normalized, content_class)
        assert normalized.url == HTTP_INPUT_URL
        assert normalized.public_url == HTTP_INPUT_URL
        mock_storage.public_url.assert_not_called()
        mock_storage.store.assert_not_called()

    @pytest.mark.parametrize("content_class", CONTENT_CLASSES)
    @pytest.mark.usefixtures("mock_storage")
    async def test_http_url_keeps_a_caller_supplied_public_url(self, content_class: type[FileContent]) -> None:
        """A caller who names a different public link for an http(s) input keeps it."""
        normalized = await _normalized_content(content_class(url=HTTP_INPUT_URL, public_url=CALLER_PUBLIC_URL))

        assert normalized.url == HTTP_INPUT_URL
        assert normalized.public_url == CALLER_PUBLIC_URL

    async def test_an_upload_carries_the_file_s_own_name_where_the_storage_lists_it(self, mocker: MockerFixture, tmp_path: Path) -> None:
        """A storage that chooses its addresses reads only a name in the key, which its owner then sees."""
        storage = AddressChoosingStorageProvider(root={})
        mocker.patch("pipelex.pipeline.input_normalizer.get_storage_provider", return_value=storage)
        local_path = tmp_path / "Été 2026.png"
        local_path.write_bytes(STORED_INPUT_HEAD)
        data_url = f"data:image/png;base64,{base64.b64encode(STORED_INPUT_HEAD).decode()}"

        from_path = await _normalized_content(ImageContent(url=str(local_path)))
        from_data_url = await _normalized_content(ImageContent(url=data_url, filename="mood board.png"))
        await _normalized_content(ImageContent(url=data_url))

        assert storage.handed_keys == ["test/scope/assets/Ete-2026.png", "test/scope/assets/mood-board.png", "test/scope/assets/input.png"]
        assert await storage.load(from_path.url) == STORED_INPUT_HEAD
        assert from_data_url.url == from_path.url
