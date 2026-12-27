"""How a text completion stopped: normally, cut short, or refused, read from the provider's own stop signal.

A provider answers a completion that did not end normally with a success all the same: a text cut at the
output limit, or refused, or stopped by a safety filter, comes back as a 200 carrying whatever text the model
had written, empty or partial, and a stop value saying why it ended. Every LLM worker therefore passes its
response's stop value through `classify_stop_reason` before it returns any text, and raises on an outcome that
is not normal (see `LLMWorkerAbstract._check_completion_stop`), so a text the model could not finish fails its
pipe instead of passing for a result. Each worker reads its provider's answer in one method, which gives the text
path and the structured one the same `AnswerStop`: the outcome, and the provider's value an error names.

The classifier knows every vocabulary a worker can receive, each checked against the provider SDK's own type,
and reads them as one: a gateway in non-strict mode passes each provider's own value through the OpenAI
completions shape, so that worker can receive any of them, and the values agree wherever two vocabularies share
one. A value the classifier does not know is logged at warning level and taken as normal, so a value a provider
adds later cannot fail every call. A missing value is taken as normal without a word, since some
OpenAI-compatible servers send none. Two signals say on their own that the text is unusable, whatever reason comes
with them: a Responses API answer whose status is `incomplete` is never normal, an unknown or missing reason being
taken as a truncation, and a Gemini answer with no candidate whose prompt feedback names a block reason is a refusal.
OpenAI also states a model's refusal beside a normal stop, in the message's `refusal` field or, in the Responses API, in
a `refusal` content part: its workers read that as a refusal named `REFUSAL_STOP_REASON`, before the stop value.

The Google image worker reads its answer's finish reason with `classify_image_finish_reason`, from Gemini's
vocabulary alone, the image values included, so a safety filter that refused the image, or an output token limit
that cut the answer before its image, is told from an empty answer, and the prompt's block reason as the text workers
read it.

Structured generation goes through the structuring library, instructor, which reads some stops itself: it raises its
`IncompleteOutputException` for a structured answer cut at its output limit, carrying that answer, and
`read_incomplete_output` reads the answer's stop value and output tokens, so that the worker raises the same
truncation a text cut at its limit raises. It does so for a Gemini answer from 1.18 only, and from 1.18 too for every
Responses API answer whose status is `incomplete`, one a content filter stopped included, so those two workers raise
by the stop they kept. It takes any other stop for an answer that fails the schema, and re-asks, and it
hands back a stopped answer that happens to satisfy the schema. Every worker generating objects through it therefore
keeps each structured answer's stop (see `InstructorAttempts`), re-asks only after a normal one, and raises any other as it
does for a text (see `LLMWorkerAbstract._check_structured_stop`).
"""

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Any, NamedTuple, TypeVar, cast

from mthds.protocol.problem.registry import CoreCode

from pipelex import log
from pipelex.cogt.exceptions import (
    CogtError,
    CompletionOutputKind,
    CompletionTruncationLimit,
    InferenceErrorCategory,
    LLMCompletionError,
    LLMCompletionRefusedError,
    LLMCompletionTruncatedError,
)
from pipelex.cogt.inference.error_classification import UserAction, UserActionKind


