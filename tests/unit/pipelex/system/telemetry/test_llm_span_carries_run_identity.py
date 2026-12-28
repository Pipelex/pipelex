"""The LLM generation span carries the run's identity.

`$ai_generation` is the artifact the whole campaign exists for: on the hosted
plane every one of them used to be attributed to the deployment. The exporter
resolves per span, which only helps if the span site actually writes the run's
identity onto the span — so this drives the real `_start_otel_span_llm` on a real
`LLMJob` and reads the attributes back off the span OTel produced.
"""

from typing import Any

import pytest
from opentelemetry.sdk.trace import Span as SdkSpan
from opentelemetry.sdk.trace import TracerProvider
from pytest_mock import MockerFixture
from typing_extensions import override

from pipelex.cogt.inference.inference_call_summary import InferenceOperation
from pipelex.cogt.inference.inference_constants import InferenceOutputType
from pipelex.cogt.inference.inference_span import start_inference_span
from pipelex.cogt.llm.llm_job import LLMJob
from pipelex.cogt.llm.llm_job_components import LLMJobConfig, LLMJobParams
from pipelex.cogt.llm.llm_prompt import LLMPrompt
from pipelex.cogt.llm.llm_worker_abstract import LLMWorkerAbstract
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.cogt.usage.cost_category import CostCategory
from pipelex.system.caller_identity import CallerIdentity
from pipelex.system.job_metadata import JobMetadata, OtelContext, RunMetadata, UnitJobId
from pipelex.system.telemetry.otel_constants import GenAISpanAttr, LangfuseSpanAttr, OTelConstants, PipelexSpanAttr
from pipelex.system.telemetry.span_content import SpanContentCapture
from pipelex.system.telemetry.telemetry_manager_abstract import TelemetryManagerAbstract
from pipelex.tools.typing.pydantic_utils import BaseModelTypeVar
from tests.helpers.recording_work_policy import recording_work_policy


class _StubLLMWorker(LLMWorkerAbstract):
    """A worker that is never asked to generate — only to build a span."""

    @override
    async def _gen_text(self, llm_job: LLMJob) -> str:
        raise NotImplementedError

    @override
    async def _gen_object(self, llm_job: LLMJob, *, schema: type[BaseModelTypeVar]) -> BaseModelTypeVar:
        raise NotImplementedError


def _make_worker() -> _StubLLMWorker:
    inference_model = InferenceModelSpec(
        backend_name="openai",
        name="gpt-test",
        sdk="openai",
        model_type=ModelType.LLM,
        model_id="gpt-test-id",
        inputs=["text"],
        outputs=["text"],
        costs={CostCategory.INPUT: 1, CostCategory.OUTPUT: 2},
        thinking_mode=ThinkingMode.NONE,
        max_tokens=None,
        max_prompt_images=None,
    )
    return _StubLLMWorker(inference_model=inference_model)


def _make_llm_job(
    *,
    extras: dict[str, str] | None = None,
    method_id: str | None = None,
    capture_pipe_codes: bool | None = None,
    pipe_id: str | None = None,
) -> LLMJob:
    job_metadata = JobMetadata(
        run_metadata=RunMetadata(
            user_id="user-42",
            pipeline_run_id="run-1",
            storage_scope="tenant/run-1",
            read_scope=None,
            extras=extras or {},
            method_id=method_id,
            capture_pipe_codes=capture_pipe_codes,
        ),
        pipe_code="some_pipe",
        pipe_id=pipe_id,
        unit_job_id=UnitJobId.LLM_GEN_TEXT,
        otel_context=OtelContext(
            trace_id=1234,
            trace_name="some_pipe_abc12345",
            trace_name_redacted="abc12345",
            span_id=OTelConstants.OTEL_VIRTUAL_ROOT_PARENT_SPAN_ID,
            is_sampled=True,
        ),
    )
    return LLMJob(
        job_metadata=job_metadata,
        llm_prompt=LLMPrompt(user_text="hello"),
        job_params=LLMJobParams(temperature=0.5),
        job_config=LLMJobConfig(schema_reask_max_attempts=1),
    )


def _start_span(*, mocker: MockerFixture, llm_job: LLMJob) -> SdkSpan:
    mocker.patch.object(TelemetryManagerAbstract, "get_instance_tracer", return_value=TracerProvider().get_tracer("test"))
    span = _make_worker()._start_otel_span_llm(llm_job=llm_job, output_type=InferenceOutputType.TEXT)  # ruff: ignore[private-member-access] # pyright: ignore[reportPrivateUsage]
    assert isinstance(span, SdkSpan)
    return span


def _attributes(span: SdkSpan) -> dict[str, Any]:
    return dict(span.attributes or {})


