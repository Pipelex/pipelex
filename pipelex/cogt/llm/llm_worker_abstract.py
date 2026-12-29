from __future__ import annotations

import sys
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any

from mthds.protocol.problem.registry import CoreCode, ModelContextExceededLimit
from typing_extensions import override

from pipelex import log
from pipelex.cogt.exceptions import (
    CogtError,
    CompletionOutputKind,
    CompletionTruncationLimit,
    InferenceErrorCategory,
    LLMCapabilityError,
    LLMCompletionError,
    LLMCompletionRefusedError,
    LLMCompletionTruncatedError,
    MaxTokensCeiling,
)
from pipelex.cogt.inference.error_classification import UserAction, UserActionKind, describe_instructor_failure
from pipelex.cogt.inference.inference_call_summary import InferenceCallSummary, InferenceOperation
from pipelex.cogt.inference.inference_constants import InferenceOutputType
from pipelex.cogt.inference.inference_span import end_inference_span, record_inference_span_usage, start_inference_span
from pipelex.cogt.inference.inference_worker_abstract import InferenceWorkerAbstract
from pipelex.cogt.inference.prompt_file_checks import check_prompt_documents_are_read, check_prompt_images_are_images
from pipelex.cogt.llm.completion_stop import AnswerStop, raise_for_completion_stop, read_incomplete_output
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.cogt.model_backends.constraints import ListedConstraint, ValuedConstraint
from pipelex.cogt.usage.token_category import TokenCategory
from pipelex.core.concepts.refused_search import work_refusal_under
from pipelex.core.stuffs.held_values import count_written_characters
from pipelex.system.caller_identity import CallerIdentity
from pipelex.system.exceptions import JobMetadataError
from pipelex.system.job_metadata import UnitJobId
from pipelex.system.telemetry.current_span import pipelex_span_active
from pipelex.system.telemetry.otel_constants import (
    GenAISpanAttr,
    LangfuseSpanAttr,
    OTelAttributeValue,
)
from pipelex.system.telemetry.otel_factory import OtelFactory
from pipelex.system.telemetry.span_content import make_span_content
from pipelex.system.telemetry.telemetry_manager_abstract import TelemetryManagerAbstract
from pipelex.tools.uri.prompt_media_budget import scoped_prompt_media_budget

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from opentelemetry.trace import Span
    from pydantic import BaseModel

    from pipelex.cogt.llm.instructor_attempts import InstructorAttempts
    from pipelex.cogt.llm.llm_job import LLMJob
    from pipelex.cogt.llm.llm_job_components import LLMJobParams
    from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
    from pipelex.reporting.reporting_protocol import ReportingProtocol
    from pipelex.tools.typing.pydantic_utils import BaseModelTypeVar