class CompletionStopOutcome(StrEnum):
    """What a completion's stop value says about its text."""

    NORMAL = "normal"
    # Cut at the output limit the request sent
    TRUNCATED = "truncated"
    # Cut when the input and the output together filled the model's context window, which no higher output limit lifts
    CONTEXT_WINDOW_EXCEEDED = "context_window_exceeded"
    REFUSED = "refused"
    # Stopped because the provider has limited or disabled the account the call was made with, which no prompt lifts
    ACCOUNT_BLOCKED = "account_blocked"

    @property
    def is_normal(self) -> bool:
        """Whether the model finished its output, so that asking again can mend one that fails its schema."""
        match self:
            case CompletionStopOutcome.NORMAL:
                return True
            case (
                CompletionStopOutcome.TRUNCATED
                | CompletionStopOutcome.CONTEXT_WINDOW_EXCEEDED
                | CompletionStopOutcome.REFUSED
                | CompletionStopOutcome.ACCOUNT_BLOCKED
            ):
                return False

    @property
    def is_refused(self) -> bool:
        """Whether the model refused, or a content filter stopped the output."""
        match self:
            case CompletionStopOutcome.REFUSED:
                return True
            case (
                CompletionStopOutcome.NORMAL
                | CompletionStopOutcome.TRUNCATED
                | CompletionStopOutcome.CONTEXT_WINDOW_EXCEEDED
                | CompletionStopOutcome.ACCOUNT_BLOCKED
            ):
                return False

    @property
    def is_truncated(self) -> bool:
        """Whether an output limit cut the output: the one the request sent, or the model's own when it sent none."""
        match self:
            case CompletionStopOutcome.TRUNCATED:
                return True
            case (
                CompletionStopOutcome.NORMAL
                | CompletionStopOutcome.CONTEXT_WINDOW_EXCEEDED
                | CompletionStopOutcome.REFUSED
                | CompletionStopOutcome.ACCOUNT_BLOCKED
            ):
                return False


class AnswerStop(NamedTuple):
    """How one answer stopped, and the provider's value that says so, as an error names it."""

    outcome: CompletionStopOutcome
    # Empty when the answer carries none
    stop_reason: str


_NORMAL = CompletionStopOutcome.NORMAL
_TRUNCATED = CompletionStopOutcome.TRUNCATED
_CONTEXT_WINDOW_EXCEEDED = CompletionStopOutcome.CONTEXT_WINDOW_EXCEEDED
_REFUSED = CompletionStopOutcome.REFUSED
_ACCOUNT_BLOCKED = CompletionStopOutcome.ACCOUNT_BLOCKED

_ErrorT = TypeVar("_ErrorT", bound=CogtError)

# `openai.types.chat.chat_completion.Choice.finish_reason`, plus `refusal`, the value a gateway's strict OpenAI
# compliance maps Anthropic's refusal to.
OPENAI_CHAT_FINISH_REASONS: Mapping[str, CompletionStopOutcome] = MappingProxyType(
    {
        "stop": _NORMAL,
        "tool_calls": _NORMAL,
        "function_call": _NORMAL,
        "length": _TRUNCATED,
        "content_filter": _REFUSED,
        "refusal": _REFUSED,
    }
)

# `anthropic.types.StopReason`, plus `model_context_window_exceeded`, which the Messages API returns when the
# context window ends the text and a gateway passes through.
ANTHROPIC_STOP_REASONS: Mapping[str, CompletionStopOutcome] = MappingProxyType(
    {
        "end_turn": _NORMAL,
        "stop_sequence": _NORMAL,
        "tool_use": _NORMAL,
        "pause_turn": _NORMAL,
        "max_tokens": _TRUNCATED,
        "model_context_window_exceeded": _CONTEXT_WINDOW_EXCEEDED,
        "refusal": _REFUSED,
    }
)

# `types_aiobotocore_bedrock_runtime.literals.StopReasonType`, Bedrock Converse's `stopReason`. The two
# `malformed_*` values concern tool use and output parsing, which a text generation does not ask for, so the
# text is returned as before.
BEDROCK_CONVERSE_STOP_REASONS: Mapping[str, CompletionStopOutcome] = MappingProxyType(
    {
        "end_turn": _NORMAL,
        "stop_sequence": _NORMAL,
        "tool_use": _NORMAL,
        "malformed_model_output": _NORMAL,
        "malformed_tool_use": _NORMAL,
        "max_tokens": _TRUNCATED,
        "model_context_window_exceeded": _CONTEXT_WINDOW_EXCEEDED,
        "content_filtered": _REFUSED,
        "guardrail_intervened": _REFUSED,
    }
)

