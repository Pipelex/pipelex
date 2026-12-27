from typing import TYPE_CHECKING, Any

import openai
from mthds.protocol.problem.registry import CoreCode
from openai import (
    NOT_GIVEN,
    omit,
)
from openai.types.chat import ChatCompletionReasoningEffort
from typing_extensions import override

from pipelex.cogt.exceptions import InferenceErrorCategory, LLMCapabilityError, LLMCompletionError, SdkTypeError
from pipelex.cogt.inference.error_classification import (
    UserAction,
    UserActionKind,
    extract_openai_metadata,
    extract_underlying_sdk_exception,
)
from pipelex.cogt.inference.error_classify import InferenceErrorFamily, classify_inference_error
from pipelex.cogt.inference.error_render import render_inference_error
from pipelex.cogt.llm.completion_stop import (
    REFUSAL_STOP_REASON,
    AnswerStop,
    CompletionStopOutcome,
    read_answer_stop,
    read_first_choice,
)
from pipelex.cogt.llm.instructor_attempts import InstructorAttempts
from pipelex.cogt.llm.instructor_retry import make_instructor_schema_retrying
from pipelex.cogt.llm.llm_job import LLMJob
from pipelex.cogt.llm.llm_job_components import LLMJobParams
from pipelex.cogt.llm.llm_utils import dump_error, dump_kwargs, dump_response_from_structured_gen
from pipelex.cogt.llm.llm_worker_abstract import LLMWorkerAbstract
from pipelex.cogt.llm.provider_schema_name import provider_schema_class, restore_schema_class_name, strictly_validated_class
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.usage.token_category import NbTokensByCategoryDict
from pipelex.config import get_config
from pipelex.providers.openai.openai_completions_factory import OpenAICompletionsFactory
from pipelex.providers.openai.openai_strict_schema import openai_strict_schema_class
from pipelex.reporting.reporting_protocol import ReportingProtocol
from pipelex.system.telemetry.otel_constants import InferenceOutputType
from pipelex.tools.typing.pydantic_utils import BaseModelTypeVar

if TYPE_CHECKING:
    from openai.types.chat import ChatCompletionMessage


# The OpenAI SDK's own errors, a call the API refused or that failed in transport: caught as they are,
# and told apart from a failure to parse the model's answer when one of them ends instructor's loop.
_SDK_ERRORS = (openai.APIStatusError, openai.APIConnectionError)


