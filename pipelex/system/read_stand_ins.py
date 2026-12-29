"""What a dry run on mock inputs reads in place of what the values of a method point at.

A validation dry-runs a method on mock inputs, and `run --dry-run --mock-inputs` does as well. A value the method
builds can name an address of its own, such as a `Text` whose `url` a `PipeCompose` writes, and a later step reads the
text at it. The dry run judges that step as it judges one whose text is a declared input: it gives it a mock. While
:func:`scoped_read_stand_ins` is open:

- the loader of a value's text (`pipelex.tools.uri.uri_text`) answers the stand-in, the one text for a value read as a
  text and the other for a value read as JSON, for every address but a ``data:`` URL, which carries its own bytes;
- the read scope has nothing to check for an address the stand-in replaces (`pipelex.tools.uri.uri_read_scope`);
- the readers below that loader raise (:func:`ensure_reads_not_stood_in`): one called here is a reader that needs a
  stand-in and has none, which is a fault of ours to hear about.

An address the caller gave in the run's inputs (`ReadStandIns.given_addresses`) is read as in any run, by all of these: a
run may be given some of its inputs and mock the others. An address is the caller's when it is, whole, a string of the
inputs given, so a step that copies one still reads it, and one that builds another from it does not.

The files of the method itself are not concerned. A library reads them to load the method, and a step reads one of them,
such as a document template, by its path in its method's tree (`pipelex.core.method_trees.method_files`).

The scope is a `ContextVar`, so the tasks a dry run starts and the threads it hands work to see it, and a run sharing the
process does not.
"""

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar

from pydantic import BaseModel, ConfigDict

from pipelex.base_exceptions import PipelexUnexpectedError


class ReadStandIns(BaseModel):
    """The texts a dry run on mock inputs gives the steps that read the text at an address.

    Attributes:
        text: What a value read as a text holds.
        json_text: What a value read as JSON holds, the text of a JSON object.
        given_addresses: The strings of the inputs the caller gave, whose addresses are read. Empty when every input is a mock.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str
    json_text: str
    given_addresses: frozenset[str] = frozenset()


_read_stand_ins: ContextVar[ReadStandIns | None] = ContextVar("pipelex_read_stand_ins", default=None)


def get_read_stand_ins() -> ReadStandIns | None:
    """The stand-ins in scope, or `None` outside a dry run on mock inputs."""
    return _read_stand_ins.get()


def get_read_stand_ins_for(*, address: str) -> ReadStandIns | None:
    """The stand-ins that take the place of what is at the address, or `None` when the address is to be read."""
    read_stand_ins = _read_stand_ins.get()
    if read_stand_ins is None or address in read_stand_ins.given_addresses:
        return None
    return read_stand_ins


@contextmanager
def scoped_read_stand_ins(*, read_stand_ins: ReadStandIns) -> Generator[None, None, None]:
    """Give the steps run in this scope the stand-ins, in place of what is at the addresses their values name."""
    token = _read_stand_ins.set(read_stand_ins)
    try:
        yield
    finally:
        _read_stand_ins.reset(token)


@contextmanager
def reading_if_given(*, address: str) -> Generator[None, None, None]:
    """Let the readers called in this scope read, when the address is one the caller gave. Otherwise change nothing."""
    if _read_stand_ins.get() is None or get_read_stand_ins_for(address=address) is not None:
        yield
        return
    token = _read_stand_ins.set(None)
    try:
        yield
    finally:
        _read_stand_ins.reset(token)


def ensure_reads_not_stood_in(*, what: str) -> None:
    """Refuse a read while stand-ins are in scope: its reader should have taken a stand-in instead.

    Args:
        what: What was about to be read, in words that never quote its address.

    Raises:
        PipelexUnexpectedError: Stand-ins are in scope.
    """
    if _read_stand_ins.get() is not None:
        msg = f"A dry run on mock inputs was about to read {what}, for which it should have used a stand-in."
        raise PipelexUnexpectedError(msg)
