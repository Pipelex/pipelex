"""The texts a run's spans record: prompts, completions, and the inputs and outputs of its pipes.

A span keeps its content in memory until its exporters sent it, so a run whose steps share one large value keeps a copy
of it per span. Content is therefore written only when a configured destination takes it, cut at the length its only
destination cuts it at (:class:`SpanContentCapture`), and the work policy (`pipelex.system.work_policy`) is asked before
it is written, with what the run's spans will have recorded in all.

**A refusal costs the span its content, never the run its result.** A span observes work that is done or paid for
whatever it records, and its destination is the operator's rather than the caller's, so the refusal is written where the
content would be read.
"""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import NamedTuple

from pipelex.system.caller_identity import CallerIdentity
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work, is_work_policy_askable


class SpanContentCapture(NamedTuple):
    """What the configured span destinations take of a content.

    Attributes:
        is_captured: Whether one of them takes content at all.
        max_length: The length past which every one of them cuts it, `None` when one takes it whole.
    """

    is_captured: bool
    max_length: int | None = None


class SpanContentTally:
    """The characters the spans of one run have recorded, shared by its concurrent branches."""

    def __init__(self) -> None:
        self.nb_characters = 0


_scoped_span_content_tally: ContextVar[SpanContentTally | None] = ContextVar("scoped_span_content_tally", default=None)


@contextmanager
def scoped_span_content_tally() -> Generator[SpanContentTally, None, None]:
    """Count what the spans opened in the block record on one tally: the one a scope around it opened, else a new one."""
    open_tally = _scoped_span_content_tally.get()
    if open_tally is not None:
        yield open_tally
        return
    tally = SpanContentTally()
    token = _scoped_span_content_tally.set(tally)
    try:
        yield tally
    finally:
        _scoped_span_content_tally.reset(token)


def make_span_content(
    *, capture: SpanContentCapture, measure: Callable[[], int], write: Callable[[], str], caller_identity: CallerIdentity | None = None
) -> str | None:
    """The content to set on a span, or `None` when no destination takes any.

    Args:
        capture: What the configured destinations take.
        measure: Counts the characters about to be written, called only when the work policy will be asked.
        write: Writes the content, called only when it will be recorded.
        caller_identity: The caller the content is recorded for, `None` for the one current in this context.

    Returns:
        The content, one character past `max_length` when longer, so that the exporter still sees it is to be cut; or
        the work policy's refusal, in place of a content it refused.
    """
    if not capture.is_captured:
        return None
    if is_work_policy_askable():
        tally = _scoped_span_content_tally.get() or SpanContentTally()
        nb_content_characters = measure()
        # The content is written whole before it is cut, so it is asked about whole.
        nb_characters = tally.nb_characters + nb_content_characters
        try:
            check_work(place=WorkPlace.SPAN_CONTENT, amounts={WorkMeasure.CHARACTERS: nb_characters}, caller_identity=caller_identity)
        except WorkRefusedError as exc:
            return f"[not recorded: {exc.reason} {exc.advice}]"
        if capture.max_length is not None:
            nb_content_characters = min(nb_content_characters, capture.max_length + 1)
        tally.nb_characters += nb_content_characters
    content = write()
    if capture.max_length is not None and len(content) > capture.max_length:
        return content[: capture.max_length + 1]
    return content
