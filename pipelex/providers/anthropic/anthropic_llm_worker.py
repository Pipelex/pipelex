from typing import TYPE_CHECKING, Any, ClassVar

import httpx
from anthropic import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncAnthropic,
    omit,
)
from anthropic.lib.bedrock import AsyncAnthropicBedrock
from anthropic.types import OutputConfigParam, ThinkingConfigParam
from mthds.protocol.problem.registry import CoreCode
from pydantic.dataclasses import dataclass as pydantic_dataclass
from typing_extensions import override

from pipelex import log
from pipelex.cogt.exceptions import (
    CogtError,
    InferenceErrorCategory,
    LLMCapabilityError,
    LLMCompletionError,
    MaxTokensCeiling,
    SdkTypeError,
)
from pipelex.cogt.inference.error_classification import (
    UserAction,
    UserActionKind,
    extract_anthropic_metadata,
    extract_underlying_sdk_exception,
)
from pipelex.cogt.inference.error_classify import InferenceErrorFamily, classify_inference_error
from pipelex.cogt.inference.error_render import render_inference_error
from pipelex.cogt.llm.completion_stop import AnswerStop, read_answer_stop
from pipelex.cogt.llm.instructor_attempts import InstructorAttempts
from pipelex.cogt.llm.instructor_retry import make_instructor_schema_retrying
from pipelex.cogt.llm.llm_job import LLMJob
from pipelex.cogt.llm.llm_job_components import LLMJobParams, ReasoningEffort
from pipelex.cogt.llm.llm_utils import (
    dump_error,
    dump_kwargs,
    dump_response_from_structured_gen,
)
from pipelex.cogt.llm.llm_worker_abstract import LLMWorkerAbstract
from pipelex.cogt.llm.provider_schema_name import provider_schema_class, restore_schema_class_name
from pipelex.cogt.llm.structured_output import StructureMethod
from pipelex.cogt.llm.thinking_budget import fit_thinking_budget
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.cogt.model_backends.constraints import ListedConstraint
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.usage.token_category import NbTokensByCategoryDict
from pipelex.config import get_config
from pipelex.plugins.backend_extras_factory import BackendExtrasFactory
from pipelex.providers.anthropic.anthropic_exceptions import (
    AnthropicWorkerConfigurationError,
)
from pipelex.providers.anthropic.anthropic_factory import (
    AnthropicFactory,
    AnthropicSdkVariant,
)
from pipelex.reporting.reporting_protocol import ReportingProtocol
from pipelex.system.telemetry.otel_constants import InferenceOutputType
from pipelex.tools.typing.pydantic_utils import BaseModelTypeVar

if TYPE_CHECKING:
    from anthropic.types import Message


# The Anthropic SDK's own errors, a call the API refused or that failed in transport: caught as they are,
# and told apart from a failure to parse the model's answer when one of them ends instructor's loop.
_SDK_ERRORS = (APIStatusError, APIConnectionError)


@pydantic_dataclass
class _ThinkingParams:
    """Container for thinking-related SDK parameters."""

    thinking: ThinkingConfigParam | None
    output_config: OutputConfigParam | None
    suppress_temperature: bool


