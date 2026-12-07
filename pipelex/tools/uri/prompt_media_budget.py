"""The bytes of the images and documents one inference call loads to send inline, held to `[runtime.network] max_prompt_media_bytes`.

A model that does not read a prompt's image or document by URL is sent it inline, so the call loads each such file
from storage, a local file or an http(s) URL (`pipelex.cogt.image.prompt_image_utils`,
`pipelex.cogt.document.prompt_document_utils`), through :func:`pipelex.tools.uri.prompt_media_load.load_counted_prompt_file`. The files of one call
together are held to this budget, as the Typesafe judgment worker bounds the images of its own requests: a stored
object or a local file is read under what the budget has left, so one past it is refused by its size rather than read
whole, an http(s) file under `[runtime.network] max_fetch_bytes`, and the bytes of each file are counted once it is
read, the call refused once they pass the budget. Where the files are read a bounded number at a time, as
:func:`pipelex.cogt.image.prompt_image_utils.prep_prompt_images` and its document twin read them, the files still to
read once the budget is passed are never read.

**One tally per inference call.** An inference worker opens the scope (:func:`scoped_prompt_media_budget`) around its
call, so its images and documents, prepared in several steps, share the one tally. A loader outside any call's scope
opens a tally of its own for its own files. Files already held inline, as base64 or bytes, were not loaded by the call
and are not counted. The budget bounds one call: a run of many calls holds each call's files only for that call.
"""

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar

from pipelex.tools.uri.exceptions import PromptMediaBudgetError


class PromptMediaTally:
    """The bytes of the images and documents one inference call has loaded so far."""

    def __init__(self) -> None:
        self._loaded = 0

    @property
    def loaded(self) -> int:
        return self._loaded

    def charge(self, *, nb_bytes: int, budget: int, position: str, input_name: str | None) -> None:
        """Count a file the call loaded, refusing the call once its files pass ``budget``.

        Raises:
            PromptMediaBudgetError: The call's files, this one included, hold more than ``budget`` bytes.
        """
        self._loaded += nb_bytes
        if self._loaded > budget:
            raise self.refusal(size=self._loaded, budget=budget, position=position, input_name=input_name)

    def refusal(self, *, size: int, budget: int, position: str, input_name: str | None) -> PromptMediaBudgetError:
        """The refusal of a call whose files, with the one at ``position``, come to ``size`` bytes, past ``budget``."""
        msg = (
            f"The images and documents of one model call would come to more than {budget:,} bytes with {position} "
            f"({size:,} bytes), more than [runtime.network] max_prompt_media_bytes allows."
        )
        return PromptMediaBudgetError(msg, limit=budget, size=size, input_name=input_name)


_scoped_prompt_media_tally: ContextVar[PromptMediaTally | None] = ContextVar("scoped_prompt_media_tally", default=None)


@contextmanager
def scoped_prompt_media_budget() -> Generator[PromptMediaTally, None, None]:
    """Count the prompt files the block loads against one tally: the one a scope around it opened, else a new one."""
    open_tally = _scoped_prompt_media_tally.get()
    if open_tally is not None:
        yield open_tally
        return
    tally = PromptMediaTally()
    token = _scoped_prompt_media_tally.set(tally)
    try:
        yield tally
    finally:
        _scoped_prompt_media_tally.reset(token)


def charge_prompt_file(*, nb_bytes: int, budget: int, position: str, input_name: str | None) -> None:
    """Count a prompt file an inference call loaded against the call's tally, or on its own outside every call's scope.

    Raises:
        PromptMediaBudgetError: The call's files, this one included, hold more than ``budget`` bytes.
    """
    with scoped_prompt_media_budget() as tally:
        tally.charge(nb_bytes=nb_bytes, budget=budget, position=position, input_name=input_name)
