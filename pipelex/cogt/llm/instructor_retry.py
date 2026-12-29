import json
from collections.abc import Callable

from pydantic import ValidationError
from tenacity import AsyncRetrying, RetryCallState, retry_if_exception, retry_if_exception_type, stop_after_attempt

from pipelex.core.concepts.refused_search import work_refusal_under
from pipelex.language.contract_facts import renew_answer_pattern_search_budgets


def make_instructor_schema_retrying(*, max_attempts: int, may_reask: Callable[[], bool]) -> AsyncRetrying:
    """Build a ``tenacity.AsyncRetrying`` that confines ``instructor``'s retry to schema re-ask.

    ``instructor`` accepts a pre-built ``AsyncRetrying`` as ``max_retries`` and drives its loop with
    it as-is. This one re-asks only a malformed / invalid LLM output and never retries a transport
    or API error, whose retry belongs to the SDK client alone (Tier 1): such an error ends the loop
    at once, ``instructor`` raises an ``InstructorRetryException`` from it, and the worker unwraps
    it with ``extract_underlying_sdk_exception`` to classify the SDK exception.

    An answer its class refuses because the work policy refused to search a text it holds is not re-asked either: the
    model is not told the limit the text met, while the caller is, by the refusal itself (``LLMWorkerAbstract.gen_object``).

    Each attempt is a new answer, so before it the pattern-search budget of the output it gives is renewed: a first
    answer whose searches spent it never leaves the next answer's values unchecked.

    A bare ``int`` would leave that scope to ``instructor``'s own default predicate. Building the
    loop here keeps it a decision of this codebase, pinned by a unit test that compares the retried
    set with ``instructor``'s, rather than one an upgrade can widen silently.

    Args:
        max_attempts: Total number of attempts for the schema re-ask loop — the caller passes
            ``llm_job.job_config.schema_reask_max_attempts``.
        may_reask: Asked after an answer that fails the schema: False ends the loop, for an answer no re-ask can mend,
            such as a refusal.

    Returns:
        A fresh ``AsyncRetrying`` whose retry predicate matches only validation failures a new answer may mend, while ``may_reask`` holds.
    """
    # Mirror the exact set `instructor` itself re-asks (`_RETRYABLE_PARSE_ERRORS` in
    # `instructor.v2.core.retry`), so a genuine schema failure is re-asked whichever type it surfaces as:
    # pydantic's, a JSON decode error, or `ResponseParsingError` for a response with no tool call or no JSON.
    # A unit test compares this tuple with instructor's, so an upgrade that changes the set fails it.
    from instructor.core import AsyncValidationError, ResponseParsingError  # ruff: ignore[import-outside-top-level]

    is_schema_failure = retry_if_exception_type((ValidationError, json.JSONDecodeError, AsyncValidationError, ResponseParsingError))
    return AsyncRetrying(
        retry=is_schema_failure & retry_if_exception(lambda exc: may_reask() and work_refusal_under(exc=exc) is None),
        stop=stop_after_attempt(max_attempts),
        before=_renew_answer_budgets,
    )


def _renew_answer_budgets(  # kw-only: ignore (tenacity calls its before hook positionally)
    retry_state: RetryCallState,  # ruff: ignore[unused-function-argument]
) -> None:
    renew_answer_pattern_search_budgets()
