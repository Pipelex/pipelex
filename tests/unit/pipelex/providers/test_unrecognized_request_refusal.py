"""A provider's HTTP 400 that no signal recognises, from the request's answer to each reader of the failure.

It reports ``pipelex.provider.request_refused``: the caller learns that the provider refused the request, and only
whoever runs the runtime reads the provider's own words. Each worker is driven through its real SDK client over a
stubbed transport, on the plain path and on the structured one, where instructor wraps the SDK's exception. The Mistral
SDK sends through ``httpx2``, the OpenAI one through ``httpx``.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, NamedTuple, cast

import httpx
import httpx2
import pytest
from instructor import from_mistral, from_openai
from instructor.core.exceptions import InstructorRetryException
from mistralai.client import Mistral
from mthds.protocol.problem.registry import CoreCode, ProblemDomain, RetryVerdict, StepKind
from openai import AsyncOpenAI
from opentelemetry.sdk.trace import Span as SdkSpan
from opentelemetry.sdk.trace import TracerProvider
from posthog import Posthog
from pydantic import BaseModel

from pipelex.cogt.exceptions import InferenceErrorCategory, LLMCompletionError
from pipelex.cogt.inference.error_classification import ProviderErrorMetadata, UserActionKind
from pipelex.cogt.inference.error_classify import InferenceErrorFamily, classify_inference_error
from pipelex.cogt.inference.error_render import render_inference_error
from pipelex.cogt.inference.inference_span import end_inference_span
from pipelex.cogt.inference.provider_name import ProviderName
from pipelex.cogt.llm.structured_output import StructureMethod
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.errors.error_codes import error_code_spec
from pipelex.errors.problem import ProblemView, caller_view_of, problem_metadata
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.graph.node_problem import make_node_problem
from pipelex.pipe_run.exceptions import PipeRouterError
from pipelex.system.error_tracking.error_tracking import reaches_error_trackers
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.telemetry.otel_constants import PipelexSpanAttr, SpanCategory
from pipelex.system.telemetry.posthog_span_exporter import PostHogSpanExporter
from pipelex.system.telemetry.telemetry_config import TelemetryRedactionConfig
from pipelex.system.telemetry.telemetry_identity import RunIdentityPolicy
from tests.helpers import mistral_request, openai_completions_request
from tests.helpers.completion_stop import make_text_llm_job
from tests.helpers.instructor_test_utils import make_llm_job
from tests.unit.pipelex.providers.provider_refusals import Body, answering

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from pytest_mock import MockerFixture

    from pipelex.cogt.llm.llm_worker_abstract import LLMWorkerAbstract

_BACKEND_NAME = "test-backend"

# OpenAI's refusal of a tool name, as it answered it on 2026-12-18
_OPENAI_TOOL_NAME: Body = {
    "error": {
        "message": "Invalid 'tools[0].name': string does not match pattern",
        "type": "invalid_request_error",
        "param": "tools[0].name",
        "code": "invalid_value",
    }
}
# Mistral's refusal of the same name, as it answered it the same day
_MISTRAL_FUNCTION_NAME: Body = {
    "object": "error",
    "message": "Function name was legal·contracts__Result but must be a-z, A-Z, 0-9",
    "type": "invalid_request_message",
    "code": "3290",
}


class _Answer(BaseModel):
    text: str


class _Refusal(NamedTuple):
    """One provider's refusal, and every run of its words that must stay out of what a caller reads."""

    body: Body
    sentence: str
    provider_words: tuple[str, ...]


_OPENAI_REFUSAL = _Refusal(
    body=_OPENAI_TOOL_NAME,
    sentence="string does not match pattern",
    provider_words=("string does not match pattern", "tools[0]", "invalid_request_error", "invalid_value"),
)
_MISTRAL_REFUSAL = _Refusal(
    body=_MISTRAL_FUNCTION_NAME,
    sentence="but must be a-z, A-Z, 0-9",
    provider_words=("but must be a-z", "Function name was", "invalid_request_message", "3290"),
)


async def _run_worker(*, worker: LLMWorkerAbstract, mocker: MockerFixture, is_structured: bool) -> None:
    worker.inference_model.name = "test-model"
    if is_structured:
        llm_job = make_llm_job(mocker)
        llm_job.job_params.seed = None
        await worker._gen_object(llm_job=llm_job, schema=_Answer)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
    else:
        await worker._gen_text(llm_job=make_text_llm_job())  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]


async def _call_openai(mocker: MockerFixture, is_structured: bool) -> None:
    worker, _ = openai_completions_request.make_worker(
        mocker, thinking_mode=ThinkingMode.NONE, response=openai_completions_request.tool_call_completion()
    )
    async with httpx.AsyncClient(transport=answering(body=_OPENAI_TOOL_NAME)) as http_client:
        sdk_client = AsyncOpenAI(api_key="test-key", max_retries=0, http_client=http_client)
        worker.openai_client_for_text = sdk_client
        worker.instructor_for_objects = from_openai(client=sdk_client, mode=StructureMethod.INSTRUCTOR_OPENAI_TOOLS.as_instructor_mode())
        await _run_worker(worker=worker, mocker=mocker, is_structured=is_structured)


