from typing import TYPE_CHECKING, Any, cast

import httpx2
from mistralai.client import Mistral
from mistralai.client.errors import MistralError
from mistralai.client.models import ReasoningEffort as MistralReasoningEffort
from mistralai.client.models import TextChunk, ThinkChunk
from mistralai.client.types import UNSET
from mthds.protocol.problem.registry import CoreCode
from typing_extensions import override

from pipelex.cogt.exceptions import InferenceErrorCategory, LLMCapabilityError, LLMCompletionError, SdkTypeError
from pipelex.cogt.inference.error_classification import (
    UserAction,
    UserActionKind,
    extract_mistral_metadata,
    extract_underlying_sdk_exception,
)
from pipelex.cogt.inference.error_classify import InferenceErrorFamily, classify_inference_error
from pipelex.cogt.inference.error_render import render_inference_error
from pipelex.cogt.inference.inference_constants import InferenceOutputType
from pipelex.cogt.llm.completion_stop import AnswerStop, read_answer_stop, read_first_choice
from pipelex.cogt.llm.instructor_attempts import InstructorAttempts
from pipelex.cogt.llm.instructor_retry import make_instructor_schema_retrying
from pipelex.cogt.llm.llm_job import LLMJob
from pipelex.cogt.llm.llm_job_components import LLMJobParams
from pipelex.cogt.llm.llm_worker_abstract import LLMWorkerAbstract
from pipelex.cogt.llm.provider_schema_keywords import accepted_schema_class
from pipelex.cogt.llm.provider_schema_name import provider_schema_class, restore_schema_class_name
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.cogt.model_backends.constraints import ListedConstraint
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.usage.token_category import NbTokensByCategoryDict
from pipelex.config import get_config
from pipelex.plugins.backend_extras_factory import BackendExtrasFactory
from pipelex.providers.mistral.mistral_exceptions import MistralWorkerConfigurationError
from pipelex.providers.mistral.mistral_factory import MistralFactory
from pipelex.reporting.reporting_protocol import ReportingProtocol
from pipelex.tools.typing.pydantic_utils import BaseModelTypeVar

if TYPE_CHECKING:
    from instructor import Mode as InstructorMode
    from mistralai.client.models import ChatCompletionResponse
    from mistralai.client.types import OptionalNullable
    from openai.types.chat import ChatCompletionMessageParam


# The Mistral SDK's own errors, a call the API refused or that failed in transport: caught as they are,
# and told apart from a failure to parse the model's answer when one of them ends instructor's loop.
_SDK_ERRORS = (MistralError, httpx2.TransportError)