class OpenAICompletionsLLMWorker(LLMWorkerAbstract):
    def __init__(
        self,
        openai_completions_factory: OpenAICompletionsFactory,
        sdk_instance: Any,
        inference_model: InferenceModelSpec,
        reporting_delegate: ReportingProtocol | None = None,
    ):
        LLMWorkerAbstract.__init__(
            self,
            inference_model=inference_model,
            reporting_delegate=reporting_delegate,
        )

        if not isinstance(sdk_instance, openai.AsyncOpenAI):
            msg = f"Provided LLM sdk_instance for {self.__class__.__name__} is not of type openai.AsyncOpenAI: it's a '{type(sdk_instance)}'"
            raise SdkTypeError(msg)

        self.openai_client_for_text: openai.AsyncOpenAI = sdk_instance
        self.openai_completions_factory = openai_completions_factory
        from instructor import from_openai  # ruff: ignore[import-outside-top-level]

        if instructor_mode := self.inference_model.get_instructor_mode():
            self.instructor_for_objects = from_openai(client=sdk_instance, mode=instructor_mode)
        else:
            self.instructor_for_objects = from_openai(client=sdk_instance)

        instructor_config = get_config().inference.llm.instructor
        if instructor_config.is_dump_kwargs_enabled:
            self.instructor_for_objects.on(hook_name="completion:kwargs", handler=dump_kwargs)
        if instructor_config.is_dump_response_enabled:
            self.instructor_for_objects.on(hook_name="completion:response", handler=dump_response_from_structured_gen)
        if instructor_config.is_dump_error_enabled:
            self.instructor_for_objects.on(hook_name="completion:error", handler=dump_error)

    #########################################################
    @override
    def setup(self):
        pass

    @override
    def teardown(self):
        pass

    #########################################################
    # Reasoning helpers
    #########################################################

    @classmethod
    @override
    def check_request(cls, *, inference_model: InferenceModelSpec, job_params: LLMJobParams, is_structured: bool) -> None:
        """Refuse a reasoning setting the Chat Completions API cannot carry for the model, on text and structured outputs alike.

        A `reasoning_levels` declaration naming a level OpenAI has no reasoning effort for is refused whatever the setting.
        """
        get_config().inference.llm.openai.check_reasoning_levels(inference_model=inference_model)
        cls._resolve_reasoning_effort(inference_model=inference_model, job_params=job_params)

    @classmethod
    def _resolve_reasoning_effort(cls, *, inference_model: InferenceModelSpec, job_params: LLMJobParams) -> ChatCompletionReasoningEffort | None:
        """Resolve reasoning parameters to an OpenAI Chat Completions reasoning_effort value.

        Args:
            inference_model: The spec of the model the request goes to.
            job_params: The LLM job parameters containing reasoning_effort/reasoning_budget.

        Returns:
            The OpenAI reasoning_effort string, or None if reasoning is not requested.

        """
        thinking_mode = inference_model.thinking_mode

        if job_params.reasoning_effort is not None:
            effort = job_params.reasoning_effort
            match thinking_mode:
                case ThinkingMode.MANUAL:
                    return get_config().inference.llm.openai.get_reasoning_level(effort=effort, inference_model=inference_model)
                case ThinkingMode.ADAPTIVE:
                    msg = f"Model '{inference_model.desc}' has thinking_mode=adaptive which is not supported by the OpenAI Chat Completions API"
                    raise LLMCapabilityError(msg).with_params(capability="adaptive reasoning through this provider's API")
                case ThinkingMode.NONE:
                    msg = f"Model '{inference_model.desc}' does not support reasoning (thinking_mode=none)"
                    raise LLMCapabilityError(msg).with_params(capability="reasoning")

        if job_params.reasoning_budget is not None:
            match thinking_mode:
                case ThinkingMode.MANUAL:
                    msg = f"Model '{inference_model.desc}' does not support reasoning_budget; OpenAI uses reasoning_effort instead"
                    raise LLMCapabilityError(msg).with_params(capability="a reasoning budget")
                case ThinkingMode.ADAPTIVE:
                    msg = f"Model '{inference_model.desc}' has thinking_mode=adaptive which is not supported by the OpenAI Chat Completions API"
                    raise LLMCapabilityError(msg).with_params(capability="adaptive reasoning through this provider's API")
                case ThinkingMode.NONE:
                    msg = f"Model '{inference_model.desc}' does not support reasoning (thinking_mode=none)"
                    raise LLMCapabilityError(msg).with_params(capability="reasoning")

        return None

    @override
    async def _gen_text(
        self,
        llm_job: LLMJob,
    ) -> str:
        job_params = llm_job.applied_job_params or llm_job.job_params
        messages = await self.openai_completions_factory.make_simple_messages(llm_job=llm_job)

        openai_reasoning_effort = self._resolve_reasoning_effort(inference_model=self.inference_model, job_params=job_params)
        self._log_reasoning_sent(api_name="OpenAI Chat Completions", settings={"reasoning_effort": openai_reasoning_effort})

        try:
            extra_headers, extra_body = self.openai_completions_factory.make_extras(
                inference_model=self.inference_model, inference_job=llm_job, output_desc=InferenceOutputType.TEXT
            )
            response = await self.openai_client_for_text.chat.completions.create(
                model=self.inference_model.model_id,
                temperature=omit if (openai_reasoning_effort is not None or not self.inference_model.accepts_temperature) else job_params.temperature,
                max_tokens=job_params.max_tokens or omit,
                seed=job_params.seed,
                messages=messages,
                reasoning_effort=openai_reasoning_effort if openai_reasoning_effort is not None else omit,
                extra_headers=extra_headers,
                extra_body=extra_body,
            )
        except _SDK_ERRORS as sdk_exc:
            metadata = extract_openai_metadata(sdk_exc)
            classification = classify_inference_error(metadata, family=InferenceErrorFamily.LLM)
            raise render_inference_error(
                metadata=metadata,
                classification=classification,
                family=InferenceErrorFamily.LLM,
                model_desc=self.inference_model.desc,
                model_handle=self.inference_model.name,
            ) from sdk_exc

        if not response.choices:
            msg = f"OpenAI chat completion response choices are empty with model: {self.inference_model.desc}"
            raise LLMCompletionError(
                msg,
                error_category=InferenceErrorCategory.CONTENT,
                provider_metadata=None,
                user_action=UserAction(
                    kind=UserActionKind.CHANGE_INPUT,
                    detail="OpenAI returned no completion choices — try rephrasing the prompt or using a different model",
                ),
            ).with_error_code(CoreCode.PROVIDER_RESPONSE_INVALID)

        if (llm_tokens_usage := llm_job.job_report.llm_tokens_usage) and (usage := response.usage):
            llm_tokens_usage.nb_tokens_by_category = self.openai_completions_factory.make_nb_tokens_by_category(usage=usage)

        # The finish reason is read in every vocabulary: a gateway in non-strict mode passes each provider's own
        # value through this shape, Claude's `max_tokens` and `refusal` or Bedrock's `content_filtered` among them.
        self._check_completion_stop(llm_job=llm_job, stop=self._read_answer_stop(response=response), max_tokens=job_params.max_tokens)

        openai_message: ChatCompletionMessage = response.choices[0].message
        response_text = openai_message.content
        if response_text is None:
            # The response is the model's answer, the run's data: the message names the model and the finish reason alone.
            msg = f"OpenAI response message content is None (finish reason: {response.choices[0].finish_reason})\nmodel: {self.inference_model.desc}"
            raise LLMCompletionError(
                msg,
                error_category=InferenceErrorCategory.CONTENT,
                provider_metadata=None,
                user_action=UserAction(
                    kind=UserActionKind.CHANGE_INPUT,
                    detail="OpenAI returned a response with no content — try rephrasing the prompt or using a different model",
                ),
            ).with_error_code(CoreCode.PROVIDER_RESPONSE_INVALID)

        return response_text

    def _read_answer_nb_tokens(self, *, response: Any) -> NbTokensByCategoryDict | None:
        """The tokens one answer of a structured generation reports, for the generation's attempts to sum."""
        if usage := getattr(response, "usage", None):
            return self.openai_completions_factory.make_nb_tokens_by_category(usage=usage)
        return None

    def _read_answer_stop(self, *, response: Any) -> AnswerStop:
        """How one answer stopped, a text's or a structured generation's.

        The model's own refusal comes in the message's `refusal` field, beside a normal finish reason. It is read first,
        so that it wins over a cut too: a higher max_tokens does not lift a refusal.
        """
        first_choice = read_first_choice(response=response)
        refusal = getattr(getattr(first_choice, "message", None), "refusal", None)
        if isinstance(refusal, str) and refusal:
            return AnswerStop(outcome=CompletionStopOutcome.REFUSED, stop_reason=REFUSAL_STOP_REASON)
        return read_answer_stop(stop_reason=getattr(first_choice, "finish_reason", None), model_handle=self.inference_model.name)

    @override
    async def _gen_object(
        self,
        llm_job: LLMJob,
        *,
        schema: type[BaseModelTypeVar],
    ) -> BaseModelTypeVar:
        job_params = llm_job.applied_job_params or llm_job.job_params
        openai_reasoning_effort = self._resolve_reasoning_effort(inference_model=self.inference_model, job_params=job_params)
        self._log_reasoning_sent(api_name="OpenAI Chat Completions", settings={"reasoning_effort": openai_reasoning_effort})
        messages = await self.openai_completions_factory.make_simple_messages(llm_job=llm_job)
        # Deferred import: avoid pulling heavy SDK at module-load time
        from instructor import Mode as InstructorMode  # ruff: ignore[import-outside-top-level]
        from instructor.core import IncompleteOutputException, InstructorRetryException  # ruff: ignore[import-outside-top-level]

        extra_headers, extra_body = self.openai_completions_factory.make_extras(
            inference_model=self.inference_model, inference_job=llm_job, output_desc=schema.__name__
        )
        attempts = InstructorAttempts(read_nb_tokens=self._read_answer_nb_tokens, read_stop=self._read_answer_stop)
        # instructor's JSON_SCHEMA mode sends the schema as the response format, strict unless told otherwise, and
        # a strict schema takes no mapping field, such as a `dict[str, str]`. So `strict=False` asks for one that is not strict.
        # instructor passes it on to pydantic too, which would then read `"2"` as an integer: the class handed over keeps the
        # validation strict. It also writes its schema without the keywords a provider behind this worker may refuse there,
        # such as a `Decimal`'s pattern. The tool and JSON modes are left as they are.
        sent_schema = schema
        strictness: dict[str, Any] = {}
        if self.instructor_for_objects.mode == InstructorMode.JSON_SCHEMA:
            sent_schema = strictly_validated_class(schema=openai_strict_schema_class(schema=schema))
            strictness = {"strict": False}
        sent_schema = provider_schema_class(schema=sent_schema)
        # instructor types the object it returns as Any
        result_object: BaseModelTypeVar
        try:
            result_object, completion = await self.instructor_for_objects.chat.completions.create_with_completion(
                model=self.inference_model.model_id,
                temperature=omit if (openai_reasoning_effort is not None or not self.inference_model.accepts_temperature) else job_params.temperature,
                max_tokens=job_params.max_tokens or NOT_GIVEN,
                seed=job_params.seed,
                messages=messages,
                reasoning_effort=openai_reasoning_effort if openai_reasoning_effort is not None else omit,
                response_model=sent_schema,
                **strictness,
                # instructor's retry is confined to schema re-ask: this validation-only AsyncRetrying
                # re-asks on a malformed/invalid output but never retries a transport error, which ends the
                # loop and comes out wrapped, for the except clause below to unwrap — transport retry is the
                # SDK client floor (Tier 1) alone. An answer that was refused or cut is not re-asked: the same request
                # ends the same way.
                max_retries=make_instructor_schema_retrying(
                    max_attempts=llm_job.job_config.schema_reask_max_attempts, may_reask=lambda: attempts.may_reask
                ),
                # Counts each request and reads the usage of each answer, so the re-asks' spend is summed whichever way the call ends
                hooks=attempts.make_hooks(),
                extra_headers=extra_headers,
                extra_body=extra_body,
            )
        except InstructorRetryException as instructor_exc:
            # A refused or cut answer reads to instructor as one failing the schema, or breaks its parser: its stop says what it is
            self._check_structured_stop(llm_job=llm_job, attempts=attempts, max_tokens=job_params.max_tokens)
            # instructor wraps SDK exceptions during retries; recover the underlying
            # one so transient/capacity/auth errors aren't all flattened to UNKNOWN.
            underlying_exc = extract_underlying_sdk_exception(instructor_exc=instructor_exc)
            if underlying_exc is not None:
                metadata = extract_openai_metadata(underlying_exc, validated_type=schema, sdk_error_types=_SDK_ERRORS)
                classification = classify_inference_error(metadata, family=InferenceErrorFamily.LLM)
                raise render_inference_error(
                    metadata=metadata,
                    classification=classification,
                    family=InferenceErrorFamily.LLM,
                    model_desc=self.inference_model.desc,
                    model_handle=self.inference_model.name,
                ) from instructor_exc
            raise self._make_structured_generation_failure(api_name="OpenAI", schema=schema, instructor_exc=instructor_exc) from instructor_exc
        except IncompleteOutputException as incomplete_exc:
            # instructor found the answer's first choice finished on `length`, which a refusal the model stated wins over
            if attempts.last_stop and attempts.last_stop.outcome.is_refused:
                self._check_structured_stop(llm_job=llm_job, attempts=attempts, max_tokens=job_params.max_tokens)
            raise self._incomplete_output_error(
                llm_job=llm_job,
                last_completion=incomplete_exc.last_completion,
                last_output_tokens=attempts.last_output_tokens,
                max_tokens=job_params.max_tokens,
            ) from incomplete_exc
        except _SDK_ERRORS as sdk_exc:
            metadata = extract_openai_metadata(sdk_exc)
            classification = classify_inference_error(metadata, family=InferenceErrorFamily.LLM)
            raise render_inference_error(
                metadata=metadata,
                classification=classification,
                family=InferenceErrorFamily.LLM,
                model_desc=self.inference_model.desc,
                model_handle=self.inference_model.name,
            ) from sdk_exc
        finally:
            # Whichever way the call ended, a generation whose re-asks ran out included, its report holds what its attempts spent
            attempts.record_into(llm_job=llm_job)

        # The hooks summed the usage of every answer; the last answer's own is read only when they saw none
        if not attempts.has_usage and (llm_tokens_usage := llm_job.job_report.llm_tokens_usage) and (usage := completion.usage):
            llm_tokens_usage.nb_tokens_by_category = self.openai_completions_factory.make_nb_tokens_by_category(usage=usage)

        # What the model wrote before it was stopped can satisfy the schema and still be unfinished, as a text can
        self._check_structured_stop(llm_job=llm_job, attempts=attempts, max_tokens=job_params.max_tokens)

        return restore_schema_class_name(answer=result_object, schema=schema)