# `google.genai.types.FinishReason`. Every safety, recitation, blocklist, privacy and language stop is a filter,
# the image ones included, and so are an escalation rule's and Model Armor's. `PUP_LIMITED_DISABLED` is the block of
# an account limited or disabled for Prohibited Use Policy violations, which no prompt lifts. The unspecified, other,
# tool-call, malformed-response, missing-thought-signature and no-image values say nothing about the text, so it is
# returned as before, as a gateway in strict mode also maps them to `stop`. `CONTINUATION` stops at the per-request
# token limit with the answer unfinished, so it is a cut.
GEMINI_FINISH_REASONS: Mapping[str, CompletionStopOutcome] = MappingProxyType(
    {
        "STOP": _NORMAL,
        "FINISH_REASON_UNSPECIFIED": _NORMAL,
        "OTHER": _NORMAL,
        "MALFORMED_FUNCTION_CALL": _NORMAL,
        "UNEXPECTED_TOOL_CALL": _NORMAL,
        "TOO_MANY_TOOL_CALLS": _NORMAL,
        "MALFORMED_RESPONSE": _NORMAL,
        "MISSING_THOUGHT_SIGNATURE": _NORMAL,
        "NO_IMAGE": _NORMAL,
        "IMAGE_OTHER": _NORMAL,
        "MAX_TOKENS": _TRUNCATED,
        "CONTINUATION": _TRUNCATED,
        "ESCALATION": _REFUSED,
        "MODEL_ARMOR": _REFUSED,
        "PUP_LIMITED_DISABLED": _ACCOUNT_BLOCKED,
        "SAFETY": _REFUSED,
        "RECITATION": _REFUSED,
        "LANGUAGE": _REFUSED,
        "BLOCKLIST": _REFUSED,
        "PROHIBITED_CONTENT": _REFUSED,
        "SPII": _REFUSED,
        "IMAGE_SAFETY": _REFUSED,
        "IMAGE_PROHIBITED_CONTENT": _REFUSED,
        "IMAGE_RECITATION": _REFUSED,
    }
)

# `mistralai.client.models.ChatCompletionChoiceFinishReason`. Its `length` is the request's output limit and its
# `model_length` the model's context window. Its `error` is neither a cut nor a refusal, and a gateway in strict mode
# maps it to `stop`, so the text is returned as before.
MISTRAL_FINISH_REASONS: Mapping[str, CompletionStopOutcome] = MappingProxyType(
    {
        "stop": _NORMAL,
        "tool_calls": _NORMAL,
        "error": _NORMAL,
        "length": _TRUNCATED,
        "model_length": _CONTEXT_WINDOW_EXCEEDED,
    }
)

# `openai.types.responses.response.IncompleteDetails.reason`, read when a Responses API answer's status is
# `incomplete`.
OPENAI_RESPONSES_INCOMPLETE_REASONS: Mapping[str, CompletionStopOutcome] = MappingProxyType(
    {
        "max_output_tokens": _TRUNCATED,
        "content_filter": _REFUSED,
    }
)

# `google.genai.types.BlockedReason`, a Gemini answer's `prompt_feedback.block_reason`, read when the answer holds no
# candidate: the prompt was blocked before the model wrote anything, so every value is a refusal, the unspecified
# one included. It is not read with the stop values, which share some of its words with another meaning.
GEMINI_BLOCK_REASONS: Mapping[str, CompletionStopOutcome] = MappingProxyType(
    {
        "BLOCKED_REASON_UNSPECIFIED": _REFUSED,
        "SAFETY": _REFUSED,
        "OTHER": _REFUSED,
        "BLOCKLIST": _REFUSED,
        "PROHIBITED_CONTENT": _REFUSED,
        "IMAGE_SAFETY": _REFUSED,
        "MODEL_ARMOR": _REFUSED,
        "JAILBREAK": _REFUSED,
    }
)

# Every vocabulary a worker's stop value can come from, read as one, whatever worker receives it.
STOP_REASON_VOCABULARIES: tuple[Mapping[str, CompletionStopOutcome], ...] = (
    OPENAI_CHAT_FINISH_REASONS,
    ANTHROPIC_STOP_REASONS,
    BEDROCK_CONVERSE_STOP_REASONS,
    GEMINI_FINISH_REASONS,
    MISTRAL_FINISH_REASONS,
)