class MistralLLMWorker(LLMWorkerAbstract):
    def __init__(
        self,
        mistral_factory: MistralFactory,
        sdk_instance: Any,
        inference_model: InferenceModelSpec,
        reporting_delegate: ReportingProtocol | None = None,
        extras_factory: BackendExtrasFactory | None = None,
    ):
        LLMWorkerAbstract.__init__(
            self,
            inference_model=inference_model,
            reporting_delegate=reporting_delegate,
        )
        self.extras_factory = extras_factory

        if not isinstance(sdk_instance, Mistral):
            msg = f"Provided LLM sdk_instance for {self.__class__.__name__} is not of type Mistral: it's a '{type(sdk_instance)}'"
            raise SdkTypeError(msg)

        if default_max_tokens := inference_model.max_tokens:
            self.default_max_tokens = default_max_tokens
        else:
            msg = f"No max_tokens provided for llm model '{self.inference_model.desc}', but it is required for Mistral"
            raise MistralWorkerConfigurationError(msg)
        self.mistral_client_for_text: Mistral = sdk_instance
        self.mistral_factory = mistral_factory
        from instructor import from_mistral  # ruff: ignore[import-outside-top-level]

        self.instructor_for_objects = from_mistral(client=sdk_instance, mode=self._instructor_mode(inference_model=inference_model), use_async=True)

    @classmethod
    @override
    def check_request(cls, *, inference_model: InferenceModelSpec, job_params: LLMJobParams, is_structured: bool) -> None:
        """Refuse a reasoning setting Mistral cannot carry for the model, and one on a structured output it cannot read back.

        A reasoning reply carries its answer beside a thinking chunk in a list of content chunks, which instructor's
        JSON parsers read as one string and refuse on every attempt; its tool mode reads the tool call and validates.
        So a structured output with a reasoning setting needs the tool structure method.
        A `reasoning_levels` declaration naming a level Mistral has no reasoning effort for is refused whatever the setting.
        """
        get_config().inference.llm.mistral.check_reasoning_levels(inference_model=inference_model)
        reasoning_effort = cls._resolve_reasoning_effort(inference_model=inference_model, job_params=job_params)
        if not is_structured or reasoning_effort is UNSET:
            return
        from instructor import Mode as InstructorMode  # ruff: ignore[import-outside-top-level]

        if cls._instructor_mode(inference_model=inference_model) != InstructorMode.TOOLS:
            msg = (
                f"Model '{inference_model.desc}' cannot reason on a structured output with structure method "
                f"'{inference_model.structure_method}': use 'instructor/mistral_tools', or remove the reasoning setting"
            )
            raise LLMCapabilityError(msg).with_params(capability="reasoning on a structured output")

    @classmethod
    def _instructor_mode(cls, *, inference_model: InferenceModelSpec) -> "InstructorMode":
        """The instructor mode structured outputs use: the model's structure method's, else the tool mode."""
        from instructor import Mode as InstructorMode  # ruff: ignore[import-outside-top-level]

        return inference_model.get_instructor_mode() or InstructorMode.TOOLS

    @classmethod
    def _resolve_reasoning_effort(
        cls, *, inference_model: InferenceModelSpec, job_params: LLMJobParams
    ) -> "OptionalNullable[MistralReasoningEffort]":
        """Resolve reasoning parameters to a Mistral reasoning_effort value.

        Mistral's reasoning models take `reasoning_effort` and refuse the older `prompt_mode="reasoning"`. The effort
        sent is held to the levels the model accepts.

        Args:
            inference_model: The spec of the model the request goes to.
            job_params: The LLM job parameters containing reasoning_effort/reasoning_budget.

        Returns:
            The Mistral reasoning_effort value, or UNSET if reasoning is not requested.

        """
        thinking_mode = inference_model.thinking_mode

        if job_params.reasoning_budget is not None:
            match thinking_mode:
                case ThinkingMode.MANUAL:
                    msg = f"Model '{inference_model.desc}' does not support reasoning_budget; Mistral uses reasoning_effort instead"
                    raise LLMCapabilityError(msg).with_params(capability="a reasoning budget")
                case ThinkingMode.ADAPTIVE:
                    msg = f"Model '{inference_model.desc}' has thinking_mode=adaptive which is not supported for Mistral models"
                    raise LLMCapabilityError(msg).with_params(capability="adaptive reasoning through this provider's API")
                case ThinkingMode.NONE:
                    msg = f"Model '{inference_model.desc}' does not support reasoning (thinking_mode=none)"
                    raise LLMCapabilityError(msg).with_params(capability="reasoning")

        if job_params.reasoning_effort is not None:
            effort = job_params.reasoning_effort
            match thinking_mode:
                case ThinkingMode.MANUAL:
                    mistral_effort = get_config().inference.llm.mistral.get_reasoning_level(effort=effort, inference_model=inference_model)
                    if mistral_effort is not None:
                        return mistral_effort
                    if ListedConstraint.THINKING_CANNOT_BE_DISABLED in inference_model.listed_constraints:
                        msg = (
                            f"Model '{inference_model.desc}' cannot turn thinking off, so it cannot take reasoning_effort 'none': "
                            f"set another reasoning effort, or remove the reasoning setting"
                        )
                        raise LLMCapabilityError(msg).with_params(capability="turning its reasoning off")
                    return UNSET
                case ThinkingMode.ADAPTIVE:
                    msg = f"Model '{inference_model.desc}' has thinking_mode=adaptive which is not supported for Mistral models"
                    raise LLMCapabilityError(msg).with_params(capability="adaptive reasoning through this provider's API")
                case ThinkingMode.NONE:
                    msg = f"Model '{inference_model.desc}' does not support reasoning (thinking_mode=none)"
                    raise LLMCapabilityError(msg).with_params(capability="reasoning")

        return UNSET

    def _request_headers(self, *, llm_job: LLMJob, output_desc: str) -> dict[str, str] | None:
        """The headers this call adds, asked of the extras factory the worker was built with: None without one."""
        return MistralFactory.make_request_headers(
            extras_factory=self.extras_factory, inference_model=self.inference_model, inference_job=llm_job, output_desc=output_desc
        )

    @override
    async def _gen_text(
        self,
        llm_job: LLMJob,
    ) -> str:
        job_params = llm_job.applied_job_params or llm_job.job_params
        messages = await self.mistral_factory.make_simple_messages(llm_job=llm_job)
        reasoning_effort = self._resolve_reasoning_effort(inference_model=self.inference_model, job_params=job_params)
        self._log_reasoning_sent(api_name="Mistral", settings={"reasoning_effort": None if reasoning_effort is UNSET else reasoning_effort})
        max_tokens = job_params.max_tokens or self.default_max_tokens
        try:
            response: ChatCompletionResponse | None = await self.mistral_client_for_text.chat.complete_async(
                messages=messages,
                model=self.inference_model.model_id,
                temperature=job_params.temperature if self.inference_model.accepts_temperature else UNSET,
                max_tokens=max_tokens,
                reasoning_effort=reasoning_effort,
                http_headers=self._request_headers(llm_job=llm_job, output_desc=InferenceOutputType.TEXT),
            )
        except _SDK_ERRORS as sdk_exc:
            metadata = extract_mistral_metadata(sdk_exc)
            classification = classify_inference_error(metadata, family=InferenceErrorFamily.LLM)
            raise render_inference_error(
                metadata=metadata,
                classification=classification,
                family=InferenceErrorFamily.LLM,
                model_desc=self.inference_model.desc,
                model_handle=self.inference_model.name,
            ) from sdk_exc

        if not response:
            msg = "Mistral response is None"
            raise LLMCompletionError(
                msg,
                error_category=InferenceErrorCategory.TRANSIENT,
                provider_metadata=None,
                user_action=UserAction(
                    kind=UserActionKind.WAIT_AND_RETRY,
                    detail="Mistral returned an empty response — wait a moment, then run it again",
                ),
            ).with_error_code(CoreCode.PROVIDER_RESPONSE_INVALID)
        if not response.choices:
            msg = "Mistral response.choices is None"
            raise LLMCompletionError(
                msg,
                error_category=InferenceErrorCategory.TRANSIENT,
                provider_metadata=None,
                user_action=UserAction(
                    kind=UserActionKind.WAIT_AND_RETRY,
                    detail="Mistral returned a response with no choices — wait a moment, then run it again",
                ),
            ).with_error_code(CoreCode.PROVIDER_RESPONSE_INVALID)
        message = response.choices[0].message
        if message is None:
            msg = "Mistral response.choices[0].message is None"
            raise LLMCompletionError(
                msg,
                error_category=InferenceErrorCategory.TRANSIENT,
                provider_metadata=None,
                user_action=UserAction(
                    kind=UserActionKind.WAIT_AND_RETRY,
                    detail="Mistral returned a choice with no message — wait a moment, then run it again",
                ),
            ).with_error_code(CoreCode.PROVIDER_RESPONSE_INVALID)
        if (llm_tokens_usage := llm_job.job_report.llm_tokens_usage) and (usage := response.usage):
            llm_tokens_usage.nb_tokens_by_category = self.mistral_factory.make_nb_tokens_by_category(usage=usage)

        # Read before the content, so a text cut with nothing written is reported for what stopped it
        self._check_completion_stop(llm_job=llm_job, stop=self._read_answer_stop(response=response), max_tokens=max_tokens)

        mistral_response_content = message.content
        result_text: str
        if isinstance(mistral_response_content, str):
            result_text = mistral_response_content
        elif isinstance(mistral_response_content, list):
            # A reasoning reply (reasoning_effort set) is a list of chunks: ThinkChunk (reasoning trace) and TextChunk (answer)
            text_parts: list[str] = []
            for chunk in mistral_response_content:
                match chunk:
                    case TextChunk():
                        text_parts.append(chunk.text)
                    case ThinkChunk():
                        pass
                    case _:
                        pass
            result_text = "".join(text_parts)
        else:
            msg = f"Unexpected Mistral response content type: {type(mistral_response_content)}"
            raise LLMCompletionError(
                msg,
                error_category=InferenceErrorCategory.CONTENT,
                provider_metadata=None,
                user_action=UserAction(
                    kind=UserActionKind.CONTACT_SUPPORT,
                    detail="Mistral returned an unrecognized content type — report this to Pipelex support",
                ),
            ).with_error_code(CoreCode.PROVIDER_RESPONSE_INVALID)

        if not result_text:
            msg = "Mistral response text is empty"
            raise LLMCompletionError(
                msg,
                error_category=InferenceErrorCategory.CONTENT,
                provider_metadata=None,
                user_action=UserAction(
                    kind=UserActionKind.CHANGE_INPUT,
                    detail="Mistral returned an empty text response — try rephrasing the prompt or using a different model",
                ),
            ).with_error_code(CoreCode.PROVIDER_RESPONSE_INVALID)

        return result_text

    def _read_answer_nb_tokens(self, *, response: Any) -> NbTokensByCategoryDict | None:
        """The tokens one answer of a structured generation reports, for the generation's attempts to sum."""
        if usage := getattr(response, "usage", None):
            return self.mistral_factory.make_nb_tokens_by_category(usage=usage)
        return None

    def _read_answer_stop(self, *, response: Any) -> AnswerStop:
        """How one answer stopped, a text's or a structured generation's."""
        first_choice = read_first_choice(response=response)
        return read_answer_stop(stop_reason=getattr(first_choice, "finish_reason", None), model_handle=self.inference_model.name)

    @override
    async def _gen_object(
        self,
        llm_job: LLMJob,
        *,
        schema: type[BaseModelTypeVar],
    ) -> BaseModelTypeVar:
        job_params = llm_job.applied_job_params or llm_job.job_params
        reasoning_effort = self._resolve_reasoning_effort(inference_model=self.inference_model, job_params=job_params)
        self._log_reasoning_sent(api_name="Mistral", settings={"reasoning_effort": None if reasoning_effort is UNSET else reasoning_effort})
        # Deferred import: avoid pulling heavy SDK at module-load time
        from instructor import Mode as InstructorMode  # ruff: ignore[import-outside-top-level]
        from instructor.core import IncompleteOutputException, InstructorRetryException  # ruff: ignore[import-outside-top-level]

        messages = await self.mistral_factory.make_simple_messages_for_instructor(llm_job=llm_job)
        max_tokens = job_params.max_tokens or self.default_max_tokens

        attempts = InstructorAttempts(read_nb_tokens=self._read_answer_nb_tokens, read_stop=self._read_answer_stop)
        # Mistral refuses the whole request for a JSON schema holding a pattern it cannot read, such as a `Decimal`'s, and takes
        # every format: the class handed over writes its schema without such a pattern, while its validators still check the
        # value written. A function tool takes every pattern, so its schema is sent as it is.
        sent_schema = schema
        if self.instructor_for_objects.mode == InstructorMode.JSON_SCHEMA:
            sent_schema = accepted_schema_class(schema=schema, accepted_formats=None)
        sent_schema = provider_schema_class(schema=sent_schema)
        # instructor types the object it returns as Any
        result_object: BaseModelTypeVar
        try:
            result_object, completion = await self.instructor_for_objects.chat.completions.create_with_completion(
                response_model=sent_schema,
                # instructor declares OpenAI's message type but hands Mistral's dicts to `chat.complete_async` unchanged,
                # which a `document_url` part needs: OpenAI's type has no such part
                messages=cast("list[ChatCompletionMessageParam]", messages),
                model=self.inference_model.model_id,
                temperature=job_params.temperature if self.inference_model.accepts_temperature else UNSET,
                max_tokens=max_tokens,
                reasoning_effort=reasoning_effort,
                # Passed through by instructor to `chat.complete_async`, on every re-ask
                http_headers=self._request_headers(llm_job=llm_job, output_desc=schema.__name__),
                # instructor's retry is confined to schema re-ask: this validation-only AsyncRetrying
                # re-asks on a malformed/invalid output but never retries a transport error, which ends the
                # loop and comes out wrapped, for the except clause below to unwrap — transport retry is the
                # SDK client floor (Tier 1) alone. Without this
                # the Mistral worker passed no max_retries at all, so structured Mistral got no re-ask. An answer that
                # was refused or cut is not re-asked: the same request ends the same way.
                max_retries=make_instructor_schema_retrying(
                    max_attempts=llm_job.job_config.schema_reask_max_attempts, may_reask=lambda: attempts.may_reask
                ),
                # Counts each request and reads the usage of each answer, so the re-asks' spend is summed whichever way the call ends
                hooks=attempts.make_hooks(),
            )
        except InstructorRetryException as instructor_exc:
            # A refused or cut answer reads to instructor as one failing the schema, or breaks its parser: its stop says what it is
            self._check_structured_stop(llm_job=llm_job, attempts=attempts, max_tokens=max_tokens)
            # instructor wraps SDK exceptions during retries; recover the underlying
            # one so transient/capacity/auth errors aren't all flattened to UNKNOWN.
            underlying_exc = extract_underlying_sdk_exception(instructor_exc=instructor_exc)
            if underlying_exc is not None:
                metadata = extract_mistral_metadata(underlying_exc, validated_type=schema, sdk_error_types=_SDK_ERRORS)
                classification = classify_inference_error(metadata, family=InferenceErrorFamily.LLM)
                raise render_inference_error(
                    metadata=metadata,
                    classification=classification,
                    family=InferenceErrorFamily.LLM,
                    model_desc=self.inference_model.desc,
                    model_handle=self.inference_model.name,
                ) from instructor_exc
            raise self._make_structured_generation_failure(api_name="Mistral", schema=schema, instructor_exc=instructor_exc) from instructor_exc
        except IncompleteOutputException as incomplete_exc:
            # instructor found the answer's first choice finished on `length`
            raise self._incomplete_output_error(
                llm_job=llm_job,
                last_completion=incomplete_exc.last_completion,
                last_output_tokens=attempts.last_output_tokens,
                max_tokens=max_tokens,
            ) from incomplete_exc
        except _SDK_ERRORS as sdk_exc:
            metadata = extract_mistral_metadata(sdk_exc)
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
            llm_tokens_usage.nb_tokens_by_category = self.mistral_factory.make_nb_tokens_by_category(usage=usage)

        # What the model wrote before it was stopped can satisfy the schema and still be unfinished, as a text can
        self._check_structured_stop(llm_job=llm_job, attempts=attempts, max_tokens=max_tokens)

        return restore_schema_class_name(answer=result_object, schema=schema)
