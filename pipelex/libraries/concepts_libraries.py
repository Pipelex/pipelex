"""The libraries a process loads from a run's concepts alone, to type the run's data where the run's own library is not held.

A run's data crosses a process boundary as a working memory dumped for transport, beside the concepts and domains of the
run's crate with none of its pipes (`LibraryCrate.concepts_only`). A step that renders that data in another process, such
as the print stage of a `PipeDocGen` step or the leaf of an LLM prompt in an activity on a worker, types it again: in the
run's own library when its process holds it, such as in a local run, so the data keeps the classes the run built it with,
and otherwise in a library loaded from the concepts alone. Loading a crate builds its concepts' classes, which costs more
than the render, so that library is kept, by the concepts' fingerprint, for the renders that follow (`ConceptsLibraryCache`).
"""

import asyncio
import threading
import uuid
from collections import OrderedDict
from collections.abc import AsyncGenerator, Generator, Mapping
from concurrent.futures import Future
from contextlib import asynccontextmanager, contextmanager
from typing import Any, NamedTuple

from pipelex.interpreter_hub import get_current_library_id_or_none, get_library_manager, scoped_current_library
from pipelex.libraries.library_crate import LibraryCrate
from pipelex.libraries.method_derivation_threads import run_method_derivation
from pipelex.tools.misc.async_utils import loop_takes_callbacks_from_other_threads

_CONCEPTS_LIBRARY_PREFIX = "concepts_typing"
# How many libraries typing a run's data this process keeps once no render uses them: one per set of concepts, so a
# worker rendering for a handful of methods loads each one's concepts once, and one rendering for many keeps the ones it
# used last. A library a render is using is never torn down, however many there are.
_CONCEPTS_LIBRARY_CAPACITY = 8


class _ConceptsLibrary(NamedTuple):
    library_id: str
    users: int


