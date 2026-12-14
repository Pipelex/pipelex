"""What a fetched file is held to, as plain data that crosses a process boundary with the call that fetches it.

A file given by an http(s) address is judged when the runtime fetches it, against the file formats of every input slot
that holds it: the slots of the pipe running and those of the pipes enclosing it (spec: mthds-format.md, "File Formats",
the first read). The pipe that runs knows its slots, and the fetch may happen in another process, such as a worker's
activity on a host runtime, so what the pipe knows is written down as one `FetchedFileConstraint` per file, slot and site
with formats. A constraint holds everything its judgment needs beside the response, so the judgment reads no memory and
no pipe (`pipelex.pipe_machinery.received_file_formats`).

The constraints ride the job's metadata (`JobMetadata.fetched_file_constraints`), the one thing every assignment, every
transported call and every child execution carries, outermost pipe first. A file is named by the digest of its URL, as
the run's record of the caller's files names it (`pipelex.system.entry_file_reads`), so neither a long signed address
nor the access it grants is repeated.

A call carries every constraint in force for the step that makes it, on the files it holds and on the others alike: a
leaf may come by an address its assignment does not show, such as one inside a text it loads from storage, and the
slots hold that file to their formats too. One call carries fewer: a batch's branch, which leaves out the constraints
on the files that the other items of the batched list hold and that nothing in the branch does
(`pipelex.pipe_controllers.batch.branch_file_constraints`).
"""

from collections.abc import Mapping
from typing import Any, Self, TypeAlias

from pydantic import BaseModel
from typing_extensions import override


class FetchedFileConstraint(BaseModel, frozen=True, extra="forbid"):
    """The file formats one input slot of a running pipe takes for one file given by an http(s) address."""

    url_digest: str
    """The SHA-256 of the file's URL as the value carries it (`entry_file_url_digest`)."""
    pipe_code: str
    """The pipe whose slot receives the file, which a refusal names."""
    slot_name: str
    """The input slot that receives it."""
    mime_type_path: str
    """The dotted path from the slot's value to the file's `mime_type`: `mime_type`, or `contract.mime_type`."""
    formats: tuple[str, ...]
    """The site's effective file formats."""
    declared_mime_type: str | None = None
    """The media type the value declares for the file, as written."""
    file_name: str | None = None
    """The name the file is known by, which narrows a bare zip and is the last resort of the judgment."""
    is_recording: bool = False
    """Whether the value is a recording, whose bytes the audio sniffer reads first."""
    concept_ref: str
    """The concept of the value the slot receives, which the refusal of a file a step produced names."""
    is_callers: bool
    """Whether the caller gave the file, as the run's setup recorded it, rather than an earlier step of the method."""

    @override
    def __deepcopy__(self, memo: dict[int, Any] | None = None) -> Self:
        """The constraint itself: it is frozen and holds only immutable values, so nothing done to a copy could reach it.

        Every pipe start deep-copies its job's metadata, and a run over many files carries a constraint on each, so
        rebuilding them there would hold up the event loop, or a host's workflow thread, for copies nobody needs.
        """
        return self

    @override
    def model_copy(self, *, update: Mapping[str, Any] | None = None, deep: bool = False) -> Self:
        """A copy with `update` applied, always a new object: pydantic writes the update into what `__deepcopy__` returns,
        which is this very constraint, and a shallow copy of immutable values is as good as a deep one.
        """
        return super().model_copy(update=update)


FetchedFileConstraints: TypeAlias = tuple[FetchedFileConstraint, ...]
"""The constraints in force for a call, the outermost pipe's first."""


def joined_constraints(*, enclosing: FetchedFileConstraints, added: FetchedFileConstraints) -> FetchedFileConstraints:
    """`enclosing` followed by the constraints of `added` it does not hold, so one carried twice is judged once."""
    if not added or added is enclosing:
        return enclosing
    if not enclosing:
        return added
    added_digests = {constraint.url_digest for constraint in added}
    held = {constraint for constraint in enclosing if constraint.url_digest in added_digests}
    missing = tuple(constraint for constraint in added if constraint not in held)
    return (*enclosing, *missing) if missing else enclosing
