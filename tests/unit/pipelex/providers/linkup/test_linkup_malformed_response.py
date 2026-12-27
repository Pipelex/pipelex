"""A response the Linkup SDK refuses to read is the provider's fault, and the request is still billed."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, NoReturn

import pytest
from linkup import LinkupFetchResponse, LinkupSourcedAnswer
from mthds.protocol.problem.registry import CoreCode

from pipelex.cogt.usage.token_category import TokenCategory
from pipelex.errors.problem import ProblemView
from pipelex.providers.linkup.linkup_exceptions import LinkupExtractResponseError, LinkupSearchResponseError
from pipelex.reporting.reporting_protocol import ReportingProtocol
from tests.unit.pipelex.providers.linkup.linkup_test_helpers import (
    linkup_extract_job,
    linkup_extract_worker,
    linkup_search_job,
    linkup_search_worker,
)

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

# A value of the response, which the error never quotes
_SECRET_TEXT = "the page's own words"


def _read_a_search_without_its_answer(**_kwargs: Any) -> NoReturn:
    LinkupSourcedAnswer.model_validate({"answer": [_SECRET_TEXT], "sources": []})
    pytest.fail("the SDK read a malformed search response")


def _read_a_page_without_its_text(**_kwargs: Any) -> NoReturn:
    LinkupFetchResponse.model_validate({"markdown": [_SECRET_TEXT], "favicon": ""})
    pytest.fail("the SDK read a malformed fetch response")


@pytest.mark.asyncio(loop_scope="class")
class TestLinkupMalformedResponse:
    async def test_a_search_response_the_sdk_refuses(self, mocker: MockerFixture) -> None:
        worker = linkup_search_worker(mocker, response=None)
        mocker.patch.object(worker, "_linkup_client").async_search = mocker.AsyncMock(side_effect=_read_a_search_without_its_answer)
        search_job = linkup_search_job(query="what does Acme make")

        with pytest.raises(LinkupSearchResponseError, match=r"Linkup search returned a malformed response: .*answer") as exc_info:
            await worker.search_sourced_answer(search_job=search_job)

        assert exc_info.value.to_problem(view=ProblemView.CALLER).code == CoreCode.PROVIDER_RESPONSE_INVALID
        assert _SECRET_TEXT not in str(exc_info.value)
        usage = search_job.job_report.search_tokens_usage
        assert usage is not None
        assert usage.nb_tokens_by_category[TokenCategory.INPUT] > 0

    async def test_a_fetch_response_the_sdk_refuses(self, mocker: MockerFixture) -> None:
        reporting_delegate = mocker.Mock(spec=ReportingProtocol)
        fetch = mocker.AsyncMock(side_effect=_read_a_page_without_its_text)
        worker = linkup_extract_worker(mocker, fetch=fetch, reporting_delegate=reporting_delegate)
        extract_job = linkup_extract_job()

        with pytest.raises(LinkupExtractResponseError, match=r"Linkup fetch returned a malformed response: .*markdown") as exc_info:
            await worker.extract_pages(extract_job=extract_job)

        assert exc_info.value.to_problem(view=ProblemView.CALLER).code == CoreCode.PROVIDER_RESPONSE_INVALID
        assert _SECRET_TEXT not in str(exc_info.value)
        usage = extract_job.job_report.extract_tokens_usage
        assert usage is not None
        assert usage.nb_tokens_by_category[TokenCategory.INPUT] > 0
        reporting_delegate.report_inference_job.assert_called_once_with(inference_job=extract_job)

    async def test_a_fetch_that_failed_before_it_was_billed_reports_nothing(self, mocker: MockerFixture) -> None:
        reporting_delegate = mocker.Mock(spec=ReportingProtocol)
        worker = linkup_extract_worker(mocker, fetch=mocker.AsyncMock(side_effect=ConnectionError), reporting_delegate=reporting_delegate)

        with pytest.raises(ConnectionError):
            await worker.extract_pages(extract_job=linkup_extract_job())

        reporting_delegate.report_inference_job.assert_not_called()
