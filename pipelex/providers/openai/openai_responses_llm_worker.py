from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import openai
from mthds.protocol.problem.registry import CoreCode
from openai import (
    NOT_GIVEN,
    omit,
)
from openai.types.shared_params import Reasoning
from typing_extensions import override

from pipelex.cogt.exceptions import (
    InferenceErrorCategory,
    LLMCapabilityError,
    LLMCompletionError,
    SdkTypeError,
)
from pipelex.cogt.inference.error_classification import (
    UserAction,
    UserActionKind,
    extract_openai_metadata,
    extract_underlying_sdk_exception,
)
from pipelex.cogt.inference.error_classify import InferenceErrorFamily, classify_inference_error
from pipelex.cogt.inference.error_render import render_inference_error
from pipelex.cogt.llm.completion_stop import REFUSAL_STOP_REASON, AnswerStop, CompletionStopOutcome, classify_responses_stop
from pipelex.cogt.llm.instructor_attempts import InstructorAttempts
from pipelex.cogt.llm.instructor_retry import make_instructor_schema_retrying
from pipelex.cogt.llm.llm_utils import dump_error, dump_kwargs, dump_response_from_structured_gen
from pipelex.cogt.llm.llm_worker_abstract import LLMWorkerAbstract
from pipelex.cogt.llm.provider_schema_name import provider_schema_class, restore_schema_class_name
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.config import get_config
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.providers.openai.openai_strict_schema import openai_strict_schema_class
from pipelex.system.telemetry.otel_constants import InferenceOutputType

if TYPE_CHECKING:
    from instructor import AsyncInstructor
    from instructor import Mode as InstructorMode
    from instructor.core.client import AsyncResponse
    from openai.types.chat import ChatCompletionMessageParam

    from pipelex.cogt.llm.llm_job import LLMJob
    from pipelex.cogt.llm.llm_job_components import LLMJobParams
    from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
    from pipelex.cogt.usage.token_category import NbTokensByCategoryDict
    from pipelex.providers.openai.openai_responses_factory import OpenAIResponsesFactory
    from pipelex.reporting.reporting_protocol import ReportingProtocol
    from pipelex.tools.typing.pydantic_utils import BaseModelTypeVar


# The OpenAI SDK's own errors, a call the API refused or that failed in transport: caught as they are,
# and told apart from a failure to parse the model's answer when one of them ends instructor's loop.
_SDK_ERRORS = (openai.APIStatusError, openai.APIConnectionError)


def _relax_text_format(*_: Any, **request_kwargs: Any) -> None:
    """Make the `text.format` of a request about to be sent not strict, in place.

    An instructor `completion:kwargs` handler: the `text` it is given is the very one instructor sends.
    """
    text_config = request_kwargs.get("text")
    if isinstance(text_config, dict):
        text_format = cast("dict[str, Any]", text_config).get("format")
        if isinstance(text_format, dict):
            text_format["strict"] = False


def make_responses_instructor(*, sdk_client: openai.AsyncOpenAI, mode: InstructorMode | None) -> AsyncInstructor:
    """The instructor client of the Responses worker, whose requests hold a `text.format` that is not strict.

    instructor's RESPONSES_TOOLS mode sends the output schema twice: in the function tool it forces the model to call, and
    in `text.format`, always strict, with no option to change it. OpenAI refuses a strict `text.format` for most classes
    holding a mapping, such as a `dict[str, str]`, and with it the whole request. The answer comes through the tool, which
    is sent with no `strict` of its own: OpenAI makes it strict when the schema allows it, whatever `text.format` says. So
    a class with no mapping is still generated under a strict schema.

    The second copy is billed as input tokens and still kept: without it, some models give a value to an optional field
    the document leaves empty, instead of null (`docs/features/llm-integration.md`).

    Args:
        sdk_client: The OpenAI client the requests go through.
        mode: The instructor mode of the model's structure method, or None for instructor's default.
    """
    from instructor import from_openai  # ruff: ignore[import-outside-top-level]

    instructor_client = from_openai(client=sdk_client, mode=mode) if mode else from_openai(client=sdk_client)
    instructor_client.on(hook_name="completion:kwargs", handler=_relax_text_format)
    return instructor_client