class ConceptsLibraryCache:
    """The libraries this process loaded from the concepts of a run's crate to type the run's data, by fingerprint.

    Loading a crate builds its concepts' classes, which costs more than the render, so a library is kept after its render
    for the next render typing data with the same concepts, such as the next step of the same method. Libraries no render
    is using are torn down beyond the capacity, the least recently used first. A library torn down by someone else, such
    as by the library manager's teardown of every library, is loaded again.
    """

    def __init__(self, *, capacity: int) -> None:
        self._capacity = capacity
        self._lock = threading.Lock()
        self._libraries: OrderedDict[str, _ConceptsLibrary] = OrderedDict()
        # The builds under way, by fingerprint, so that two renders of the same concepts never build them twice.
        self._builds: dict[str, Future[None]] = {}

    @contextmanager
    def library_for(self, *, concepts_crate: LibraryCrate) -> Generator[str, None, None]:
        """A library holding the crate's concepts, held for the block, the one kept for its fingerprint or one loaded for it."""
        library_id = self._acquire(concepts_crate=concepts_crate)
        try:
            yield library_id
        finally:
            self._release(fingerprint=concepts_crate.fingerprint)

    @asynccontextmanager
    async def library_for_off_loop(self, *, concepts_crate: LibraryCrate) -> AsyncGenerator[str, None]:
        """The library `library_for` holds for the block, loaded off the event loop when none is kept, for asynchronous code."""
        library_id = await self._acquire_off_loop(concepts_crate=concepts_crate)
        try:
            yield library_id
        finally:
            self._release(fingerprint=concepts_crate.fingerprint)

    def held_library_ids(self) -> list[str]:
        """The libraries kept, in use or not, the least recently used first."""
        with self._lock:
            return [concepts_library.library_id for concepts_library in self._libraries.values()]

    def release_idle(self) -> None:
        """Tear down every library kept that no render is using."""
        with self._lock:
            idle = [fingerprint for fingerprint, concepts_library in self._libraries.items() if concepts_library.users <= 0]
            to_tear_down = [self._libraries.pop(fingerprint).library_id for fingerprint in idle]
        for library_id in to_tear_down:
            get_library_manager().teardown(library_id=library_id)

    def _acquire(self, *, concepts_crate: LibraryCrate) -> str:
        """Hold the library of the crate's concepts, building it here when none is kept, and waiting for one being built elsewhere."""
        while True:
            library_or_build = self._hold_or_build(concepts_crate=concepts_crate)
            if isinstance(library_or_build, str):
                return library_or_build
            library_or_build.result()

    async def _acquire_off_loop(self, *, concepts_crate: LibraryCrate) -> str:
        """Hold the library of the crate's concepts as `_acquire` does, building it and waiting for it off the event loop."""
        if not loop_takes_callbacks_from_other_threads(loop=asyncio.get_running_loop()):
            return self._acquire(concepts_crate=concepts_crate)
        fingerprint = concepts_crate.fingerprint
        while True:
            library_or_build = self._hold_kept_or_find_build(fingerprint=fingerprint)
            if isinstance(library_or_build, str):
                return library_or_build
            if library_or_build is not None:
                # Another call is building it: it is waited for without a thread. Shielded, so that a cancellation of
                # this caller never reaches the future the other callers wait for.
                await asyncio.shield(asyncio.wrap_future(library_or_build))
                continue
            outcomes: list[str | Future[None]] = []

            def hold_or_build(*, outcomes: list[str | Future[None]] = outcomes) -> None:
                outcomes.append(self._hold_or_build(concepts_crate=concepts_crate))

            try:
                await run_method_derivation(hold_or_build)
            except asyncio.CancelledError:
                # The thread's call has ended or never runs. The library it holds for this caller, who leaves, is let go.
                if outcomes and isinstance(outcomes[0], str):
                    self._release(fingerprint=fingerprint)
                raise
            held_library_or_build = outcomes[0]
            if isinstance(held_library_or_build, str):
                return held_library_or_build
            # Another call began building it before a thread took this one: it is waited for as above.

    def _hold_kept_or_find_build(self, *, fingerprint: str) -> str | Future[None] | None:
        """Hold the library kept for the fingerprint, or find the build another call is making of it, `None` when there is neither."""
        with self._lock:
            return self._hold_kept_under_lock(fingerprint=fingerprint) or self._builds.get(fingerprint)

    def _hold_kept_under_lock(self, *, fingerprint: str) -> str | None:
        """Hold the library kept for the fingerprint, `None` when there is none or someone else tore it down."""
        kept = self._libraries.get(fingerprint)
        if kept is None or not get_library_manager().is_crate_loaded(library_id=kept.library_id, fingerprint=fingerprint):
            return None
        self._libraries[fingerprint] = kept._replace(users=kept.users + 1)
        self._libraries.move_to_end(fingerprint)
        return kept.library_id

    def _hold_or_build(self, *, concepts_crate: LibraryCrate) -> str | Future[None]:
        """Hold the library kept for the crate's concepts or one built here, or the future of the build another call is making.

        The lock is held for the look-ups alone, so building one method's library never holds up a render of another's.
        The future is done once that build has ended, whether it gave a library or failed.
        """
        fingerprint = concepts_crate.fingerprint
        with self._lock:
            library_id = self._hold_kept_under_lock(fingerprint=fingerprint)
            if library_id is not None:
                return library_id
            running_build = self._builds.get(fingerprint)
            if running_build is not None:
                return running_build
            build: Future[None] = Future()
            self._builds[fingerprint] = build
        try:
            library_id = self._build(concepts_crate=concepts_crate)
            with self._lock:
                # A library kept under this fingerprint and torn down by someone else is replaced.
                self._libraries[fingerprint] = _ConceptsLibrary(library_id=library_id, users=1)
                self._libraries.move_to_end(fingerprint)
        finally:
            with self._lock:
                del self._builds[fingerprint]
            build.set_result(None)
        return library_id

    def _build(self, *, concepts_crate: LibraryCrate) -> str:
        """Load a library holding the crate's concepts."""
        library_manager = get_library_manager()
        library_id, _ = library_manager.open_library(library_id=f"{_CONCEPTS_LIBRARY_PREFIX}_{uuid.uuid4().hex}")
        try:
            # The crate's concepts were validated where the run's method was loaded.
            library_manager.load_from_crate(library_id=library_id, crate=concepts_crate, is_crate_prevalidated=True)
        except BaseException:
            library_manager.teardown(library_id=library_id)
            raise
        return library_id

    def _release(self, *, fingerprint: str) -> None:
        to_tear_down: list[str] = []
        with self._lock:
            kept = self._libraries.get(fingerprint)
            if kept is not None:
                self._libraries[fingerprint] = kept._replace(users=kept.users - 1)
            idle = [kept_fingerprint for kept_fingerprint, concepts_library in self._libraries.items() if concepts_library.users <= 0]
            for kept_fingerprint in idle[: max(0, len(idle) - self._capacity)]:
                to_tear_down.append(self._libraries.pop(kept_fingerprint).library_id)
        for library_id in to_tear_down:
            get_library_manager().teardown(library_id=library_id)


