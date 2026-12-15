"""What a fetch judges the file it fetched on, before it hands the bytes back to whatever parses them.

A file given by an http(s) address is read when a step fetches it, which is when the standard has it judged against the
file formats of the slots it fills (spec: mthds-format.md, "File Formats", the first read): the `Content-Type` the
response answers with, else what its first bytes identify. Every fetch the runtime makes goes through
`pipelex.tools.misc.file_fetch_utils.fetch_file_and_content_type_from_url_httpx`, which judges the file on the
constraints in force once the body is read and before it returns it, so the table reader, an extractor, a converter or
a prompt inlining a file all refuse the same response the same way. An address handed to a model provider unread is
never fetched here, so it is never judged.

What is in force is data (`pipelex.system.fetched_file_constraints`): one constraint per file, slot and site with
formats, of the pipe running and of every pipe enclosing it, down to the run's entry pipe. It rides a context variable,
which a task started inside the block inherits and another process does not see. A host whose fetches happen elsewhere
hands the same data over with the call, in the job's metadata, and puts it in force there.

This module holds what is in force and applies it. The judgment itself, with the refusals it raises, belongs to the layer
that knows input slots, which puts both in force together
(`pipelex.pipe_machinery.received_file_formats.checking_fetched_files`).
"""

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import NamedTuple, Protocol

from pipelex.system.entry_file_reads import entry_file_url_digest
from pipelex.system.fetched_file_constraints import FetchedFileConstraint, FetchedFileConstraints, joined_constraints


class FetchedFileJudge(Protocol):
    """Judges a fetched file on one constraint: raises when the file is in none of its formats, and returns otherwise."""

    def __call__(self, *, constraint: FetchedFileConstraint, head: bytes, media_type: str | None) -> None:
        """Judge the file whose response answered `media_type`, its bare media type if usable, and starts with `head`."""
        ...


class _InForce(NamedTuple):
    constraints: FetchedFileConstraints
    judge: FetchedFileJudge


_IN_FORCE: ContextVar[_InForce | None] = ContextVar("fetched_file_constraints_in_force", default=None)


def fetched_file_constraints_in_force() -> FetchedFileConstraints:
    """The constraints a fetch made now is held to, the outermost pipe's first; empty when there is none."""
    in_force = _IN_FORCE.get()
    return in_force.constraints if in_force is not None else ()


@contextmanager
def judging_fetched_files(*, constraints: FetchedFileConstraints, judge: FetchedFileJudge) -> Generator[None]:
    """Put `constraints` in force, after those already in force, for every fetch the block makes, judged by `judge`.

    A constraint already in force is not added again, so data a call carries into the process that made it is judged
    once. With nothing to add, the block runs as it would without this.
    """
    enclosing = fetched_file_constraints_in_force()
    joined = joined_constraints(enclosing=enclosing, added=constraints)
    if joined is enclosing:
        yield
        return
    token = _IN_FORCE.set(_InForce(constraints=joined, judge=judge))
    try:
        yield
    finally:
        _IN_FORCE.reset(token)


def judge_fetched_file(*, url: str, head: bytes, media_type: str | None) -> None:
    """Judge a fetched file on every constraint in force for its URL, the outermost pipe's first.

    Args:
        url: The file's URL as the value carries it, which is what a constraint names it by.
        head: The body's first bytes.
        media_type: The response's bare media type, `None` when it answered none that is usable.

    Raises:
        Exception: What the judge raises for a file in none of a receiving slot's formats.
    """
    in_force = _IN_FORCE.get()
    if in_force is None:
        return
    url_digest = entry_file_url_digest(url=url)
    for constraint in in_force.constraints:
        if constraint.url_digest == url_digest:
            in_force.judge(constraint=constraint, head=head, media_type=media_type)
