from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pytest

from pipelex.cogt.document import prompt_document_utils
from pipelex.cogt.document.prompt_document import PromptDocument, PromptDocumentUri
from pipelex.cogt.document.prompt_document_utils import prep_prompt_documents
from pipelex.cogt.image.prompt_image import PromptImage, PromptImageUri
from pipelex.cogt.image.prompt_image_utils import prep_prompt_images
from pipelex.tools.uri.exceptions import PromptMediaBudgetError
from pipelex.tools.uri.prepared_file import PreparedFileBase64
from pipelex.tools.uri.prompt_media_budget import scoped_prompt_media_budget
from pipelex.tools.uri.uri_bytes import MAX_CONCURRENT_URI_READS
from tests.helpers.storage_uri_prompt_files import PDF_BYTES, PNG_BYTES, STORED_IMAGE, STORED_PDF, mock_storage_load

if TYPE_CHECKING:
    from unittest.mock import AsyncMock

    from pytest_mock import MockerFixture


def _use_budget(mocker: MockerFixture, *, budget: int) -> None:
    """One inference call's images and documents may load `budget` bytes together."""
    mocker.patch("pipelex.cogt.image.prompt_image_utils.prompt_media_max_bytes", return_value=budget)
    mocker.patch("pipelex.cogt.document.prompt_document_utils.prompt_media_max_bytes", return_value=budget)


@pytest.mark.asyncio(loop_scope="class")
class TestPromptMediaBudget:
    async def test_images_within_the_budget_are_loaded(self, mocker: MockerFixture) -> None:
        mock_storage_load(mocker)
        _use_budget(mocker, budget=2 * len(PNG_BYTES))

        two_images: list[PromptImage] = [PromptImageUri(uri=STORED_IMAGE), PromptImageUri(uri=STORED_IMAGE)]
        prepared = await prep_prompt_images(prompt_images=two_images, is_http_url_enabled=False)

        assert [type(prepared_file) for prepared_file in prepared] == [PreparedFileBase64, PreparedFileBase64]

    async def test_images_past_the_budget_are_refused_and_the_rest_left_unread(self, mocker: MockerFixture) -> None:
        load = mock_storage_load(mocker)
        _use_budget(mocker, budget=len(PNG_BYTES))
        nb_images = 4 * MAX_CONCURRENT_URI_READS
        prompt_images: list[PromptImage] = [PromptImageUri(uri=STORED_IMAGE, input_name=f"photos[{index_image}]") for index_image in range(nb_images)]

        with pytest.raises(PromptMediaBudgetError) as exc_info:
            await prep_prompt_images(prompt_images=prompt_images, is_http_url_enabled=False)

        assert exc_info.value.limit == len(PNG_BYTES)
        assert exc_info.value.size == 2 * len(PNG_BYTES)
        assert exc_info.value.problem_params()["unit"] == "bytes"
        assert load.await_count < nb_images

    async def test_one_call_s_images_and_documents_share_the_budget(self, mocker: MockerFixture) -> None:
        mock_storage_load(mocker)
        _use_budget(mocker, budget=len(PNG_BYTES) + len(PDF_BYTES) - 1)
        prompt_images: list[PromptImage] = [PromptImageUri(uri=STORED_IMAGE)]
        prompt_documents: list[PromptDocument] = [PromptDocumentUri(uri=STORED_PDF, input_name="brief")]

        # Prepared in calls of their own, each fits.
        await prep_prompt_images(prompt_images=prompt_images, is_http_url_enabled=False)
        await prep_prompt_documents(prompt_documents=prompt_documents, is_http_url_enabled=False)

        with scoped_prompt_media_budget():
            await prep_prompt_images(prompt_images=prompt_images, is_http_url_enabled=False)
            with pytest.raises(PromptMediaBudgetError, match="a document of 'brief'") as exc_info:
                await prep_prompt_documents(prompt_documents=prompt_documents, is_http_url_enabled=False)
        assert exc_info.value.input_name == "brief"

    async def test_a_stored_file_is_read_under_what_the_budget_has_left(self, mocker: MockerFixture) -> None:
        """A stored file is read capped at what the call's budget has left, so one past it is refused by its size."""
        mock_storage_load(mocker)
        budget = len(PNG_BYTES) + len(PDF_BYTES) - 1
        _use_budget(mocker, budget=budget)
        prompt_images: list[PromptImage] = [PromptImageUri(uri=STORED_IMAGE)]
        prompt_documents: list[PromptDocument] = [PromptDocumentUri(uri=STORED_PDF, input_name="brief")]

        with scoped_prompt_media_budget():
            await prep_prompt_images(prompt_images=prompt_images, is_http_url_enabled=False)
            with pytest.raises(PromptMediaBudgetError, match="a document of 'brief'") as exc_info:
                await prep_prompt_documents(prompt_documents=prompt_documents, is_http_url_enabled=False)

        capped_read = cast("AsyncMock", prompt_document_utils.get_storage_provider().load_with_metadata_capped)
        read_caps = [read_call.kwargs["max_bytes"] for read_call in capped_read.await_args_list]
        assert read_caps == [budget, budget - len(PNG_BYTES)]
        assert exc_info.value.limit == budget
        assert exc_info.value.size == len(PNG_BYTES) + len(PDF_BYTES)