async def _call_mistral(mocker: MockerFixture, is_structured: bool) -> None:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status_code=400, json=_MISTRAL_FUNCTION_NAME, request=request)

    worker, _ = mistral_request.make_worker(mocker, thinking_mode=ThinkingMode.NONE, response=mistral_request.tool_call_response())
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(refuse)) as http_client:
        sdk_client = Mistral(api_key="test-key", async_client=http_client)
        worker.mistral_client_for_text = sdk_client
        worker.instructor_for_objects = from_mistral(
            client=sdk_client, mode=StructureMethod.INSTRUCTOR_MISTRAL_TOOLS.as_instructor_mode(), use_async=True
        )
        await _run_worker(worker=worker, mocker=mocker, is_structured=is_structured)


async def _refused_call(
    *, mocker: MockerFixture, call_provider: Callable[[MockerFixture, bool], Awaitable[None]], is_structured: bool
) -> LLMCompletionError:
    """The error a refused call leaves its worker with, attributed to the model and backend as the worker's public method does."""
    with pytest.raises(LLMCompletionError) as exc_info:
        await call_provider(mocker, is_structured)
    error = exc_info.value
    error.fill_model_and_provider(model_handle="test-model", backend_name=_BACKEND_NAME)
    return error


def _assert_without_provider_words(*, text: str, refusal: _Refusal) -> None:
    for words in refusal.provider_words:
        assert words not in text, words


@pytest.mark.asyncio(loop_scope="class")
@pytest.mark.parametrize("is_structured", [False, True], ids=["plain", "structured"])
@pytest.mark.parametrize(
    ("call_provider", "refusal"),
    [pytest.param(_call_openai, _OPENAI_REFUSAL, id="openai"), pytest.param(_call_mistral, _MISTRAL_REFUSAL, id="mistral")],
)
class TestUnrecognizedRequestRefusal:
    async def test_it_is_a_refusal_the_call_is_not_repeated_for(
        self, mocker: MockerFixture, call_provider: Callable[[MockerFixture, bool], Awaitable[None]], refusal: _Refusal, is_structured: bool
    ) -> None:
        error = await _refused_call(mocker=mocker, call_provider=call_provider, is_structured=is_structured)

        assert isinstance(error.__cause__, InstructorRetryException) is is_structured
        assert error.resolve_error_code() == PipelexErrorCode.PROVIDER_REQUEST_REFUSED
        assert error.error_category is InferenceErrorCategory.UNKNOWN
        assert not error.error_category.is_retryable
        assert error.user_action is not None
        assert error.user_action.kind is UserActionKind.CONTACT_SUPPORT
        # The advice blames neither the prompt nor an unclassified error, and quotes nothing the provider said.
        assert error.user_action.detail.startswith("The provider refused the request for a reason Pipelex does not recognize")
        _assert_without_provider_words(text=error.user_action.detail, refusal=refusal)

    async def test_the_providers_words_never_reach_a_caller(
        self, mocker: MockerFixture, call_provider: Callable[[MockerFixture, bool], Awaitable[None]], refusal: _Refusal, is_structured: bool
    ) -> None:
        """Every record a caller can read says the provider refused, and none of what it said."""
        error = await _refused_call(mocker=mocker, call_provider=call_provider, is_structured=is_structured)
        # As a run fails: the router's error above the worker's, its own message quoting the one below it.
        run_error = PipeRouterError(
            message=f"Pipe 'review' failed: {error.message}", run_mode=PipeRunMode.LIVE, pipe_code="review", output_name=None, pipe_stack=["review"]
        )
        run_error.__cause__ = error

        caller = run_error.to_problem(view=ProblemView.CALLER)
        assert caller.code == PipelexErrorCode.PROVIDER_REQUEST_REFUSED
        assert caller.detail == "The provider refused the request made to the model 'test-model', for a reason the runtime does not recognize."
        assert caller.next_step.kind == StepKind.REPORT
        assert caller.params is not None
        assert caller.params.as_wire() == {"model": "test-model", "provider": _BACKEND_NAME}
        assert caller.diagnostics is None

        # The operator's record a host stores is what its caller is served from, and the graph node is persisted as it is.
        operator = run_error.to_problem(view=ProblemView.OPERATOR)
        served_from_the_record = caller_view_of(problem=operator)
        node_problem = make_node_problem(error=run_error, pipe_code="review", pipe_path=["review"])
        for public_problem in (caller, served_from_the_record, node_problem):
            _assert_without_provider_words(text=json.dumps(public_problem.to_wire(), ensure_ascii=False), refusal=refusal)
        _assert_without_provider_words(text=problem_metadata(problem=operator).model_dump_json(), refusal=refusal)

    async def test_the_operator_reads_the_providers_words_and_is_told(
        self, mocker: MockerFixture, call_provider: Callable[[MockerFixture, bool], Awaitable[None]], refusal: _Refusal, is_structured: bool
    ) -> None:
        """The provider's words ride the operator's diagnostics, and the code's status and domain report the failure to them."""
        error = await _refused_call(mocker=mocker, call_provider=call_provider, is_structured=is_structured)

        operator = error.to_problem(view=ProblemView.OPERATOR)

        assert operator.diagnostics is not None
        assert refusal.sentence in operator.diagnostics.message
        assert operator.diagnostics.provider is not None
        assert operator.diagnostics.provider.status == 400
        assert operator.diagnostics.provider.message is not None
        assert refusal.sentence in operator.diagnostics.provider.message
        # Beside the diagnostics, the operator's problem says no more than the caller's.
        wire_beside_diagnostics = {name: member for name, member in operator.to_wire().items() if name != "diagnostics"}
        _assert_without_provider_words(text=json.dumps(wire_beside_diagnostics, ensure_ascii=False), refusal=refusal)

    async def test_no_span_attribute_carries_the_providers_words(
        self, mocker: MockerFixture, call_provider: Callable[[MockerFixture, bool], Awaitable[None]], refusal: _Refusal, is_structured: bool
    ) -> None:
        """The generation span names the failure in its attributes by its category, and PostHog receives nothing the provider said."""
        error = await _refused_call(mocker=mocker, call_provider=call_provider, is_structured=is_structured)
        span = (
            TracerProvider()
            .get_tracer("test")
            .start_span(
                name="review: llm_gen_text",
                attributes={PipelexSpanAttr.SPAN_CATEGORY: SpanCategory.INFERENCE.value, PipelexSpanAttr.PIPELINE_RUN_ID: "run-1"},
            )
        )
        end_inference_span(span=span, error=error, tokens_usage=None, attempt_count=1, response_model=None)
        assert isinstance(span, SdkSpan)
        _assert_without_provider_words(text=str(dict(span.attributes or {})), refusal=refusal)

        posthog_client = mocker.MagicMock(spec=Posthog)
        exporter = PostHogSpanExporter(
            posthog_client=cast("Posthog", posthog_client),
            fallback_distinct_id=None,
            run_identity_policy=RunIdentityPolicy.NONE,
            redaction_config=TelemetryRedactionConfig(
                redact_content=False, redact_pipe_codes=False, redact_output_class_names=False, content_max_length=None
            ),
        )
        exporter.export([span])
        assert posthog_client.capture.call_args_list
        _assert_without_provider_words(text=str(posthog_client.capture.call_args_list), refusal=refusal)


