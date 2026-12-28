"""The library typing a run's data from its concepts is loaded off the event loop, once for the renders asking for it together."""

import asyncio
import threading
from collections.abc import Generator
from typing import Any

import pytest
from pytest_mock import MockerFixture

from pipelex.interpreter_hub import get_current_library_id_or_none, get_library_manager
from pipelex.libraries import concepts_libraries
from pipelex.libraries.concepts_libraries import ConceptsLibraryCache, typed_by_crate_concepts_off_loop, typed_by_run_concepts
from pipelex.libraries.library_crate import LibraryCrate
from pipelex.libraries.library_crate_factory import LibraryCrateFactory
from pipelex.libraries.method_derivation_threads import METHOD_DERIVATION_THREADS, run_method_derivation
from pipelex.libraries.method_load_threads import METHOD_LOAD_THREADS, run_method_load
from pipelex.mthds_parsing.parser import MthdsParser


def _concepts_crate(*, domain_code: str) -> LibraryCrate:
    mthds_content = f'domain = "{domain_code}"\n[concept]\nReceipt = {{ description = "A receipt", structure = {{ total = "Its total" }} }}\n'
    blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=mthds_content)
    return LibraryCrateFactory.make_from_blueprints(blueprints=[blueprint]).concepts_only()


class _HeldLoads:
    """The loads of the library manager, each noted with its thread and held until the test lets it go on."""

    def __init__(self, *, mocker: MockerFixture) -> None:
        self.thread_names: list[str] = []
        self.started = threading.Event()
        self.may_end = threading.Event()
        self.held_domains: set[str] = set()
        library_manager = get_library_manager()
        load_from_crate = library_manager.load_from_crate

        def load_once_let_go(*, library_id: str, crate: LibraryCrate, **kwargs: Any) -> Any:
            self.thread_names.append(threading.current_thread().name)
            if self.held_domains.intersection(crate.domains):
                self.started.set()
                assert self.may_end.wait(timeout=30)
            return load_from_crate(library_id=library_id, crate=crate, **kwargs)

        mocker.patch.object(library_manager, "load_from_crate", side_effect=load_once_let_go)

    async def wait_for_a_held_load(self) -> None:
        assert await asyncio.to_thread(self.started.wait, 30)


@pytest.fixture
def held_loads(mocker: MockerFixture) -> Generator[_HeldLoads, None, None]:
    loads = _HeldLoads(mocker=mocker)
    yield loads
    loads.may_end.set()


@pytest.fixture
def cache() -> Generator[ConceptsLibraryCache, None, None]:
    own_cache = ConceptsLibraryCache(capacity=8)
    yield own_cache
    own_cache.release_idle()
    assert own_cache.held_library_ids() == []