# The status a Responses API answer has when it stopped before the model finished.
OPENAI_RESPONSES_INCOMPLETE_STATUS = "incomplete"

# What an error names for a refusal OpenAI states in a field of its own rather than as a stop value. The field's text is
# the model's answer, the run's data, so it is never read into an error or a log.
REFUSAL_STOP_REASON = "refusal"


def merge_stop_vocabularies(*, vocabularies: tuple[Mapping[str, CompletionStopOutcome], ...]) -> Mapping[str, CompletionStopOutcome]:
    """Merge stop vocabularies into one table keyed by the case-folded value.

    Gemini writes its values in capitals and the others in lower case, and no two of them read a shared value
    differently, which a unit test holds, so the case-folded union classifies a value whichever provider sent it.
    """
    merged: dict[str, CompletionStopOutcome] = {}
    for vocabulary in vocabularies:
        for value, outcome in vocabulary.items():
            merged[value.casefold()] = outcome
    return MappingProxyType(merged)


_ALL_STOP_REASONS = merge_stop_vocabularies(vocabularies=STOP_REASON_VOCABULARIES)


def _log_unknown_stop(*, model_handle: str, stop_value: object) -> None:
    log.warning(
        "An LLM stop reason was not recognized, so it was taken as normal",
        fields={"model_handle": model_handle, "stop_reason": str(stop_value)},
    )


def classify_stop_reason(*, stop_reason: str | None, model_handle: str) -> CompletionStopOutcome:
    """Read a completion's stop value, from any vocabulary the classifier knows, as normal, cut short or refused.

    Args:
        stop_reason: The provider's stop value: a finish reason, a stop reason or Converse's stop reason. None when
            the response carries none.
        model_handle: The model's deck handle, named by the warning about an unknown value.

    Returns:
        The outcome the value stands for: normal for a missing or unknown value.
    """
    if stop_reason is None:
        return _NORMAL
    outcome = _ALL_STOP_REASONS.get(stop_reason.casefold())
    if outcome is None:
        _log_unknown_stop(model_handle=model_handle, stop_value=stop_reason)
        return _NORMAL
    return outcome


def read_answer_stop(*, stop_reason: object, model_handle: str) -> AnswerStop:
    """Read the stop of an answer whose provider says it in one stop value, from any vocabulary the classifier knows.

    Args:
        stop_reason: The answer's stop value as its SDK hands it over, None when it carries none. The SDKs do not
            validate what they parse, so anything but a string is taken as none.
        model_handle: The model's deck handle, named by the warning about an unknown value.

    Returns:
        How the answer stopped, normally for a missing or unknown value.
    """
    stop_value = stop_reason if isinstance(stop_reason, str) else None
    return AnswerStop(outcome=classify_stop_reason(stop_reason=stop_value, model_handle=model_handle), stop_reason=stop_value or "")


def read_first_choice(*, response: Any) -> Any:
    """The first choice of an OpenAI-shaped completion, Mistral's included, or None when it holds none."""
    choices: Any = getattr(response, "choices", None)
    return cast("list[Any]", choices)[0] if isinstance(choices, list) and choices else None


def classify_responses_stop(*, status: str | None, incomplete_reason: str | None, model_handle: str) -> CompletionStopOutcome:
    """Read a Responses API answer's status, and its incomplete reason, as normal, truncated or refused.

    Only an `incomplete` status says the model did not finish; every other status is normal here, a failed or
    cancelled answer being caught by the worker's own check for an answer with no text. An incomplete answer is never
    normal, since the status alone says its text is unfinished: its reason only tells a filter from a cut, and a
    reason that is missing, the SDK typing both the details and their reason as optional, or that the classifier does
    not know is taken as a cut and logged at warning level.

    Args:
        status: The answer's `status`. None when it carries none.
        incomplete_reason: The `incomplete_details.reason` of an incomplete answer. None when it carries none.
        model_handle: The model's deck handle, named by the warning about a missing or unknown reason.

    Returns:
        The outcome the status and reason stand for: truncated for an incomplete answer whose reason is missing or unknown.
    """
    if status != OPENAI_RESPONSES_INCOMPLETE_STATUS:
        return _NORMAL
    outcome = OPENAI_RESPONSES_INCOMPLETE_REASONS.get(incomplete_reason) if incomplete_reason is not None else None
    if outcome is None:
        log.warning(
            "An incomplete answer gave no known reason, so it was taken as truncated",
            fields={"model_handle": model_handle, "stop_reason": status, "incomplete_reason": incomplete_reason},
        )
        return _TRUNCATED
    return outcome