class OpenAIResponsesLLMWorker(LLMWorkerAbstract):
    def __init__(
        self,
        openai_responses_factory: OpenAIResponsesFactory,
        sdk_instance: Any,
        inference_model: InferenceModelSpec,
        reporting_delegate: ReportingProtocol | None = None,
    ):
        super().__init__(inference_model=inference_model, reporting_delegate=reporting_delegate)

        if not isinstance(sdk_instance, openai.AsyncOpenAI):
            msg = f"Provided LLM sdk_instance for {self.__class__.__name__} is not of type openai.AsyncOpenAI: it's a '{type(sdk_instance)}'"
            raise SdkTypeError(msg)

        self.openai_client_for_responses: openai.AsyncOpenAI = sdk_instance
        self.openai_responses_factory = openai_responses_factory
        # The dump handlers are registered after the client is made, so they show the request as it is sent
        self.instructor_for_objects = make_responses_instructor(sdk_client=sdk_instance, mode=self.inference_model.get_instructor_mode())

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
        """Refuse a reasoning setting the Responses API cannot carry for the model, on text and structured outputs alike.

        A `reasoning_levels` declaration naming a level OpenAI has no reasoning effort for is refused whatever the setting.
        """
        get_config().inference.llm.openai.check_reasoning_levels(inference_model=inference_model)
        cls._resolve_reasoning(inference_model=inference_model, job_params=job_params)

    @classmethod
    def _resolve_reasoning(cls, *, inference_model: InferenceModelSpec, job_params: LLMJobParams) -> Reasoning | None:
        """Resolve reasoning parameters to an OpenAI Responses API reasoning dict.

        Args:
            inference_model: The spec of the model the request goes to.
            job_params: The LLM job parameters containing reasoning_effort/reasoning_budget.

        Returns:
            A Reasoning dict for the OpenAI Responses API, or None if reasoning is not requested.

        """
        thinking_mode = inference_model.thinking_mode

        if job_params.reasoning_effort is not None:
            effort = job_params.reasoning_effort
            match thinking_mode:
                case ThinkingMode.MANUAL:
                    openai_effort = get_config().inference.llm.openai.get_reasoning_level(effort=effort, inference_model=inference_model)
                    if openai_effort is None:
                        return None
                    return Reasoning(effort=openai_effort)
                case ThinkingMode.ADAPTIVE:
                    msg = f"Model '{inference_model.desc}' has thinking_mode=adaptive which is not supported by the OpenAI Responses API"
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
                    msg = f"Model '{inference_model.desc}' has thinking_mode=adaptive which is not supported by the OpenAI Responses API"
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
        input_items = await self.openai_responses_factory.make_input_items(llm_job=llm_job)

        openai_reasoning = self._resolve_reasoning(inference_model=self.inference_model, job_params=job_params)
        self._log_reasoning_sent(api_name="OpenAI Responses", settings={"reasoning": openai_reasoning})

        try:
            extra_headers, extra_body = self.openai_responses_factory.make_extras(
                inference_model=self.inference_model, inference_job=llm_job, output_desc=InferenceOutputType.TEXT
            )
            response = await self.openai_client_for_responses.responses.create(
                model=self.inference_model.model_id,
                instructions=llm_job.llm_prompt.system_text,
                temperature=omit if (openai_reasoning is not None or not self.inference_model.accepts_temperature) else job_params.temperature,
                max_output_tokens=job_params.max_tokens or omit,
                input=input_items,
                reasoning=openai_reasoning if openai_reasoning is not None else omit,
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

        if (llm_tokens_usage := llm_job.job_report.llm_tokens_usage) and response.usage:
            llm_tokens_usage.nb_tokens_by_category = self.openai_responses_factory.make_nb_tokens_by_category(usage=response.usage)

        self._check_completion_stop(llm_job=llm_job, stop=self._read_answer_stop(response=response), max_tokens=job_params.max_tokens)

        if not response.output_text:
            # The response is the model's answer, the run's data: the message names the model and the status alone.
            msg = f"OpenAI Responses message content is empty (status: {response.status})\nmodel: {self.inference_model.desc}"
            raise LLMCompletionError(
                msg,
                error_category=InferenceErrorCategory.CONTENT,
                provider_metadata=None,
                user_action=UserAction(
                    kind=UserActionKind.CHANGE_INPUT,
                    detail="OpenAI Responses API returned no text — try rephrasing the prompt or using a different model",
                ),
            ).with_error_code(CoreCode.PROVIDER_RESPONSE_INVALID)

        return response.output_text

    def _read_answer_nb_tokens(self, *, response: Any) -> NbTokensByCategoryDict | None:
        """The tokens one answer of a structured generation reports, for the generation's attempts to sum."""
        if usage := getattr(response, "usage", None):
            return self.openai_responses_factory.make_nb_tokens_by_category(usage=usage)
        return None

    def _read_answer_stop(self, *, response: Any) -> AnswerStop:
        """How one answer stopped, a text's or a structured generation's.

        The model's own refusal comes as a `refusal` content part of a message, in an answer that completed. It is read
        first, so that it wins over a cut too: a higher max_tokens does not lift a refusal. An answer cut at its output
        limit or stopped by a filter has the `incomplete` status, its reason in its details. The SDK does not validate
        what it parses, so a member of another type than its own is read as missing.
        """
        for output_item in self._read_list(source=response, attribute="output"):
            content_parts = self._read_list(source=output_item, attribute="content")
            if any(getattr(content_part, "type", None) == "refusal" for content_part in content_parts):
                return AnswerStop(outcome=CompletionStopOutcome.REFUSED, stop_reason=REFUSAL_STOP_REASON)
        status = self._read_string(source=response, attribute="status")
        incomplete_reason = self._read_string(source=getattr(response, "incomplete_details", None), attribute="reason")
        outcome = classify_responses_stop(status=status, incomplete_reason=incomplete_reason, model_handle=self.inference_model.name)
        return AnswerStop(outcome=outcome, stop_reason=incomplete_reason or status or "")

    @classmethod
    def _read_list(cls, *, source: Any, attribute: str) -> list[Any]:
        value: Any = getattr(source, attribute, None)
        return cast("list[Any]", value) if isinstance(value, list) else []

    @classmethod
    def _read_string(cls, *, source: Any, attribute: str) -> str | None:
        value: Any = getattr(source, attribute, None)
        return value if isinstance(value, str) else None

    @override
    async def _gen_object(
        self,
        llm_job: LLMJob,
        *,
        schema: type[BaseModelTypeVar],
    ) -> BaseModelTypeVar:
        job_params = llm_job.applied_job_params or llm_job.job_params
        openai_reasoning = self._resolve_reasoning(inference_model=self.inference_model, job_params=job_params)
        self._log_reasoning_sent(api_name="OpenAI Responses", settings={"reasoning": openai_reasoning})
        from instructor.core import IncompleteOutputException, InstructorRetryException  # ruff: ignore[import-outside-top-level]

        if not hasattr(self.instructor_for_objects, "responses"):
            msg = "Instructor client is not configured for the Responses API. Set a responses-capable structure_method for this model."
            raise LLMCompletionError(
                msg,
                error_category=InferenceErrorCategory.CONFIGURATION,
                provider_metadata=None,
                user_action=UserAction(
                    kind=UserActionKind.CHANGE_MODEL,
                    detail=(
                        "The model's structure_method is not configured for the Responses API"
                        " — set a responses-capable structure_method or switch to a model that supports it"
                    ),
                ),
            ).with_error_code(PipelexErrorCode.CONFIG_INVALID)
        extra_headers, extra_body = self.openai_responses_factory.make_extras(
            inference_model=self.inference_model, inference_job=llm_job, output_desc=schema.__name__
        )
        input_items = await self.openai_responses_factory.make_input_items(llm_job=llm_job)
        # An async instructor sets `responses` to an AsyncResponse. Pyright reads that from AsyncInstructor,
        # but mypy takes the attribute's type from the sync base class, where it is the sync Response, whose
        # `max_retries` refuses the AsyncRetrying below; the cast is for mypy alone
        responses_helper = cast("AsyncResponse", self.instructor_for_objects.responses)  # pyright: ignore[reportUnnecessaryCast]
        attempts = InstructorAttempts(read_nb_tokens=self._read_answer_nb_tokens, read_stop=self._read_answer_stop)
        # OpenAI makes the function tool strict only when it takes every keyword of its schema, and drops the strictness
        # without a word for one it does not, such as the `uri` format or a `Decimal`'s pattern: the class handed over
        # writes its schema without them, while its validators still check the value written.
        sent_schema = provider_schema_class(schema=openai_strict_schema_class(schema=schema))
        try:
            result_object, completion = await responses_helper.create_with_completion(
                input=cast("list[ChatCompletionMessageParam]", input_items),
                response_model=sent_schema,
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
                model=self.inference_model.model_id,
                instructions=llm_job.llm_prompt.system_text,
                temperature=omit if (openai_reasoning is not None or not self.inference_model.accepts_temperature) else job_params.temperature,
                max_output_tokens=job_params.max_tokens or NOT_GIVEN,
                reasoning=openai_reasoning if openai_reasoning is not None else omit,
                extra_headers=extra_headers,
                extra_body=extra_body,
            )
        except InstructorRetryException as instructor_exc:
            # A refused or cut answer reads to instructor as one failing the schema, or breaks its parser: its stop says what it is
            self._check_structured_stop(llm_job=llm_job, attempts=attempts, max_tokens=job_params.max_tokens)
            # instructor wraps SDK exceptions during retries; recover the underlying
            # one so transient/capacity/auth/not-found errors aren't flattened to UNKNOWN.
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
            raise self._make_structured_generation_failure(
                api_name="OpenAI Responses", schema=schema, instructor_exc=instructor_exc
            ) from instructor_exc
        except IncompleteOutputException as incomplete_exc:
            # From 1.18 instructor finds an answer whose status is `incomplete` itself, one a content filter stopped included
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
        if not attempts.has_usage and (llm_tokens_usage := llm_job.job_report.llm_tokens_usage) and hasattr(completion, "usage"):
            completion_usage = completion.usage
            if completion_usage:
                llm_tokens_usage.nb_tokens_by_category = self.openai_responses_factory.make_nb_tokens_by_category(usage=completion_usage)

        # What the model wrote before it was stopped can satisfy the schema and still be unfinished, as a text can
        self._check_structured_stop(llm_job=llm_job, attempts=attempts, max_tokens=job_params.max_tokens)

        return restore_schema_class_name(answer=result_object, schema=schema)