class TestLLMSpanIdentity:
    @pytest.mark.parametrize("is_captured", [True, False])
    def test_the_span_holds_the_prompt_and_the_answer_when_a_destination_takes_them(self, mocker: MockerFixture, is_captured: bool) -> None:
        mocker.patch.object(TelemetryManagerAbstract, "get_span_content_capture", return_value=SpanContentCapture(is_captured=is_captured))
        llm_job = _make_llm_job()
        with recording_work_policy() as policy:
            span = _start_span(mocker=mocker, llm_job=llm_job)
            _make_worker()._end_otel_span_with_completion_text(span, llm_job=llm_job, completion_text="a short answer")  # ruff: ignore[private-member-access] # pyright: ignore[reportPrivateUsage]

        attributes = _attributes(span)
        assert (GenAISpanAttr.PROMPT_CONTENT in attributes) is is_captured
        assert attributes.get(GenAISpanAttr.COMPLETION_CONTENT) == ("a short answer" if is_captured else None)
        # No pipe runs around the call here, as on a distributed worker: the job names its caller.
        assert [request.caller_identity for request in policy.requests] == ([CallerIdentity(user_id="user-42")] * 2 if is_captured else [])

    def test_the_span_names_the_runs_user(self, mocker: MockerFixture) -> None:
        span = _start_span(mocker=mocker, llm_job=_make_llm_job())

        assert _attributes(span)[PipelexSpanAttr.RUN_USER_ID] == "user-42"

    def test_the_span_carries_the_runs_groups_serialized(self, mocker: MockerFixture) -> None:
        span = _start_span(mocker=mocker, llm_job=_make_llm_job(extras={"organization": "org_acme"}))

        assert _attributes(span)[PipelexSpanAttr.RUN_EXTRAS] == '{"organization": "org_acme"}'

    def test_a_run_with_no_groups_writes_no_groups_attribute(self, mocker: MockerFixture) -> None:
        span = _start_span(mocker=mocker, llm_job=_make_llm_job())

        assert PipelexSpanAttr.RUN_EXTRAS not in _attributes(span)

    def test_langfuse_gets_the_user_id_only_when_it_is_enabled(self, mocker: MockerFixture) -> None:
        mocker.patch.object(TelemetryManagerAbstract, "get_langfuse_enabled", return_value=True)
        span = _start_span(mocker=mocker, llm_job=_make_llm_job())

        assert _attributes(span)[LangfuseSpanAttr.USER_ID] == "user-42"

    def test_langfuse_user_id_is_absent_when_langfuse_is_off(self, mocker: MockerFixture) -> None:
        mocker.patch.object(TelemetryManagerAbstract, "get_langfuse_enabled", return_value=False)
        span = _start_span(mocker=mocker, llm_job=_make_llm_job())

        assert LangfuseSpanAttr.USER_ID not in _attributes(span)

    def test_the_span_carries_the_runs_method_and_the_pipe_id_of_the_pipe_that_made_the_call(self, mocker: MockerFixture) -> None:
        span = _start_span(mocker=mocker, llm_job=_make_llm_job(method_id="mt_abc", pipe_id="f" * 32))

        attributes = _attributes(span)
        assert attributes[PipelexSpanAttr.RUN_METHOD_ID] == "mt_abc"
        assert attributes[PipelexSpanAttr.PIPE_ID] == "f" * 32

    def test_a_call_with_no_method_and_no_pipe_id_writes_neither(self, mocker: MockerFixture) -> None:
        attributes = _attributes(_start_span(mocker=mocker, llm_job=_make_llm_job()))

        assert PipelexSpanAttr.RUN_METHOD_ID not in attributes
        assert PipelexSpanAttr.PIPE_ID not in attributes
        assert PipelexSpanAttr.RUN_CAPTURE_PIPE_CODES not in attributes

    def test_the_span_carries_the_runs_pipe_code_setting(self, mocker: MockerFixture) -> None:
        span = _start_span(mocker=mocker, llm_job=_make_llm_job(capture_pipe_codes=True))

        assert _attributes(span)[PipelexSpanAttr.RUN_CAPTURE_PIPE_CODES] is True


class TestEveryInferenceSpanCarriesTheRunsMethod:
    def test_an_image_generation_span_carries_the_runs_method_and_the_pipe_id_of_the_pipe_that_made_the_call(self, mocker: MockerFixture) -> None:
        """The method attributes are written where every kind of inference call opens its span, not by the LLM worker alone."""
        mocker.patch.object(TelemetryManagerAbstract, "get_instance_tracer", return_value=TracerProvider().get_tracer("test"))
        job_metadata = _make_llm_job(method_id="mt_abc", pipe_id="f" * 32, capture_pipe_codes=False).job_metadata

        span = start_inference_span(
            job_metadata=job_metadata,
            operation=InferenceOperation.IMG_GEN,
            inference_model=_make_worker().inference_model,
            request_model="gpt-test-id",
            output_type=InferenceOutputType.IMAGE,
        )

        assert isinstance(span, SdkSpan)
        attributes = _attributes(span)
        assert attributes[PipelexSpanAttr.RUN_METHOD_ID] == "mt_abc"
        assert attributes[PipelexSpanAttr.PIPE_ID] == "f" * 32
        assert attributes[PipelexSpanAttr.RUN_CAPTURE_PIPE_CODES] is False