def classify_image_finish_reason(*, finish_reason: str, model_handle: str) -> CompletionStopOutcome:
    """Read the finish reason of a Gemini image generation's candidate, which says whether a safety filter refused it.

    The Google image worker receives Gemini's values alone, so it reads Gemini's vocabulary, the image values
    included, rather than the union the text workers read. A value the classifier does not know is logged at warning
    level as an image generation's, and taken as normal, so the worker looks for the image as before.

    Args:
        finish_reason: The candidate's `finish_reason`, as its value.
        model_handle: The model's deck handle, named by the warning about an unknown value.

    Returns:
        The outcome the value stands for: normal for an unknown value.
    """
    outcome = GEMINI_FINISH_REASONS.get(finish_reason.upper())
    if outcome is None:
        log.warning(
            "An image finish reason was not recognized, so it was taken as normal",
            fields={"model_handle": model_handle, "finish_reason": finish_reason},
        )
        return _NORMAL
    return outcome


def classify_prompt_block_reason(*, block_reason: str, model_handle: str) -> CompletionStopOutcome:
    """Read the block reason of a Gemini answer that holds no candidate, which is always a refusal.

    The prompt was blocked before the model wrote anything, so whatever reason is given the text cannot be had: a
    reason the classifier does not know is a refusal too, logged at warning level so the table can learn it.

    Args:
        block_reason: The answer's `prompt_feedback.block_reason`, as its value.
        model_handle: The model's deck handle, named by the warning about an unknown reason.

    Returns:
        The refusal outcome.
    """
    outcome = GEMINI_BLOCK_REASONS.get(block_reason.upper())
    if outcome is None:
        log.warning(
            "A blocked prompt gave an unknown reason, so it was taken as a refusal",
            fields={"model_handle": model_handle, "block_reason": block_reason},
        )
        return _REFUSED
    return outcome


class IncompleteOutput(NamedTuple):
    """What a structured answer instructor found cut at its output limit says about the cut."""

    # The provider's stop value, None when the answer carries none where instructor reads it
    stop_reason: str | None
    # The output tokens the provider counted, None when the answer carries no count
    output_tokens: int | None


def read_incomplete_output(*, last_completion: Any) -> IncompleteOutput:
    """Read the stop value and the output tokens of the answer instructor's `IncompleteOutputException` carries.

    instructor raises that exception, as its `last_completion`, for an OpenAI-shaped completion whose first choice
    finished on `length`, Mistral's included, for such a choice by itself, and for an Anthropic message that stopped
    on `max_tokens`. A Responses API answer and a Gemini one hold their stop elsewhere, and their workers read it. The
    answer's type depends on the SDK and on the structuring mode, so it is read where instructor reads it, attribute by
    attribute: an Anthropic message's `stop_reason`, a choice's `finish_reason`, else the first
    choice's, and the `usage` its type carries, `output_tokens` for Anthropic and `completion_tokens` for the others.

    Args:
        last_completion: The answer instructor found cut, as it carries it.

    Returns:
        The answer's stop value and output tokens, each None when the answer does not carry it.
    """
    stop_reason = _read_stop_value(source=last_completion, attribute="stop_reason") or _read_stop_value(
        source=last_completion, attribute="finish_reason"
    )
    if stop_reason is None:
        stop_reason = _read_stop_value(source=read_first_choice(response=last_completion), attribute="finish_reason")
    usage: Any = getattr(last_completion, "usage", None)
    output_tokens: int | None = None
    for usage_attribute in ("output_tokens", "completion_tokens"):
        count: Any = getattr(usage, usage_attribute, None)
        if isinstance(count, int):
            output_tokens = count
            break
    return IncompleteOutput(stop_reason=stop_reason, output_tokens=output_tokens)