class LLMWorkerAbstract(InferenceWorkerAbstract, ABC):
    def __init__(
        self,
        inference_model: InferenceModelSpec,
        reporting_delegate: ReportingProtocol | None = None,
    ):
        """Initialize the LLMWorker.

        Args:
            inference_model (InferenceModelSpec): The inference model to be used by the worker.
            reporting_delegate (ReportingProtocol | None): An optional report delegate for reporting unit jobs.

        """
        InferenceWorkerAbstract.__init__(self, reporting_delegate=reporting_delegate)
        self.inference_model = inference_model

    #########################################################
    # Class methods
    #########################################################

    @classmethod
    def check_request(cls, *, inference_model: InferenceModelSpec, job_params: LLMJobParams, is_structured: bool) -> None:  # ruff: ignore[unused-class-method-argument]
        """Refuse a request this worker refuses before it calls its provider, from the model's spec and the job params alone.

        The worker runs it before every call, and bundle validation runs the same check against the
        model a pipe's setting resolves to, so a setting the model refuses is refused before a run
        spends anything. It reads nothing but its arguments and the config, and builds no SDK client.
        A worker that refuses more overrides it, from the same helpers its calls resolve the request
        with, so validation and the call never disagree. This base check holds for every worker: a
        model whose spec declares `thinking_mode = "none"` takes no reasoning setting.

        Args:
            inference_model: The spec of the model the request goes to.
            job_params: The job params the request sends, with the model's constraints applied.
            is_structured: Whether the request generates a structured output rather than text.

        Raises:
            LLMCapabilityError: When the worker refuses the request.

        """
        if inference_model.thinking_mode != ThinkingMode.NONE:
            return
        if job_params.reasoning_effort is not None or job_params.reasoning_budget is not None:
            msg = f"Model '{inference_model.desc}' does not support reasoning (thinking_mode=none)"
            raise LLMCapabilityError(msg).with_params(capability="reasoning")

    @classmethod
    def constrained_job_params(cls, *, inference_model: InferenceModelSpec, job_params: LLMJobParams) -> LLMJobParams | None:
        """The job params a request to the model sends once its spec's constraints are applied, `None` when none changes them.

        Args:
            inference_model: The spec of the model the request goes to.
            job_params: The job params the request was made with.

        Returns:
            A copy of the job params with the constraints applied, or None if no change was needed.

        """
        new_temperature = cls._scaled_temperature(inference_model=inference_model, temperature=job_params.temperature)
        has_changes = ListedConstraint.TEMPERATURE_MUST_BE_MULTIPLIED_BY_2 in inference_model.listed_constraints
        fixed_temperature = inference_model.valued_constraints.get(ValuedConstraint.FIXED_TEMPERATURE)
        if fixed_temperature is not None and new_temperature != fixed_temperature:
            new_temperature = fixed_temperature
            has_changes = True

        if not has_changes:
            return None

        max_tokens = job_params.max_tokens or inference_model.max_tokens
        return job_params.model_copy(update={"temperature": new_temperature, "max_tokens": max_tokens})

    @classmethod
    def _scaled_temperature(cls, *, inference_model: InferenceModelSpec, temperature: float) -> float:
        """The temperature a request asks for once the model's scale is applied, before a fixed temperature replaces it."""
        if ListedConstraint.TEMPERATURE_MUST_BE_MULTIPLIED_BY_2 in inference_model.listed_constraints:
            return temperature * 2
        return temperature

    @classmethod
    def _log_reasoning_sent(cls, *, api_name: str, settings: Mapping[str, object]) -> None:
        """Say the reasoning settings an LLM call sends, once per call, at DEBUG.

        DEBUG because the settings actually sent are what a diagnosis of an exhausted thinking budget or a
        refused parameter needs. The message is fixed; `api_name` and each setting sent ride as fields, a
        setting under the name of the request parameter that carries it. `check_request` resolves the same
        settings before the call, so a provider's resolvers and builders say nothing and each call site says
        it here. A setting the call does not send is passed as `None` and left out, and a call that sends none
        logs nothing.
        """
        sent = {name: value for name, value in settings.items() if value is not None}
        if not sent:
            return
        log.debug("Sending reasoning settings", fields={"api_name": api_name, **sent})

    #########################################################
    # Instance methods
    #########################################################

    @property
    @override
    def desc(self) -> str:
        return self.inference_model.tag

    @property
    def is_gen_object_supported(self) -> bool:
        return self.inference_model.is_gen_object_supported

    @property
    def is_vision_supported(self) -> bool:
        return self.inference_model.is_vision_supported

    #########################################################
    # OTel helper methods
    #########################################################

    def _get_provider_name(self) -> str:
        """The serving provider, `gen_ai.provider.name`: the Pipelex backend the call is sent to."""
        return self.inference_model.backend_name

    def _get_request_model_name(self) -> str:
        """The model id the call asks its backend for, `gen_ai.request.model`."""
        return self.inference_model.model_id

    def _get_response_model_name(self) -> str:
        """The id of the model serving the call, `gen_ai.response.model`, read again when the call ends."""
        return self.inference_model.model_id

    @classmethod
    def _attempt_count(cls, *, llm_job: LLMJob) -> int:
        """How many times the call asked the model: the attempts a structured generation recorded, else one."""
        return llm_job.job_report.attempt_count or 1

    def _call_summary(self, *, llm_job: LLMJob) -> InferenceCallSummary:
        """The event the call ends with, its model named as the span names it and its usage read off the reported job.

        The model names are read when the call ends, never here, before `_before_job` and the provider's answer, so a
        worker that names its model in either is named the same way on the event and on the span.
        """
        return InferenceCallSummary(
            operation=InferenceOperation.CHAT,
            model_handle=self.inference_model.name,
            read_inference_model=lambda: self.inference_model,
            read_tokens_usage=lambda: llm_job.job_report.llm_tokens_usage,
            read_request_model=self._get_request_model_name,
            read_response_model=self._get_response_model_name,
        )

    def _start_otel_span_llm(self, llm_job: LLMJob, *, output_type: InferenceOutputType, output_class_name: str | None = None) -> Span | None:
        """Start the generation span of the LLM call and return it, with the prompt on it when the span records.

        The span is the one every inference call opens (`pipelex.cogt.inference.inference_span`), with the request's
        parameters and the prompt beside it. Always includes full (non-redacted) values: each PostHog exporter redacts
        as its TelemetryRedactionConfig says. Safe to call if otel_context is None.
        """
        # Get context from job metadata
        job_metadata = llm_job.job_metadata
        job_params = llm_job.applied_job_params or llm_job.job_params

        # Skip if telemetry is disabled (no otel_context)
        if job_metadata.otel_context is None:
            log.verbose("No LLM span was started, since the job carries no OpenTelemetry context")
            return None

        if TelemetryManagerAbstract.get_instance_tracer() is None:
            log.verbose("No LLM span was started, since no tracer is available")
            return None

        if not job_metadata.unit_job_id:
            msg = "unit_job_id is required for LLM span"
            raise JobMetadataError(msg)
        if not job_metadata.pipe_code:
            msg = "pipe_code is required for LLM span"
            raise JobMetadataError(msg)

        match output_type:
            case InferenceOutputType.TEXT | InferenceOutputType.OBJECT:
                pass
            case InferenceOutputType.IMAGE | InferenceOutputType.PAGES | InferenceOutputType.AUDIO:
                msg = f"{output_type} output type is not supported for LLM span"
                raise NotImplementedError(msg)

        request_attributes: dict[str, OTelAttributeValue] = {GenAISpanAttr.REQUEST_TEMPERATURE: job_params.temperature}
        if job_params.max_tokens:
            request_attributes[GenAISpanAttr.REQUEST_MAX_TOKENS] = job_params.max_tokens
        if job_params.seed:
            request_attributes[GenAISpanAttr.REQUEST_SEED] = job_params.seed

        span = start_inference_span(
            job_metadata=job_metadata,
            operation=InferenceOperation.CHAT,
            inference_model=self.inference_model,
            request_model=self._get_request_model_name(),
            output_type=output_type,
            output_class_name=output_class_name,
            request_attributes=request_attributes,
        )

        # Capture the prompt when a destination takes it, on a span that records it: one the sampler dropped, in a run the
        # host sampled out, would discard it, and serializing the prompt is the costly part.
        capture = TelemetryManagerAbstract.get_span_content_capture()
        if span is None or not span.is_recording() or not capture.is_captured:
            return span
        messages: list[dict[str, Any]] = []
        if llm_job.llm_prompt.system_text:
            system_text_dict = {
                "role": "system",
                "content": llm_job.llm_prompt.system_text,
            }
            messages.append(system_text_dict)
        if llm_job.llm_prompt.user_text or llm_job.llm_prompt.user_images:
            content_dict: list[dict[str, Any]] = []
            if llm_job.llm_prompt.user_text:
                user_text_dict = {
                    "type": "text",
                    "text": llm_job.llm_prompt.user_text,
                }
                content_dict.append(user_text_dict)
            for prompt_image in llm_job.llm_prompt.user_images:
                image_dict = {
                    "type": "image",
                    "image": prompt_image.short_description(),
                }
                content_dict.append(image_dict)
            user_dict = {
                "role": "user",
                "content": content_dict,
            }
            messages.append(user_dict)

        messages_json = make_span_content(
            capture=capture,
            measure=lambda: count_written_characters(value=messages),
            write=lambda: OtelFactory.stringify_json(json_conent=messages),
            caller_identity=CallerIdentity.make_from_run_metadata(run_metadata=llm_job.job_metadata.run_metadata),
        )
        if messages_json is not None:
            span.set_attribute(GenAISpanAttr.PROMPT_CONTENT, messages_json)
            if TelemetryManagerAbstract.get_langfuse_enabled():
                span.set_attribute(LangfuseSpanAttr.OBSERVATION_INPUT, messages_json)

        return span

    def _end_otel_span_ok(self, *, span: Span | None, llm_job: LLMJob) -> None:
        """End the span of a call that returned, recording its usage, its attempts and the model that served it."""
        end_inference_span(
            span=span,
            error=None,
            tokens_usage=llm_job.job_report.llm_tokens_usage,
            attempt_count=self._attempt_count(llm_job=llm_job),
            response_model=self._get_response_model_name(),
        )

    @classmethod
    def _record_completion(cls, *, span: Span, llm_job: LLMJob, measure: Callable[[], int], write: Callable[[], str]) -> None:
        """Record what the model answered on a span that records it, when a destination takes it."""
        if not span.is_recording():
            return
        completion_content = make_span_content(
            capture=TelemetryManagerAbstract.get_span_content_capture(),
            measure=measure,
            write=write,
            # A distributed worker runs the call with no pipe around it, so the job says whose it is.
            caller_identity=CallerIdentity.make_from_run_metadata(run_metadata=llm_job.job_metadata.run_metadata),
        )
        if completion_content is None:
            return
        span.set_attribute(GenAISpanAttr.COMPLETION_CONTENT, completion_content)
        if TelemetryManagerAbstract.get_langfuse_enabled():
            span.set_attribute(LangfuseSpanAttr.OBSERVATION_OUTPUT, completion_content)

    def _end_otel_span_with_completion_text(self, span: Span | None, *, llm_job: LLMJob, completion_text: str) -> None:
        """End the OTel span, recording usage and status. Safe to call if span is None."""
        if span is None:
            return

        self._record_completion(span=span, llm_job=llm_job, measure=lambda: len(completion_text), write=lambda: completion_text)
        self._end_otel_span_ok(span=span, llm_job=llm_job)

    def _end_otel_span_with_completion_object(self, span: Span | None, *, llm_job: LLMJob, completion_object: BaseModel) -> None:
        """End the OTel span, recording usage and status. Safe to call if span is None."""
        if span is None:
            return

        self._record_completion(
            span=span,
            llm_job=llm_job,
            measure=lambda: count_written_characters(value=completion_object),
            write=lambda: OtelFactory.stringify_json(json_conent=completion_object.model_dump(serialize_as_any=True)),
        )
        self._end_otel_span_ok(span=span, llm_job=llm_job)

    def _end_otel_span_with_error(self, span: Span | None, *, llm_job: LLMJob, error: BaseException) -> None:
        """End the OTel span of a failed call, recording its error category and the usage its attempts spent. Safe to call if span is None."""
        end_inference_span(
            span=span,
            error=error,
            tokens_usage=llm_job.job_report.llm_tokens_usage,
            attempt_count=self._attempt_count(llm_job=llm_job),
            response_model=self._get_response_model_name(),
        )

    #########################################################
    # Job lifecycle methods
    #########################################################

    async def _before_job(
        self,
        llm_job: LLMJob,
    ):
        # Verify that the job is valid
        llm_job.validate_before_execution()

        # Verify feasibility
        self._check_can_perform_job(llm_job=llm_job)

        # Start the job lifecycle: stamps started_at and initializes the token-usage report
        llm_job.llm_job_before_start(inference_model=self.inference_model)
        llm_job.applied_job_params = self._apply_constraints(llm_job=llm_job)

    @classmethod
    def _sent_job_params(cls, *, llm_job: LLMJob) -> LLMJobParams:
        """The job params the request sends: the constrained ones `_before_job` applied, else the job's own."""
        return llm_job.applied_job_params or llm_job.job_params

    def _apply_constraints(self, llm_job: LLMJob) -> LLMJobParams | None:
        """Apply constraints from the inference model to job params, warning when a fixed temperature replaces the one asked for.

        Args:
            llm_job: The LLM job containing the original job params

        Returns:
            A copy of job_params with constraints applied, or None if no changes were needed

        """
        fixed_temperature = self.inference_model.valued_constraints.get(ValuedConstraint.FIXED_TEMPERATURE)
        requested_temperature = self._scaled_temperature(inference_model=self.inference_model, temperature=llm_job.job_params.temperature)
        if fixed_temperature is not None and requested_temperature != fixed_temperature:
            log.warning(
                "The model's fixed temperature was used in place of the requested one",
                fields={
                    "model_handle": self.inference_model.name,
                    "backend_name": self.inference_model.backend_name,
                    "sdk": self.inference_model.sdk,
                    # The model keys mean what they mean on the LLM span: the model id requested, then the id of the model serving it
                    GenAISpanAttr.REQUEST_MODEL: self._get_request_model_name(),
                    GenAISpanAttr.RESPONSE_MODEL: self._get_response_model_name(),
                    GenAISpanAttr.REQUEST_TEMPERATURE: requested_temperature,
                    "fixed_temperature": fixed_temperature,
                },
            )
        return self.constrained_job_params(inference_model=self.inference_model, job_params=llm_job.job_params)

    async def _after_text_job(
        self,
        *,
        span: Span | None,
        llm_job: LLMJob,
        result_text: str,
    ):
        # Report job
        llm_job.llm_job_after_complete()
        if self.reporting_delegate:
            self.reporting_delegate.report_inference_job(inference_job=llm_job)

        # End OTel span with success status and usage data
        self._end_otel_span_with_completion_text(span=span, llm_job=llm_job, completion_text=result_text)

    def _report_billed_failed_job(self, *, span: Span | None, llm_job: LLMJob) -> None:
        """Report the usage of a call that failed after the provider billed it, and record it on the span, which is left open.

        A text its stop check refused was billed, since every worker reads its response's token usage into the job
        before its stop check raises, and so was a structured generation whose attempts the provider answered before
        it failed or was cancelled, its re-asks run out included, since every worker records the usage its attempts
        spent however the call ends. Such a call is reported as a returned call is, once, so the run's cost report
        and its usage event count what the provider billed. The span is ended by the caller's error path, with the error. A job
        that recorded no usage, its worker having raised before reading any, has nothing to report.
        """
        tokens_usage = llm_job.job_report.llm_tokens_usage
        if tokens_usage is None or not tokens_usage.nb_tokens_by_category:
            return
        llm_job.llm_job_after_complete()
        if self.reporting_delegate:
            self.reporting_delegate.report_inference_job(inference_job=llm_job)
        record_inference_span_usage(span=span, tokens_usage=tokens_usage)

    async def _after_object_job(
        self,
        *,
        span: Span | None,
        llm_job: LLMJob,
        result_object: BaseModel,
    ):
        # Report job
        llm_job.llm_job_after_complete()
        if self.reporting_delegate:
            self.reporting_delegate.report_inference_job(inference_job=llm_job)

        # End OTel span with success status and usage data
        self._end_otel_span_with_completion_object(span=span, llm_job=llm_job, completion_object=result_object)

    def _check_completion_stop(self, *, llm_job: LLMJob, stop: AnswerStop, max_tokens: int | None, output_tokens: int | None = None) -> None:
        """Raise when the text's stop says it was cut or refused, before the worker hands the text back.

        Every worker's text generation calls it with its response's stop, after it has read the response's token usage
        into the job, so a truncation names the output tokens used (see `pipelex.cogt.llm.completion_stop`).

        Args:
            llm_job: The job whose text it is: its pipe and its token usage are named by the error.
            stop: How the response stopped.
            max_tokens: The output limit the request sent, None when it sent none.
            output_tokens: The output tokens the error names, from a worker whose provider counts apart some of those its
                limit holds. None names the output tokens of the job's usage.

        Raises:
            LLMCompletionTruncatedError: When the text was cut before the model finished it.
            LLMCompletionRefusedError: When the model refused, or a content filter stopped the text.
            LLMCompletionError: With `provider.credential_refused`, when the provider limited or disabled the account.
        """
        if output_tokens is None and (tokens_usage := llm_job.job_report.llm_tokens_usage):
            output_tokens = tokens_usage.nb_tokens_by_category.get(TokenCategory.OUTPUT)
        raise_for_completion_stop(
            outcome=stop.outcome,
            stop_reason=stop.stop_reason,
            model_handle=self.inference_model.name,
            pipe_code=llm_job.job_metadata.pipe_code,
            max_tokens=max_tokens,
            output_tokens=output_tokens,
        )

    def _check_structured_stop(self, *, llm_job: LLMJob, attempts: InstructorAttempts, max_tokens: int | None) -> None:
        """Raise when the last answer of a structured generation was cut or refused.

        A worker calls it twice. When `instructor` gave up on the generation, or found the answer incomplete on a provider
        whose stop it does not hand over, it comes before any reading of the failure:
        a refusal, or an answer cut where `instructor` does not look, reads there as an answer that fails the schema, or
        as one the parser broke on. When the generation succeeded, it comes before the worker hands the output back:
        what the model wrote before it was stopped can satisfy the schema and still be unfinished, as a text can.

        Args:
            llm_job: The job whose output it is: its pipe is named by the error.
            attempts: The generation's attempts, holding the last answer's stop and output tokens. The error names those
                tokens alone, or none when that answer reported none, since the job holds the sum of every attempt.
            max_tokens: The output limit the request sent, None when it sent none.

        Raises:
            LLMCompletionTruncatedError: When the output was cut before the model finished it.
            LLMCompletionRefusedError: When the model refused, or a content filter stopped the output.
            LLMCompletionError: With `provider.credential_refused`, when the provider limited or disabled the account.
        """
        if attempts.last_stop is None:
            return
        raise_for_completion_stop(
            outcome=attempts.last_stop.outcome,
            stop_reason=attempts.last_stop.stop_reason,
            model_handle=self.inference_model.name,
            pipe_code=llm_job.job_metadata.pipe_code,
            max_tokens=max_tokens,
            output_tokens=attempts.last_output_tokens,
            output_kind=CompletionOutputKind.STRUCTURED,
        )

    def _make_structured_generation_failure(self, *, api_name: str, schema: type[BaseModel], instructor_exc: BaseException) -> LLMCompletionError:
        """The error of a structured generation `instructor` gave up on, when no exception could be recovered from it.

        Every worker generating objects through `instructor` raises it in that case, `from` the wrapper. Its message names
        the class of the wrapper's cause (`describe_instructor_failure`), never `instructor`'s own text, which is the
        last validation error's and quotes the model's answer, the run's data. The common case, the re-asks ending on a
        refused answer, recovers that `ValidationError` and is classified from it, located by the same schema.

        Args:
            api_name: The provider's API, as the message names it, such as `Anthropic`.
            schema: The class the generation was asked for.
            instructor_exc: The `InstructorRetryException` that ended the generation.

        Returns:
            The error, `runtime.unexpected`, for the worker to raise.
        """
        reason = describe_instructor_failure(instructor_exc=instructor_exc)
        msg = (
            f"{api_name} structured generation via 'instructor' failed with model '{self.inference_model.desc}' "
            f"trying to generate schema '{schema.__name__}': {reason}"
        )
        return LLMCompletionError(
            msg,
            error_category=InferenceErrorCategory.UNKNOWN,
            user_action=UserAction(
                kind=UserActionKind.CONTACT_SUPPORT,
                detail="Structured generation failed for an unrecognized reason — retry, and report this if it persists",
            ),
        ).with_error_code(CoreCode.RUNTIME_UNEXPECTED)

    def _incomplete_output_error(
        self,
        *,
        llm_job: LLMJob,
        last_completion: Any,
        max_tokens: int | None,
        max_tokens_ceiling: MaxTokensCeiling | None = None,
        last_output_tokens: int | None = None,
    ) -> LLMCompletionTruncatedError:
        """The error for a structured output instructor found cut at its output limit, for the worker to raise.

        instructor reads the stop value of every structured answer it parses, and raises its `IncompleteOutputException`
        for one cut at the request's output limit, `length` or `max_tokens`, which its re-asks never retry. A worker
        whose structuring mode can raise it catches it and raises this instead, from it, so the structured output reads
        `model.output_truncated`, as a text cut at the same limit does, rather than an exception no one classified, and
        the error says a structured output was cut.

        Args:
            llm_job: The job whose output it was: its pipe is named by the error.
            last_completion: The cut answer instructor's exception carries, whose stop value is named.
            max_tokens: The output limit the request sent, None when it sent none.
            max_tokens_ceiling: Set by a worker that sent a lower max_tokens than it was given, to fit its call's
                timeout, so the error's next step does not ask for a higher one.
            last_output_tokens: The output tokens the cut answer reported, as the generation's attempts read them, for a
                provider whose answers instructor overwrites the usage of with the sum of every attempt's: OpenAI's and
                Anthropic's. None reads the answer's own usage.

        Returns:
            The truncation at the output limit, naming the provider's stop value as the answer carries it.
        """
        incomplete_output = read_incomplete_output(last_completion=last_completion)
        return LLMCompletionTruncatedError(
            model_handle=self.inference_model.name,
            stop_reason=incomplete_output.stop_reason or "unknown",
            truncation_limit=CompletionTruncationLimit.MAX_TOKENS,
            output_kind=CompletionOutputKind.STRUCTURED,
            pipe_code=llm_job.job_metadata.pipe_code,
            max_tokens=max_tokens,
            output_tokens=last_output_tokens if last_output_tokens is not None else incomplete_output.output_tokens,
            max_tokens_ceiling=max_tokens_ceiling,
        )

    def _check_can_perform_job(self, llm_job: LLMJob):
        # This can be overridden by subclasses for specific checks
        self._check_vision_support(llm_job=llm_job)
        self._check_document_support(llm_job=llm_job)

    def _check_vision_support(self, llm_job: LLMJob):
        if llm_job.llm_prompt.user_images:
            if not self.inference_model.is_vision_supported:
                msg = f"LLM Engine '{self.inference_model.tag}' does not support vision."
                raise LLMCapabilityError(msg).with_params(capability="images")

            nb_images = len(llm_job.llm_prompt.user_images)
            max_prompt_images = self.inference_model.max_prompt_images or 5000
            if nb_images > max_prompt_images:
                msg = f"LLM Engine '{self.inference_model.tag}' does not accept that many images: {nb_images}."
                raise (
                    LLMCapabilityError(msg)
                    .with_error_code(CoreCode.MODEL_CONTEXT_EXCEEDED)
                    .with_params(limit=ModelContextExceededLimit.PROMPT_IMAGES, count=nb_images, max=max_prompt_images)
                )

            check_prompt_images_are_images(model_name=self.inference_model.name, prompt_images=llm_job.llm_prompt.user_images)

    def _check_document_support(self, llm_job: LLMJob):
        if not llm_job.llm_prompt.user_documents:
            return

        if not self.inference_model.is_document_supported:
            msg = f"LLM Engine '{self.inference_model.tag}' does not support documents."
            raise LLMCapabilityError(msg).with_params(capability="documents")

        check_prompt_documents_are_read(
            model_name=self.inference_model.name,
            supported_document_types=self.inference_model.supported_document_types,
            prompt_documents=llm_job.llm_prompt.user_documents,
        )

    async def gen_text(
        self,
        llm_job: LLMJob,
    ) -> str:
        # metadata
        llm_job.job_metadata.unit_job_id = UnitJobId.LLM_GEN_TEXT

        # The call ends with its summary event whichever way it ends, a refusal by the checks of `_before_job` included
        with self._call_summary(llm_job=llm_job) as call_summary:
            await self._before_job(llm_job=llm_job)

            # Start OTel span after _before_job (which may set model info)
            span = self._start_otel_span_llm(llm_job=llm_job, output_type=InferenceOutputType.TEXT)

            # The span is the Pipelex span active here until it ends, whichever way it ends, so a log line
            # during the call, a provider SDK's included, names it under `pipelex.*`; OpenTelemetry's current
            # context is left alone, and it is what the line's standard trace fields name, unless the operator
            # turned `join_host_trace` on, which makes the span current so the provider SDK's spans nest under it. The summary event
            # is logged at the end of this block, as the span closes: the span has ended by then, on success in
            # the job's after-step and on failure in the `finally` below, but it is still the active Pipelex span,
            # so the event carries its ids.
            with pipelex_span_active(span=span, make_current=TelemetryManagerAbstract.is_join_host_trace_enabled()), call_summary.ends_here():
                try:
                    self.check_request(inference_model=self.inference_model, job_params=self._sent_job_params(llm_job=llm_job), is_structured=False)
                    try:
                        # The prompt's images and documents the call loads share one budget
                        with scoped_prompt_media_budget():
                            text_result = await self._gen_text(llm_job=llm_job)
                    except (LLMCompletionTruncatedError, LLMCompletionRefusedError):
                        # The stop check refused a text the provider answered and billed: its usage is reported all the same
                        self._report_billed_failed_job(span=span, llm_job=llm_job)
                        raise
                    await self._after_text_job(span=span, llm_job=llm_job, result_text=text_result)
                    return text_result
                except CogtError as exc:
                    exc.fill_model_and_provider(model_handle=self.inference_model.name, backend_name=self._get_provider_name())
                    raise
                finally:
                    # `_gen_text` / `_after_text_job` raised before the span was ended — close it with the
                    # in-flight error (a CogtError, or any unexpected failure) so no span leaks and the
                    # failure stays in telemetry. On success `_after_text_job` already ended the span.
                    pending_error = sys.exc_info()[1]
                    if pending_error is not None and span is not None and span.is_recording():
                        self._end_otel_span_with_error(span=span, llm_job=llm_job, error=pending_error)

    @abstractmethod
    async def _gen_text(
        self,
        llm_job: LLMJob,
    ) -> str:
        pass

    async def gen_object(
        self,
        llm_job: LLMJob,
        *,
        schema: type[BaseModelTypeVar],
    ) -> BaseModelTypeVar:
        # metadata
        llm_job.job_metadata.unit_job_id = UnitJobId.LLM_GEN_OBJECT

        # The call ends with its summary event whichever way it ends, a refusal by the checks of `_before_job` included
        with self._call_summary(llm_job=llm_job) as call_summary:
            await self._before_job(llm_job=llm_job)

            # Start OTel span after _before_job (which may set model info)
            span = self._start_otel_span_llm(llm_job=llm_job, output_type=InferenceOutputType.OBJECT, output_class_name=schema.__name__)

            # The span is the Pipelex span active here until it ends, whichever way it ends, so a log line
            # during the call, a provider SDK's included, names it under `pipelex.*`; OpenTelemetry's current
            # context is left alone, and it is what the line's standard trace fields name, unless the operator
            # turned `join_host_trace` on, which makes the span current so the provider SDK's spans nest under it. The summary event
            # is logged at the end of this block, as the span closes: the span has ended by then, on success in
            # the job's after-step and on failure in the `finally` below, but it is still the active Pipelex span,
            # so the event carries its ids.
            with pipelex_span_active(span=span, make_current=TelemetryManagerAbstract.is_join_host_trace_enabled()), call_summary.ends_here():
                try:
                    self.check_request(inference_model=self.inference_model, job_params=self._sent_job_params(llm_job=llm_job), is_structured=True)
                    is_answered = False
                    try:
                        # The prompt's images and documents the call loads share one budget
                        with scoped_prompt_media_budget():
                            object_result = await self._gen_object(llm_job=llm_job, schema=schema)
                        is_answered = True
                    finally:
                        if not is_answered:
                            # The attempts the provider answered before the call failed or was cancelled were billed, a
                            # spent re-ask budget's included: their usage is reported all the same
                            self._report_billed_failed_job(span=span, llm_job=llm_job)

                    # Cleanup result
                    if hasattr(object_result, "_raw_response"):
                        delattr(object_result, "_raw_response")  # ruff: ignore[del-attr-with-constant] - not a declared model field, so `del obj._attr` cannot type-check

                    await self._after_object_job(span=span, llm_job=llm_job, result_object=object_result)
                    return object_result
                except CogtError as exc:
                    # The workers render an answer its class refused as a failure of the provider. One refused because the
                    # work policy refused to search a text it holds is the policy's own refusal, whose words are for the caller.
                    work_refusal = work_refusal_under(exc=exc)
                    if work_refusal is not None:
                        raise work_refusal from None
                    exc.fill_model_and_provider(model_handle=self.inference_model.name, backend_name=self._get_provider_name())
                    raise
                finally:
                    # `_gen_object` / `_after_object_job` raised before the span was ended — close it with
                    # the in-flight error (a CogtError, or any unexpected failure) so no span leaks and the
                    # failure stays in telemetry. On success `_after_object_job` already ended the span.
                    pending_error = sys.exc_info()[1]
                    if pending_error is not None and span is not None and span.is_recording():
                        self._end_otel_span_with_error(span=span, llm_job=llm_job, error=pending_error)

    @abstractmethod
    async def _gen_object(
        self,
        llm_job: LLMJob,
        *,
        schema: type[BaseModelTypeVar],
    ) -> BaseModelTypeVar:
        pass