class AnthropicLLMWorker(LLMWorkerAbstract):
    # Key into inference.llm.effort_to_budget_maps for manual-thinking budget resolution
    reasoning_budget_family: ClassVar[str] = "anthropic"

    def __init__(
        self,
        sdk_instance: Any,
        extra_config: dict[str, Any],
        inference_model: InferenceModelSpec,
        reporting_delegate: ReportingProtocol | None = None,
        extras_factory: BackendExtrasFactory | None = None,
    ):
        LLMWorkerAbstract.__init__(
            self,
            inference_model=inference_model,
            reporting_delegate=reporting_delegate,
        )
        self.extra_config: dict[str, Any] = extra_config
        self.extras_factory = extras_factory
        self.default_max_tokens: int = 0
        if inference_model.max_tokens:
            self.default_max_tokens = inference_model.max_tokens
        else:
            msg = f"No max_tokens provided for llm model '{self.inference_model.desc}', but it is required for Anthropic"
            raise AnthropicWorkerConfigurationError(msg)

        # Verify if the sdk_instance is compatible with the current LLM platform
        if isinstance(sdk_instance, (AsyncAnthropic, AsyncAnthropicBedrock)):
            if (inference_model.sdk == AnthropicSdkVariant.ANTHROPIC and not (isinstance(sdk_instance, AsyncAnthropic))) or (
                inference_model.sdk == AnthropicSdkVariant.BEDROCK_ANTHROPIC and not (isinstance(sdk_instance, AsyncAnthropicBedrock))
            ):
                msg = f"Provided sdk_instance does not match LLMEngine platform:{sdk_instance}"
                raise SdkTypeError(msg)
        else:
            msg = f"Provided sdk_instance does not match LLMEngine platform:{sdk_instance}"
            raise SdkTypeError(msg)

        self.anthropic_async_client = sdk_instance
        from instructor import from_anthropic  # ruff: ignore[import-outside-top-level]

        if instructor_mode := self.inference_model.get_instructor_mode():
            self.instructor_for_objects = from_anthropic(client=sdk_instance, mode=instructor_mode)
        else:
            self.instructor_for_objects = from_anthropic(client=sdk_instance)

        instructor_config = get_config().inference.llm.instructor
        if instructor_config.is_dump_kwargs_enabled:
            self.instructor_for_objects.on(hook_name="completion:kwargs", handler=dump_kwargs)
        if instructor_config.is_dump_response_enabled:
            self.instructor_for_objects.on(
                hook_name="completion:response",
                handler=dump_response_from_structured_gen,
            )
        if instructor_config.is_dump_error_enabled:
            self.instructor_for_objects.on(hook_name="completion:error", handler=dump_error)

    #########################################################
    # Instance methods
    #########################################################

    @property
    def _is_storage_uri_enabled(self) -> bool:
        """Whether stored prompt files travel as their `pipelex-storage://` URI, which the backend's extras factory decides.

        A backend that reads the storage itself turns it on in the factory it builds this worker with; without a
        factory, as on every Anthropic backend Pipelex ships, stored files are loaded and sent as base64.
        """
        return self.extras_factory is not None and self.extras_factory.is_storage_uri_enabled

    @classmethod
    @override
    def check_request(cls, *, inference_model: InferenceModelSpec, job_params: LLMJobParams, is_structured: bool) -> None:
        """Refuse a reasoning setting the model's thinking cannot take, or a thinking budget the call's max_tokens cannot hold."""
        requested_max_tokens = job_params.max_tokens or inference_model.max_tokens
        max_tokens = (
            None if requested_max_tokens is None else cls._sent_max_tokens(requested_max_tokens=requested_max_tokens, is_structured=is_structured)
        )
        cls._build_thinking_params(inference_model=inference_model, job_params=job_params, max_tokens=max_tokens)

    @classmethod
    def _sent_max_tokens(cls, *, requested_max_tokens: int, is_structured: bool) -> int:
        """The max_tokens a call sends: the one requested, capped on a structured output at what its timeout allows.

        A structured call sets an explicit timeout, which disables the SDK's long-request protection, so its
        max_tokens is held to what the SDK's own heuristic lets that timeout produce.
        """
        if not is_structured:
            return requested_max_tokens
        timeout_seconds = get_config().inference.llm.anthropic.structured_output_timeout_seconds
        safe_max_tokens = AnthropicFactory.calculate_safe_max_tokens_for_timeout(timeout_seconds=timeout_seconds)
        return min(requested_max_tokens, safe_max_tokens)

    def _say_max_tokens_lowered(
        self,
        *,
        is_caller_setting: bool,
        requested_max_tokens: int,
        effective_max_tokens: int,
        timeout_seconds: int,
    ) -> str | None:
        """Say that a structured call sends a lower max_tokens than it was given, and return the sentence its errors end with.

        A max_tokens the pipe's setting asked for and the call lowers is said at warning level, since the call then
        sends less than the method wrote. The model's own default lowered is said at debug level: a model whose
        default exceeds what the timeout allows has it lowered on every structured call, by design. Either way, an
        error the call raises for a failure the lowered limit can explain, an output that failed validation or a
        timeout, says the limit was lowered and to what (see `_with_note`). An output cut at the lowered limit says it
        itself, in a truncation whose next step does not ask for a higher max_tokens (see `MaxTokensCeiling`).

        Args:
            is_caller_setting: Whether the requested max_tokens is the pipe's setting rather than the model's default.
            requested_max_tokens: The max_tokens the call was given.
            effective_max_tokens: The max_tokens the call sends.
            timeout_seconds: The structured call's timeout, which the effective max_tokens fits.

        Returns:
            The sentence such an error of the call ends with, None when the call sends the max_tokens it was given.
        """
        if effective_max_tokens >= requested_max_tokens:
            return None
        fields = {
            "model_handle": self.inference_model.name,
            "requested_max_tokens": requested_max_tokens,
            "effective_max_tokens": effective_max_tokens,
            "timeout_seconds": timeout_seconds,
        }
        if is_caller_setting:
            log.warning("A structured output's token limit was lowered to fit its timeout", fields=fields)
        else:
            log.debug("The model's default token limit was lowered to fit the structured output's timeout", fields=fields)
        return (
            f"The structured output's max_tokens was lowered from {requested_max_tokens} to {effective_max_tokens} "
            f"to fit its {timeout_seconds}-second timeout."
        )

    @classmethod
    def _lowered_max_tokens_can_explain(cls, *, failure: BaseException | None) -> bool:
        """Whether a lowered max_tokens can explain the failure that ended a structured call.

        A lower limit can cut the structured output short, which instructor reports, once its re-asks are spent, as
        an output that failed validation; and the limit is lowered to fit the call's timeout, so a timeout concerns
        it too. An output instructor reports cut at the limit is a truncation that names the lowered limit itself. A
        failure the API or the network answered for its own reason, a rate limit, an authentication failure, an
        overload, a server error or a lost connection, has nothing to do with it.

        Args:
            failure: The exception that ended the call, None when instructor's wrapper carries none.

        Returns:
            True when the failure is a timeout or no API or connection error.
        """
        if isinstance(failure, APITimeoutError):
            return True
        return not isinstance(failure, (APIStatusError, APIConnectionError))

    @classmethod
    def _with_note(cls, *, error: CogtError, note: str | None, failure: BaseException | None) -> CogtError:
        """The error a structured call raises, its message ending with the note when the lowered limit can explain the failure.

        The note adds a fact to the error the call built and changes nothing else: its class, its category and
        whether it is retried stay what they were. It is left off an error the lowered limit cannot explain, a rate
        limit or an outage, so that error does not point at max_tokens.
        """
        if note is None or not cls._lowered_max_tokens_can_explain(failure=failure):
            return error
        error.message = f"{error.message} {note}"
        error.args = (error.message,)
        return error

    @classmethod
    def _build_thinking_params(cls, *, inference_model: InferenceModelSpec, job_params: LLMJobParams, max_tokens: int | None) -> _ThinkingParams:
        """Build thinking-related SDK parameters from job params and model spec.

        Args:
            inference_model: The spec of the model the request goes to.
            job_params: The LLM job parameters containing reasoning_effort/reasoning_budget.
            max_tokens: The max_tokens this request sends, or None when no worker for the model can be built without one.

        Returns:
            A _ThinkingParams container with thinking, output_config, and suppress_temperature.

        """
        # Case 1: reasoning_effort is set
        if job_params.reasoning_effort is not None:
            effort = job_params.reasoning_effort
            return cls._build_thinking_params_for_effort(inference_model=inference_model, effort=effort, max_tokens=max_tokens)

        # Case 2: reasoning_budget is set
        if job_params.reasoning_budget is not None:
            budget = job_params.reasoning_budget
            return cls._build_thinking_params_for_budget(inference_model=inference_model, budget=budget, max_tokens=max_tokens)

        # Case 3: neither reasoning_effort nor reasoning_budget is set
        return _ThinkingParams(
            thinking=None,
            output_config=None,
            suppress_temperature=False,
        )

    @classmethod
    def _build_thinking_params_for_effort(
        cls,
        *,
        inference_model: InferenceModelSpec,
        effort: ReasoningEffort,
        max_tokens: int | None,
    ) -> _ThinkingParams:
        """Build thinking params when reasoning_effort is specified."""
        match inference_model.thinking_mode:
            case ThinkingMode.ADAPTIVE:
                anthropic_effort = get_config().inference.llm.anthropic.get_reasoning_level(effort=effort)
                if anthropic_effort is None:
                    return cls._thinking_off_params(inference_model=inference_model)
                thinking_config: ThinkingConfigParam = {"type": "adaptive"}
                output_config = OutputConfigParam(effort=anthropic_effort)  # type: ignore[typeddict-item]  # pyright: ignore[reportArgumentType]
                return _ThinkingParams(
                    thinking=thinking_config,
                    output_config=output_config,
                    suppress_temperature=True,
                )
            case ThinkingMode.MANUAL:
                anthropic_effort = get_config().inference.llm.anthropic.get_reasoning_level(effort=effort)
                if anthropic_effort is None:
                    return cls._thinking_off_params(inference_model=inference_model)
                budget = get_config().inference.llm.get_reasoning_budget(
                    family=cls.reasoning_budget_family,
                    effort=effort,
                )
                safe_budget = fit_thinking_budget(
                    budget=budget,
                    max_tokens=max_tokens,
                    min_budget=inference_model.min_thinking_budget,
                    max_budget=inference_model.max_thinking_budget,
                    model_desc=inference_model.desc,
                )
                thinking_config = {"type": "enabled", "budget_tokens": safe_budget}
                return _ThinkingParams(
                    thinking=thinking_config,
                    output_config=None,
                    suppress_temperature=True,
                )
            case ThinkingMode.NONE:
                msg = f"Model '{inference_model.desc}' does not support reasoning (thinking_mode=none)"
                raise LLMCapabilityError(msg).with_params(capability="reasoning")

    @classmethod
    def _thinking_off_params(cls, *, inference_model: InferenceModelSpec) -> _ThinkingParams:
        """Build the params of a request that asks for no thinking, which a model that always thinks would ignore and think anyway."""
        if ListedConstraint.THINKING_CANNOT_BE_DISABLED in inference_model.listed_constraints:
            msg = (
                f"Model '{inference_model.desc}' cannot turn thinking off, so it cannot take reasoning_effort 'none': "
                f"set another reasoning effort, or remove the reasoning setting"
            )
            raise LLMCapabilityError(msg).with_params(capability="turning its reasoning off")
        return _ThinkingParams(
            thinking=None,
            output_config=None,
            suppress_temperature=False,
        )

    @classmethod
    def _build_thinking_params_for_budget(
        cls,
        *,
        inference_model: InferenceModelSpec,
        budget: int,
        max_tokens: int | None,
    ) -> _ThinkingParams:
        """Build thinking params when reasoning_budget is specified."""
        match inference_model.thinking_mode:
            case ThinkingMode.ADAPTIVE:
                msg = (
                    f"Model '{inference_model.desc}' uses adaptive thinking which does not support reasoning_budget. "
                    f"Use reasoning_effort instead (e.g. reasoning_effort='high')"
                )
                raise LLMCapabilityError(msg).with_params(capability="a reasoning budget")
            case ThinkingMode.MANUAL:
                safe_budget = fit_thinking_budget(
                    budget=budget,
                    max_tokens=max_tokens,
                    min_budget=inference_model.min_thinking_budget,
                    max_budget=inference_model.max_thinking_budget,
                    model_desc=inference_model.desc,
                )
                thinking_config: ThinkingConfigParam = {"type": "enabled", "budget_tokens": safe_budget}
                return _ThinkingParams(
                    thinking=thinking_config,
                    output_config=None,
                    suppress_temperature=True,
                )
            case ThinkingMode.NONE:
                msg = f"Model '{inference_model.desc}' does not support reasoning (thinking_mode=none)"
                raise LLMCapabilityError(msg).with_params(capability="reasoning")

    @override
    async def _gen_text(
        self,
        llm_job: LLMJob,
    ) -> str:
        job_params = llm_job.applied_job_params or llm_job.job_params
        message = await AnthropicFactory.make_user_message(llm_job=llm_job, is_storage_uri_enabled=self._is_storage_uri_enabled)
        max_tokens = self._sent_max_tokens(requested_max_tokens=job_params.max_tokens or self.default_max_tokens, is_structured=False)

        thinking_params = self._build_thinking_params(inference_model=self.inference_model, job_params=job_params, max_tokens=max_tokens)
        self._log_reasoning_sent(
            api_name="Anthropic", settings={"thinking": thinking_params.thinking, "output_config": thinking_params.output_config}
        )
        sends_temperature = self.inference_model.accepts_temperature and not thinking_params.suppress_temperature

        try:
            # Use streaming internally to avoid SDK long-request protection
            async with self.anthropic_async_client.messages.stream(
                messages=[message],
                system=llm_job.llm_prompt.system_text or omit,
                model=self.inference_model.model_id,
                temperature=job_params.temperature if sends_temperature else omit,
                max_tokens=max_tokens,
                thinking=thinking_params.thinking or omit,
                output_config=thinking_params.output_config or omit,
                **self._request_extras_kwargs(llm_job=llm_job, output_desc=InferenceOutputType.TEXT),
            ) as stream:
                final_message: Message = await stream.get_final_message()
                self._refuse_unfinished_stream(final_message=final_message, request=stream.response.request)
        except _SDK_ERRORS as sdk_exc:
            metadata = extract_anthropic_metadata(sdk_exc)
            classification = classify_inference_error(metadata, family=InferenceErrorFamily.LLM)
            raise render_inference_error(
                metadata=metadata,
                classification=classification,
                family=InferenceErrorFamily.LLM,
                model_desc=self.inference_model.desc,
                model_handle=self.inference_model.name,
            ) from sdk_exc

        if (llm_tokens_usage := llm_job.job_report.llm_tokens_usage) and final_message.usage:
            llm_tokens_usage.nb_tokens_by_category = AnthropicFactory.make_nb_tokens_by_category(usage=final_message.usage)

        # Read before the text, so a text cut at max_tokens with nothing written, thinking having used the budget, is a truncation too
        self._check_completion_stop(llm_job=llm_job, stop=self._read_answer_stop(response=final_message), max_tokens=max_tokens)

        # Collect all text blocks (adaptive thinking enables interleaved thinking,
        # so the response may contain multiple text blocks interspersed with thinking blocks)
        text_parts: list[str] = []
        block_types: list[str] = []
        for content_block in final_message.content:
            block_types.append(content_block.type)
            if content_block.type == "text":
                stripped = content_block.text.strip()
                if stripped:
                    text_parts.append(stripped)

        if not text_parts:
            msg = (
                f"No text content in response (model may have exhausted tokens on thinking)\n"
                f"model: {self.inference_model.desc}\nstop_reason: {final_message.stop_reason}\n"
                f"content_block_types: {block_types}"
            )
            thinking_advice = (
                "lower the reasoning effort"
                if ListedConstraint.THINKING_CANNOT_BE_DISABLED in self.inference_model.listed_constraints
                else "disable thinking"
            )
            raise LLMCompletionError(
                msg,
                error_category=InferenceErrorCategory.CONTENT,
                provider_metadata=None,
                user_action=UserAction(
                    kind=UserActionKind.CHANGE_INPUT,
                    detail=(
                        "Model produced no answer (likely exhausted token budget on reasoning)"
                        f" — shorten the prompt, raise max_tokens, or {thinking_advice}"
                    ),
                ),
            ).with_error_code(CoreCode.PROVIDER_RESPONSE_INVALID)

        return "\n\n".join(text_parts)

    def _refuse_unfinished_stream(self, *, final_message: "Message", request: httpx.Request) -> None:
        """Raise when a stream ended before the answer did, which the SDK does not notice: it hands back what had arrived.

        Every finished answer gives its stop reason, in the stream's last events, so a message without one is a partial
        answer. The stream's connection was closed early, which is raised as the SDK's own error for a lost connection,
        so that it is classified as one: a transient failure, repeated within the run. The check is the stream's alone:
        the stop classifier the workers share reads a missing stop reason as a normal finish, for the providers that
        may leave it out.

        Raises:
            APIConnectionError: When the message carries no stop reason.
        """
        if final_message.stop_reason is None:
            msg = "The answer's stream ended without a stop reason, before the answer was complete"
            raise APIConnectionError(message=msg, request=request)

    def _request_extras_kwargs(self, *, llm_job: LLMJob, output_desc: str) -> dict[str, Any]:
        """The per-request headers and body additions this call sends, as SDK keyword arguments.

        None without an extras factory, which is every direct Anthropic and Bedrock path. A plugin that
        reaches a service of its own over the Anthropic protocol builds this worker with a
        `BackendExtrasFactory`, the same seam the OpenAI-substrate workers take, and its factory decides
        per request what joins the call: a header naming the job, for instance, where the credential is
        a client default.
        """
        if self.extras_factory is None:
            return {}
        extra_headers, extra_body = self.extras_factory.make_extras(self.inference_model, inference_job=llm_job, output_desc=output_desc)
        kwargs: dict[str, Any] = {}
        if extra_headers:
            kwargs["extra_headers"] = extra_headers
        if extra_body:
            kwargs["extra_body"] = extra_body
        return kwargs

    def _structure_method_kwargs(self, *, thinking_params: _ThinkingParams) -> dict[str, Any]:
        """What the structured call sends, beyond what instructor's mode sets, for the model's structure method and thinking.

        instructor's tool mode forces `tool_choice` onto the response tool unless the request enables manual
        thinking, and Anthropic refuses a forced choice beside thinking. instructor does not recognise adaptive
        thinking, under which Anthropic accepts a forced choice and the model silently does not think. So whenever
        thinking is on, manual or adaptive, the request leaves `tool_choice` on auto with a system line steering the
        model to the tool call, the request instructor makes for manual thinking. A model that refuses a forced tool
        choice even without thinking, Fable 5.1 among them, names `anthropic_reasoning_tools` to get the same request
        always. instructor leaves a `tool_choice` it is given as it is, and sends a `system` it is given ahead of the
        prompt's. An auto choice would let the model answer with several tool calls, which instructor's parser
        refuses, so parallel tool use is disabled as instructor does on a forced choice. All of this concerns the
        tool modes only: a JSON mode defines no tool, and its request is left as instructor makes it.
        """
        from instructor import Mode as InstructorMode  # ruff: ignore[import-outside-top-level]

        if self.instructor_for_objects.mode != InstructorMode.TOOLS:
            return {}
        is_thinking = thinking_params.thinking is not None
        if not is_thinking and self.inference_model.structure_method != StructureMethod.INSTRUCTOR_ANTHROPIC_REASONING_TOOLS:
            return {}
        return {
            "tool_choice": {"type": "auto", "disable_parallel_tool_use": True},
            "system": [{"type": "text", "text": "Return only the tool call and no additional text."}],
        }

    def _read_answer_nb_tokens(self, *, response: Any) -> NbTokensByCategoryDict | None:
        """The tokens one answer of a structured generation reports, for the generation's attempts to sum."""
        if usage := getattr(response, "usage", None):
            return AnthropicFactory.make_nb_tokens_by_category(usage=usage)
        return None

    def _read_answer_stop(self, *, response: Any) -> AnswerStop:
        """How one answer stopped, a text's or a structured generation's."""
        return read_answer_stop(stop_reason=getattr(response, "stop_reason", None), model_handle=self.inference_model.name)

    @override
    async def _gen_object(
        self,
        llm_job: LLMJob,
        *,
        schema: type[BaseModelTypeVar],
    ) -> BaseModelTypeVar:
        job_params = llm_job.applied_job_params or llm_job.job_params
        messages = await AnthropicFactory.make_simple_messages(llm_job=llm_job, is_storage_uri_enabled=self._is_storage_uri_enabled)

        # The structured call sets an explicit timeout, and its max_tokens is held to what that timeout allows
        timeout_seconds = get_config().inference.llm.anthropic.structured_output_timeout_seconds
        requested_max_tokens = job_params.max_tokens or self.default_max_tokens
        effective_max_tokens = self._sent_max_tokens(requested_max_tokens=requested_max_tokens, is_structured=True)
        lowered_max_tokens_note = self._say_max_tokens_lowered(
            is_caller_setting=llm_job.job_params.max_tokens is not None,
            requested_max_tokens=requested_max_tokens,
            effective_max_tokens=effective_max_tokens,
            timeout_seconds=timeout_seconds,
        )

        # The thinking budget is fitted against the max_tokens this call actually sends
        thinking_params = self._build_thinking_params(inference_model=self.inference_model, job_params=job_params, max_tokens=effective_max_tokens)
        self._log_reasoning_sent(
            api_name="Anthropic", settings={"thinking": thinking_params.thinking, "output_config": thinking_params.output_config}
        )
        sends_temperature = self.inference_model.accepts_temperature and not thinking_params.suppress_temperature

        # Deferred import: avoid pulling heavy SDK at module-load time
        from instructor.core import IncompleteOutputException, InstructorRetryException  # ruff: ignore[import-outside-top-level]

        attempts = InstructorAttempts(read_nb_tokens=self._read_answer_nb_tokens, read_stop=self._read_answer_stop)
        # instructor types the object it returns as Any
        result_object: BaseModelTypeVar
        try:
            result_object, completion = await self.instructor_for_objects.chat.completions.create_with_completion(
                messages=messages,
                response_model=provider_schema_class(schema=schema),
                # instructor's retry is confined to schema re-ask: this validation-only AsyncRetrying
                # re-asks on a malformed/invalid output but never retries a transport error, which ends the
                # loop and comes out wrapped, for the except clause below to unwrap — transport retry is the
                # SDK client floor (Tier 1) alone. An answer the model refused, or that filled its context window,
                # is not re-asked: the same request ends the same way.
                max_retries=make_instructor_schema_retrying(
                    max_attempts=llm_job.job_config.schema_reask_max_attempts, may_reask=lambda: attempts.may_reask
                ),
                # Counts each request and reads the usage of each answer, so the re-asks' spend is summed whichever way the call ends
                hooks=attempts.make_hooks(),
                model=self.inference_model.model_id,
                temperature=job_params.temperature if sends_temperature else omit,
                max_tokens=effective_max_tokens,
                thinking=thinking_params.thinking or omit,
                output_config=thinking_params.output_config or omit,
                timeout=float(timeout_seconds),  # Explicit timeout disables SDK's long-request protection
                **self._structure_method_kwargs(thinking_params=thinking_params),
                **self._request_extras_kwargs(llm_job=llm_job, output_desc=schema.__name__),
            )
        except InstructorRetryException as instructor_exc:
            # A refusal, or an answer that filled the context window, reads as an answer failing the schema: its stop value
            # says what it is.
            self._check_structured_stop(llm_job=llm_job, attempts=attempts, max_tokens=effective_max_tokens)
            # instructor wraps SDK exceptions during retries; recover the underlying
            # one so transient/capacity/auth errors aren't all flattened to UNKNOWN.
            underlying_exc = extract_underlying_sdk_exception(instructor_exc=instructor_exc)
            if underlying_exc is not None:
                metadata = extract_anthropic_metadata(underlying_exc, validated_type=schema, sdk_error_types=_SDK_ERRORS)
                classification = classify_inference_error(metadata, family=InferenceErrorFamily.LLM)
                rendered_error = render_inference_error(
                    metadata=metadata,
                    classification=classification,
                    family=InferenceErrorFamily.LLM,
                    model_desc=self.inference_model.desc,
                    model_handle=self.inference_model.name,
                )
                raise self._with_note(error=rendered_error, note=lowered_max_tokens_note, failure=underlying_exc) from instructor_exc
            fallback_error = self._make_structured_generation_failure(api_name="Anthropic", schema=schema, instructor_exc=instructor_exc)
            raise self._with_note(error=fallback_error, note=lowered_max_tokens_note, failure=None) from instructor_exc
        except IncompleteOutputException as incomplete_exc:
            # instructor found the answer stopped at `max_tokens`. When the timeout lowered that limit, a higher one is
            # lowered the same way, so the error says so and words its next step for it, in its message and its action,
            # rather than taking the note after a next step that asks for a higher max_tokens
            max_tokens_ceiling = (
                MaxTokensCeiling(requested_max_tokens=requested_max_tokens, timeout_seconds=timeout_seconds)
                if effective_max_tokens < requested_max_tokens
                else None
            )
            raise self._incomplete_output_error(
                llm_job=llm_job,
                last_completion=incomplete_exc.last_completion,
                last_output_tokens=attempts.last_output_tokens,
                max_tokens=effective_max_tokens,
                max_tokens_ceiling=max_tokens_ceiling,
            ) from incomplete_exc
        except _SDK_ERRORS as sdk_exc:
            metadata = extract_anthropic_metadata(sdk_exc)
            classification = classify_inference_error(metadata, family=InferenceErrorFamily.LLM)
            rendered_error = render_inference_error(
                metadata=metadata,
                classification=classification,
                family=InferenceErrorFamily.LLM,
                model_desc=self.inference_model.desc,
                model_handle=self.inference_model.name,
            )
            raise self._with_note(error=rendered_error, note=lowered_max_tokens_note, failure=sdk_exc) from sdk_exc
        finally:
            # Whichever way the call ended, a generation whose re-asks ran out included, its report holds what its attempts spent
            attempts.record_into(llm_job=llm_job)

        # The hooks summed the usage of every answer; the last answer's own is read only when they saw none
        if not attempts.has_usage and (llm_tokens_usage := llm_job.job_report.llm_tokens_usage) and (usage := completion.usage):
            llm_tokens_usage.nb_tokens_by_category = AnthropicFactory.make_nb_tokens_by_category(usage=usage)

        # What the model wrote before it was stopped can satisfy the schema and still be unfinished, as a text can
        self._check_structured_stop(llm_job=llm_job, attempts=attempts, max_tokens=effective_max_tokens)

        return restore_schema_class_name(answer=result_object, schema=schema)