def _read_stop_value(*, source: Any, attribute: str) -> str | None:
    value: Any = getattr(source, attribute, None)
    return value if isinstance(value, str) else None


def account_blocked_error(*, error_type: type[_ErrorT], model_handle: str, stop_reason: str) -> _ErrorT:
    """The error for an output the provider stopped because it has limited or disabled the account the call was made with.

    It is the operator's to resolve with the provider, never the caller's prompt to revise, so it is
    `provider.credential_refused`, a configuration failure whose next step is the provider's support.

    Args:
        error_type: The worker family's failure class, `LLMCompletionError` or `ImgGenGenerationError`.
        model_handle: The model's deck handle.
        stop_reason: The provider's stop value, as the error names it.

    Returns:
        The error to raise.
    """
    next_step = "Ask the provider to restore the account the backend's credential belongs to, or use another backend."
    msg = (
        f"The provider stopped the output of model '{model_handle}' because the account it was called with is limited "
        f"or disabled (stop reason '{stop_reason}'). {next_step}"
    )
    return error_type(
        msg,
        error_category=InferenceErrorCategory.CONFIGURATION,
        user_action=UserAction(kind=UserActionKind.CONTACT_SUPPORT, detail=next_step),
    ).with_error_code(CoreCode.PROVIDER_CREDENTIAL_REFUSED)


def raise_for_completion_stop(
    *,
    outcome: CompletionStopOutcome,
    stop_reason: str,
    model_handle: str,
    pipe_code: str | None,
    max_tokens: int | None,
    output_tokens: int | None,
    output_kind: CompletionOutputKind = CompletionOutputKind.TEXT,
) -> None:
    """Raise the error a stop that is not normal stands for, and return on a normal one.

    Args:
        outcome: The outcome the stop value was classified as.
        stop_reason: The provider's stop value, as the error names it.
        model_handle: The model's deck handle.
        pipe_code: The code of the pipe whose output it was, when the job knows it.
        max_tokens: The output limit the request sent, when it sent one.
        output_tokens: The output tokens the provider counted, when it counted them.
        output_kind: Whether the output is a text or a structured output, as the error names it.

    Raises:
        LLMCompletionTruncatedError: When the output was cut before the model finished it, at its output limit or at
            its context window, which the error carries as its `truncation_limit`.
        LLMCompletionRefusedError: When the model refused, or a content filter stopped the output.
        LLMCompletionError: With `provider.credential_refused`, when the provider has limited or disabled the account.
    """
    truncation_limit: CompletionTruncationLimit
    match outcome:
        case CompletionStopOutcome.NORMAL:
            return
        case CompletionStopOutcome.REFUSED:
            raise LLMCompletionRefusedError(model_handle=model_handle, stop_reason=stop_reason, output_kind=output_kind, pipe_code=pipe_code)
        case CompletionStopOutcome.ACCOUNT_BLOCKED:
            raise account_blocked_error(error_type=LLMCompletionError, model_handle=model_handle, stop_reason=stop_reason)
        case CompletionStopOutcome.TRUNCATED:
            truncation_limit = CompletionTruncationLimit.MAX_TOKENS
        case CompletionStopOutcome.CONTEXT_WINDOW_EXCEEDED:
            truncation_limit = CompletionTruncationLimit.CONTEXT_WINDOW
    raise LLMCompletionTruncatedError(
        model_handle=model_handle,
        stop_reason=stop_reason,
        truncation_limit=truncation_limit,
        output_kind=output_kind,
        pipe_code=pipe_code,
        max_tokens=max_tokens,
        output_tokens=output_tokens,
    )
