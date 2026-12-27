"""Linkup bills by the request, so its workers record each call as one request priced at the model's rate.

The rates are per million tokens, so a request is recorded as a million tokens in and out, and the usage says it counts
requests. The event every inference call ends with keeps the request's cost and writes no token counts, which would
otherwise add a million tokens to a dashboard of tokens for every search. No provider is called: the SDK client is
mocked, so this needs no inference marker.
"""

from __future__ import annotations

import logging
import math
from typing import TYPE_CHECKING

import pytest
from linkup import LinkupFetchResponse, LinkupSourcedAnswer
from pydantic import BaseModel

from pipelex.cogt.inference.inference_call_summary import INFERENCE_CALL_ENDS_MESSAGE
from pipelex.cogt.usage.pricing_unit import PricingUnit
from pipelex.cogt.usage.token_category import TokenCategory
from pipelex.system.telemetry.otel_constants import GenAISpanAttr
from pipelex.tools.log.log_fields import attached_field_names
from tests.unit.pipelex.providers.linkup.linkup_test_helpers import (
    LINKUP_REQUEST_RATE,
    linkup_extract_job,
    linkup_extract_worker,
    linkup_search_job,
    linkup_search_worker,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from pytest_mock import MockerFixture

    from pipelex.cogt.usage.usage_cost import TokensUsage

SUMMARY_LOGGER = "pipelex.cogt.inference.inference_call_summary"
ONE_REQUEST = {TokenCategory.INPUT: 1_000_000, TokenCategory.OUTPUT: 1_000_000}


class CompanyBrief(BaseModel):
    name: str
    summary: str


async def _search_sourced_answer(mocker: MockerFixture) -> TokensUsage | None:
    worker = linkup_search_worker(mocker, response=LinkupSourcedAnswer(answer="Acme makes anvils.", sources=[]))
    search_job = linkup_search_job(query="what does Acme make")
    await worker.search_sourced_answer(search_job=search_job)
    return search_job.job_report.search_tokens_usage


async def _search_structured(mocker: MockerFixture) -> TokensUsage | None:
    worker = linkup_search_worker(mocker, response={"name": "Acme", "summary": "Acme makes anvils."})
    search_job = linkup_search_job(query="what does Acme make")
    await worker.search_structured(search_job=search_job, schema=CompanyBrief)
    return search_job.job_report.search_tokens_usage


async def _fetch_page(mocker: MockerFixture) -> TokensUsage | None:
    # `favicon` is required from linkup-sdk 0.15, and no field of the response before it
    page = LinkupFetchResponse.model_validate({"markdown": "# Acme", "favicon": "https://example.com/favicon.ico"})
    worker = linkup_extract_worker(mocker, fetch=mocker.AsyncMock(return_value=page))
    extract_job = linkup_extract_job()
    await worker.extract_pages(extract_job=extract_job)
    return extract_job.job_report.extract_tokens_usage


@pytest.mark.asyncio(loop_scope="class")
class TestLinkupRequestPricing:
    @pytest.mark.parametrize(
        "run_call",
        [_search_sourced_answer, _search_structured, _fetch_page],
        ids=["a sourced-answer search", "a structured search", "a page fetch"],
    )
    async def test_a_linkup_call_is_priced_as_one_request_and_its_event_writes_no_token_counts(
        self, caplog: pytest.LogCaptureFixture, mocker: MockerFixture, run_call: Callable[[MockerFixture], Awaitable[TokensUsage | None]]
    ) -> None:
        with caplog.at_level(logging.INFO, logger=SUMMARY_LOGGER):
            tokens_usage = await run_call(mocker)

        assert tokens_usage is not None
        assert tokens_usage.nb_tokens_by_category == ONE_REQUEST
        assert tokens_usage.pricing_unit is PricingUnit.REQUEST
        (record,) = [record for record in caplog.records if record.name == SUMMARY_LOGGER and record.getMessage() == INFERENCE_CALL_ENDS_MESSAGE]
        fields = {name: getattr(record, name) for name in attached_field_names(record=record)}
        assert fields["outcome"] == "success"
        assert math.isclose(fields["cost_usd"], LINKUP_REQUEST_RATE)
        assert GenAISpanAttr.USAGE_INPUT_TOKENS not in fields
        assert GenAISpanAttr.USAGE_OUTPUT_TOKENS not in fields