class TestRequestRefusedCode:
    def test_the_code_reaches_the_error_trackers_and_invites_no_retry(self) -> None:
        """It is reported exactly as ``runtime.unexpected``, the code it replaces, is."""
        spec = error_code_spec(PipelexErrorCode.PROVIDER_REQUEST_REFUSED)
        replaced = error_code_spec(CoreCode.RUNTIME_UNEXPECTED)

        assert (spec.status, spec.domain, spec.retry) == (502, ProblemDomain.RUNTIME, RetryVerdict.NO)
        assert spec.actor_step is StepKind.REPORT
        assert spec.other_step is StepKind.REPORT
        assert spec.status is not None
        assert replaced.status is not None
        assert reaches_error_trackers(status=spec.status, domain=spec.domain)
        assert reaches_error_trackers(status=replaced.status, domain=replaced.domain)

    @pytest.mark.parametrize("family", list(InferenceErrorFamily))
    def test_every_family_reports_it_and_names_the_model(self, family: InferenceErrorFamily) -> None:
        metadata = ProviderErrorMetadata(
            provider=ProviderName.OPENAI, sdk_exception_type="BadRequestError", message="an unheard-of refusal", status_code=400
        )
        rendered = render_inference_error(
            metadata=metadata,
            classification=classify_inference_error(metadata, family=family),
            family=family,
            model_desc="test-model-desc",
            model_handle="test-model",
        )

        caller = rendered.to_problem(view=ProblemView.CALLER)
        assert caller.code == PipelexErrorCode.PROVIDER_REQUEST_REFUSED
        assert caller.params is not None
        assert caller.params.as_wire() == {"model": "test-model"}
        assert "unheard-of" not in json.dumps(caller.to_wire())

    @pytest.mark.parametrize("status_code", [405, 409, 411, 422])
    def test_another_unrecognized_4xx_keeps_its_reading(self, status_code: int) -> None:
        metadata = ProviderErrorMetadata(
            provider=ProviderName.OPENAI, sdk_exception_type="APIStatusError", message="an unheard-of refusal", status_code=status_code
        )

        classification = classify_inference_error(metadata, family=InferenceErrorFamily.LLM)

        assert classification.category is InferenceErrorCategory.CONFIGURATION
        assert classification.user_action_kind is UserActionKind.CHANGE_INPUT
        assert classification.error_code == CoreCode.RUNTIME_UNEXPECTED