@pytest.mark.asyncio(loop_scope="class")
class TestConceptsLibrariesOffTheEventLoop:
    async def test_the_library_is_loaded_in_the_method_derivation_pool_and_kept(
        self, held_loads: _HeldLoads, cache: ConceptsLibraryCache, mocker: MockerFixture
    ) -> None:
        mocker.patch.object(concepts_libraries, "CONCEPTS_LIBRARIES", cache)
        crate = _concepts_crate(domain_code="kept_receipts")
        async with typed_by_run_concepts(crate_fingerprint="another crate", concepts_crate=crate.model_dump(mode="json")):
            first_library_id = get_current_library_id_or_none()
            assert first_library_id is not None
            assert get_library_manager().is_crate_loaded(library_id=first_library_id, fingerprint=crate.fingerprint)
        assert get_current_library_id_or_none() != first_library_id
        async with typed_by_crate_concepts_off_loop(crate=crate):
            assert get_current_library_id_or_none() == first_library_id

        assert len(held_loads.thread_names) == 1
        assert held_loads.thread_names[0].startswith(METHOD_DERIVATION_THREADS.name)

    async def test_renders_of_the_same_concepts_wait_for_one_load(self, held_loads: _HeldLoads, cache: ConceptsLibraryCache) -> None:
        crate = _concepts_crate(domain_code="shared_receipts")
        held_loads.held_domains = {"shared_receipts"}

        async def hold() -> str:
            async with cache.library_for_off_loop(concepts_crate=crate) as library_id:
                return library_id

        # More renders than the pool has threads: those waiting for the load take none.
        renders = [asyncio.create_task(hold()) for _ in range(METHOD_DERIVATION_THREADS.max_workers * 2)]
        await held_loads.wait_for_a_held_load()
        await asyncio.sleep(0.05)
        # Meanwhile the event loop goes on, and so does a render of other concepts.
        async with cache.library_for_off_loop(concepts_crate=_concepts_crate(domain_code="other_receipts")) as other_library_id:
            assert other_library_id is not None
        held_loads.may_end.set()

        assert len(set(await asyncio.gather(*renders))) == 1
        assert len(held_loads.thread_names) == 2

    async def test_a_render_waits_for_no_method_load(self, cache: ConceptsLibraryCache) -> None:
        """A method's load may wait on a fetch, and the runs under way go on meanwhile."""
        method_loads_may_end = threading.Event()
        method_loads = [asyncio.create_task(run_method_load(method_loads_may_end.wait, 30)) for _ in range(METHOD_LOAD_THREADS.max_workers)]
        await asyncio.sleep(0.05)
        try:
            async with asyncio.timeout(10), cache.library_for_off_loop(concepts_crate=_concepts_crate(domain_code="prompt_receipts")) as library_id:
                assert cache.held_library_ids() == [library_id]
        finally:
            method_loads_may_end.set()
            await asyncio.gather(*method_loads)

    async def test_a_render_joins_the_load_under_way_whatever_else_the_pool_runs(self, held_loads: _HeldLoads, cache: ConceptsLibraryCache) -> None:
        crate = _concepts_crate(domain_code="joined_receipts")
        held_loads.held_domains = {"joined_receipts"}
        other_loads_may_end = threading.Event()

        async def hold() -> str:
            async with cache.library_for_off_loop(concepts_crate=crate) as library_id:
                return library_id

        loading_render = asyncio.create_task(hold())
        await held_loads.wait_for_a_held_load()
        # Other derivations take every thread left, and more of them wait for one.
        other_loads = [
            asyncio.create_task(run_method_derivation(other_loads_may_end.wait, 30)) for _ in range(METHOD_DERIVATION_THREADS.max_workers * 2)
        ]
        await asyncio.sleep(0.05)
        joining_render = asyncio.create_task(hold())
        await asyncio.sleep(0.05)
        held_loads.may_end.set()
        try:
            library_ids = await asyncio.wait_for(asyncio.gather(loading_render, joining_render), timeout=10)
        finally:
            other_loads_may_end.set()
            await asyncio.gather(*other_loads)

        assert library_ids[0] == library_ids[1]
        assert len(held_loads.thread_names) == 1

    async def test_a_render_cancelled_while_its_library_loads_holds_it_no_longer(self, held_loads: _HeldLoads, cache: ConceptsLibraryCache) -> None:
        crate = _concepts_crate(domain_code="cancelled_receipts")
        held_loads.held_domains = {"cancelled_receipts"}

        async def hold() -> str:
            async with cache.library_for_off_loop(concepts_crate=crate) as library_id:
                return library_id

        loading_render = asyncio.create_task(hold())
        await held_loads.wait_for_a_held_load()
        waiting_render = asyncio.create_task(hold())
        cancelled_waiting_render = asyncio.create_task(hold())
        await asyncio.sleep(0.05)
        loading_render.cancel()
        cancelled_waiting_render.cancel()
        await asyncio.sleep(0)
        held_loads.may_end.set()

        outcomes = await asyncio.gather(loading_render, waiting_render, cancelled_waiting_render, return_exceptions=True)

        assert isinstance(outcomes[0], asyncio.CancelledError)
        assert isinstance(outcomes[2], asyncio.CancelledError)
        # The render left finds the library kept, and once it ends no render holds it: the fixture releases it as idle.
        assert cache.held_library_ids() == [outcomes[1]]
        assert len(held_loads.thread_names) == 1

    async def test_a_load_that_fails_is_tried_again_by_the_render_waiting_for_it(self, mocker: MockerFixture, cache: ConceptsLibraryCache) -> None:
        crate = _concepts_crate(domain_code="retried_receipts")
        library_manager = get_library_manager()
        load_from_crate = library_manager.load_from_crate
        started = threading.Event()
        may_end = threading.Event()

        def fail_the_first_load(*, library_id: str, crate: LibraryCrate, **kwargs: Any) -> Any:
            if not started.is_set():
                started.set()
                assert may_end.wait(timeout=30)
                msg = "the first load fails"
                raise RuntimeError(msg)
            return load_from_crate(library_id=library_id, crate=crate, **kwargs)

        mocker.patch.object(library_manager, "load_from_crate", side_effect=fail_the_first_load)

        async def hold() -> str:
            async with cache.library_for_off_loop(concepts_crate=crate) as library_id:
                return library_id

        failing_render = asyncio.create_task(hold())
        assert await asyncio.to_thread(started.wait, 30)
        waiting_render = asyncio.create_task(hold())
        await asyncio.sleep(0.05)
        may_end.set()

        with pytest.raises(RuntimeError, match="the first load fails"):
            await failing_render
        library_id = await waiting_render
        assert cache.held_library_ids() == [library_id]
