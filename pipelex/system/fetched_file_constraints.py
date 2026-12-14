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

A call needs the constraints on the files it can fetch and no other. `constraints_on_held_files` keeps those, reading
which files a payload holds from the http(s) addresses found anywhere in it, so a host that hands a leaf or a batch's
branch its own part of the run does not repeat the constraints on every file of the run in each.
"""

import dataclasses
import html
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Any, TypeAlias, cast

from pydantic import BaseModel

from pipelex.system.entry_file_reads import entry_file_url_digest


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


def constraints_on_held_files(*, constraints: FetchedFileConstraints, payload: Any) -> FetchedFileConstraints:
    """The constraints on the files `payload` holds, in their order: those whose file's address is found in it.

    An address is found wherever it sits: in a value's field, in a memory dumped for transport, or inside a longer text,
    such as an HTML document naming an image. One that only a value kept in the run's storage holds is not seen, since
    the payload holds the value's reference alone.

    Args:
        constraints: The constraints to choose from. With none, the payload is not read.
        payload: What the call is handed: an assignment, a working memory or its transport form, or any value holding
            models, dataclasses, mappings, sequences and strings.
    """
    if not constraints:
        return constraints
    wanted = {constraint.url_digest for constraint in constraints}
    held: set[str] = set()
    for address in _http_addresses_of(payload=payload):
        digest = entry_file_url_digest(url=address)
        if digest in wanted:
            held.add(digest)
            if len(held) == len(wanted):
                return constraints
    return tuple(constraint for constraint in constraints if constraint.url_digest in held)


_HTTP_ADDRESS_START = re.compile(r"https?://", re.IGNORECASE)
_EMBEDDED_HTTP_ADDRESS = re.compile(r"https?://[^\s\"<>]+", re.IGNORECASE)
# The characters a text may close an address with, and an address may also hold: `url(https://…)`, `'https://…'`,
# `[text](https://…)`, or the punctuation of a sentence. The address is taken both ways.
_AMBIGUOUS_ADDRESS_ENDS = ("'", ")", ",", "]")
_SENTENCE_PUNCTUATION = ".,;:!?"


def _http_addresses_of(*, payload: Any) -> Iterator[str]:
    """Every distinct http(s) address `payload` holds, each text of it taken whole and for the addresses inside it."""
    seen: set[str] = set()
    for text in _texts_of(payload=payload):
        if _HTTP_ADDRESS_START.search(text) is None:
            continue
        for address in (text, *_addresses_inside(text=text)):
            if address not in seen:
                seen.add(address)
                yield address


def _addresses_inside(*, text: str) -> Iterator[str]:
    """The addresses a longer text may hold, with its HTML character references read: `&amp;` is `&`."""
    for match in _EMBEDDED_HTTP_ADDRESS.finditer(text):
        found = match.group()
        candidates = [found, found.rstrip(_SENTENCE_PUNCTUATION)]
        for end in _AMBIGUOUS_ADDRESS_ENDS:
            if end in found:
                candidates.extend([found[: found.index(end)], found[: found.rindex(end)]])
        for candidate in candidates:
            yield candidate
            yield html.unescape(candidate)


def _texts_of(*, payload: Any) -> Iterator[str]:
    """Every string `payload` holds, at any depth, the keys of its mappings included."""
    pending: list[Any] = [payload]
    walked: set[int] = set()
    while pending:
        value = pending.pop()
        if isinstance(value, str):
            yield value
            continue
        children = _children_of(value=value)
        # A container met twice, or holding itself, is walked once.
        if children is None or id(value) in walked:
            continue
        walked.add(id(value))
        pending.extend(children)


def _children_of(*, value: Any) -> Iterable[Any] | None:
    """What a container holds: a model's fields, a mapping's keys and values, a collection's items; `None` for any other value."""
    if isinstance(value, BaseModel):
        return [*vars(value).values(), *(value.model_extra or {}).values()]
    if isinstance(value, Mapping):
        mapping = cast("Mapping[Any, Any]", value)
        return [*mapping.keys(), *mapping.values()]
    if isinstance(value, (bytes, bytearray, memoryview)):
        return None
    if isinstance(value, (Sequence, set, frozenset)):
        return cast("Iterable[Any]", value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return [getattr(value, field.name) for field in dataclasses.fields(value)]
    return None