#: The libraries this process keeps to type a run's data from its concepts.
CONCEPTS_LIBRARIES = ConceptsLibraryCache(capacity=_CONCEPTS_LIBRARY_CAPACITY)


@asynccontextmanager
async def typed_by_run_concepts(*, crate_fingerprint: str, concepts_crate: Mapping[str, Any]) -> AsyncGenerator[None, None]:
    """Make current a library whose concepts type the run's data: the run's own when current, or one holding its concepts.

    The current library is the run's own in the process that loaded the run's method, so its concepts' classes are the
    ones the data was built with. Anywhere else, such as in an activity on a worker, the data is typed in a library loaded
    from the run's concepts alone, which reads no file, and which this process keeps for the renders that follow. It is
    loaded in the method-derivation pool, so that the event loop, which other runs share, goes on meanwhile, and no method
    whose load waits on a fetch holds it up.

    Args:
        crate_fingerprint: The fingerprint of the run's whole crate, by which a process holding it renders in it.
        concepts_crate: The concepts and domains of the run's crate, with none of its pipes, as JSON.
    """
    if _is_run_library_current(crate_fingerprint=crate_fingerprint):
        yield
        return
    concepts_only_crate = LibraryCrate.model_validate(concepts_crate)
    async with CONCEPTS_LIBRARIES.library_for_off_loop(concepts_crate=concepts_only_crate) as library_id:
        with scoped_current_library(library_id=library_id):
            yield


@contextmanager
def typed_by_crate_concepts(*, crate: LibraryCrate) -> Generator[None, None, None]:
    """Make current a library whose concepts type the data of the run whose whole crate is given, as `typed_by_run_concepts` does.

    For a process holding the run's whole crate, such as one handling a transported PipeFunc call, which carries it. It
    loads the library where it is entered: code of an event loop other runs share enters `typed_by_crate_concepts_off_loop`.

    Args:
        crate: The run's whole crate.
    """
    if _is_run_library_current(crate_fingerprint=crate.fingerprint):
        yield
        return
    with CONCEPTS_LIBRARIES.library_for(concepts_crate=crate.concepts_only()) as library_id, scoped_current_library(library_id=library_id):
        yield


@asynccontextmanager
async def typed_by_crate_concepts_off_loop(*, crate: LibraryCrate) -> AsyncGenerator[None, None]:
    """Do what `typed_by_crate_concepts` does, loading the library in the method-derivation pool, off the event loop.

    Args:
        crate: The run's whole crate.
    """
    if _is_run_library_current(crate_fingerprint=crate.fingerprint):
        yield
        return
    async with CONCEPTS_LIBRARIES.library_for_off_loop(concepts_crate=crate.concepts_only()) as library_id:
        with scoped_current_library(library_id=library_id):
            yield


def _is_run_library_current(*, crate_fingerprint: str) -> bool:
    """Whether the current library is the run's own, holding the crate of this fingerprint."""
    current_library_id = get_current_library_id_or_none()
    return current_library_id is not None and get_library_manager().is_crate_loaded(library_id=current_library_id, fingerprint=crate_fingerprint)
