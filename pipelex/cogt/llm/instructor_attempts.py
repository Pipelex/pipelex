"""The attempts of one structured generation through ``instructor``, and the usage they spent, summed.

A structured generation is one call that ``instructor`` may answer in several requests: it re-asks the model when an
answer fails the schema, up to the job's re-ask budget, and every request is billed. Neither of the totals ``instructor``
keeps covers every provider: it sums the usage of OpenAI- and Anthropic-shaped answers only, into the last answer on
success and into ``InstructorRetryException.total_usage`` when the re-asks run out, and leaves a Google, Mistral or
OpenAI Responses answer with its own usage alone. So each worker passes this recorder's hooks with the call, the hooks
``instructor`` calls once per request: ``completion:kwargs`` before the request, which counts the attempt, and
``completion:response`` with the answer, before ``instructor`` folds its usage into a running total, from which the
worker's own reader takes the tokens that answer reports. The worker then records the sum and the count on its job's
report however the call ended, so a generation whose re-asks ran out still reports what it spent, on its span and on
its summary event.

The recorder also reads how each answer stopped. ``instructor`` takes a refused or cut answer for one that fails the
schema, so the worker re-asks only while `may_reask` holds, and raises on the last answer's stop, `last_stop`. The error of
an answer that was cut names the output tokens of that answer, `last_output_tokens`, not the sum of the attempts. Both are
the last request's alone: they are cleared when a request starts, so one that fails in transport is never judged on the
answer before it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

from pipelex.cogt.usage.token_category import TokenCategory

if TYPE_CHECKING:
    from instructor.core import Hooks

    from pipelex.cogt.llm.completion_stop import AnswerStop
    from pipelex.cogt.llm.llm_job import LLMJob
    from pipelex.cogt.usage.token_category import NbTokensByCategoryDict


class AnswerTokensReader(Protocol):
    """Reads the tokens one answer of the provider reports, by category; `None` for an answer that reports no usage."""

    def __call__(self, *, response: Any) -> NbTokensByCategoryDict | None: ...


class AnswerOutputTokensReader(Protocol):
    """Reads the output tokens an error names for one answer; `None` for an answer that reports none."""

    def __call__(self, *, response: Any) -> int | None: ...


class AnswerStopReader(Protocol):
    """Reads how one answer of the provider stopped.

    It never raises, whatever the answer lacks, a choice or a candidate included, and reads such an answer as a normal
    stop: `instructor` swallows an exception a hook raises, which would leave the generation without a stop.
    """

    def __call__(self, *, response: Any) -> AnswerStop: ...


class InstructorAttempts:
    """Counts the requests of one structured generation and sums the tokens each answer reported.

    Args:
        read_nb_tokens: Reads the tokens one answer of the provider reports, by category; `None` for an answer that
            reports no usage.
        read_stop: Reads how one answer stopped.
        read_output_tokens: Reads the output tokens an error names for one answer, for a provider that counts apart some
            of those its output limit holds. None, for the others, names the output tokens `read_nb_tokens` gives.
    """

    def __init__(
        self,
        *,
        read_nb_tokens: AnswerTokensReader,
        read_stop: AnswerStopReader,
        read_output_tokens: AnswerOutputTokensReader | None = None,
    ) -> None:
        self._read_nb_tokens = read_nb_tokens
        self._read_stop = read_stop
        self._read_output_tokens = read_output_tokens
        self.last_stop: AnswerStop | None = None
        self.last_output_tokens: int | None = None
        self.attempt_count = 0
        self.nb_tokens_by_category: NbTokensByCategoryDict = {}
        self.has_usage = False

    def make_hooks(self) -> Hooks:
        """The per-call hooks to pass `instructor` as `hooks=`, which count each request and read each answer's usage."""
        # Deferred import: avoid pulling heavy SDK at module-load time
        from instructor.core import HookName, Hooks  # ruff: ignore[import-outside-top-level]

        hooks = Hooks()
        hooks.on(HookName.COMPLETION_KWARGS, self._count_attempt)
        hooks.on(HookName.COMPLETION_RESPONSE, self._add_response_usage)
        hooks.on(HookName.COMPLETION_RESPONSE, self._keep_stop)
        return hooks

    @property
    def may_reask(self) -> bool:
        """Whether the last answer stopped normally, so that asking again can mend an answer that fails the schema."""
        return self.last_stop is None or self.last_stop.outcome.is_normal

    def _keep_stop(self, response: Any) -> None:  # kw-only: ignore — instructor hook, invoked positionally with the answer
        """Keep how the answer just received stopped."""
        self.last_stop = self._read_stop(response=response)

    def _count_attempt(self, *args: Any, **kwargs: Any) -> None:  # ruff: ignore[unused-method-argument]
        """Count one request, whose answer is not known yet, `instructor` handing over its arguments, which are not read."""
        self.attempt_count += 1
        self.last_stop = None
        self.last_output_tokens = None

    def _add_response_usage(self, response: Any) -> None:  # kw-only: ignore — instructor hook, invoked positionally with the answer
        """Add the tokens one answer reports to the sum, read now, before `instructor` folds them into a running total."""
        nb_tokens = self._read_nb_tokens(response=response)
        if self._read_output_tokens is not None:
            self.last_output_tokens = self._read_output_tokens(response=response)
        else:
            self.last_output_tokens = nb_tokens.get(TokenCategory.OUTPUT) if nb_tokens else None
        if not nb_tokens:
            return
        self.has_usage = True
        for token_category, nb_tokens_of_category in nb_tokens.items():
            self.nb_tokens_by_category[token_category] = self.nb_tokens_by_category.get(token_category, 0) + nb_tokens_of_category

    def record_into(self, *, llm_job: LLMJob) -> None:
        """Record the attempts and the usage they spent on the job's report, the usage only when an answer reported some."""
        if self.attempt_count:
            llm_job.job_report.attempt_count = self.attempt_count
        if self.has_usage and (llm_tokens_usage := llm_job.job_report.llm_tokens_usage):
            llm_tokens_usage.nb_tokens_by_category = dict(self.nb_tokens_by_category)
