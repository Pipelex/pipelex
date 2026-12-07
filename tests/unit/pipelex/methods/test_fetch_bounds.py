"""The bounds on fetching on a miss: failed fetches remembered, a count and a time per load, what a load would fetch, and the copies it keeps."""

from __future__ import annotations

import asyncio
import shutil
import threading
import time
from typing import TYPE_CHECKING

import pytest
from mthds.package.discovery import MANIFEST_FILENAME
from mthds.package.manifest.parser import parse_methods_toml

from pipelex.cli.installed_methods import find_method_by_full_address, install_method_package
from pipelex.libraries.method_load_threads import METHOD_LOAD_THREADS, run_method_load
from pipelex.methods.exceptions import MethodDependencyFetchError, MethodFetchError, MethodInstallError, MethodStructuresRefusedError
from pipelex.methods.fetch_on_miss import LoadFetches, addresses_to_fetch, defer_fetches, fetching_off_the_load, resolve_address_based_method
from pipelex.methods.fetching import FetchedMethodPackage
from pipelex.methods.method_ref import MethodRef, parse_method_ref
from pipelex.tools.misc.async_utils import WorkerThreads

if TYPE_CHECKING:
    from pathlib import Path

    from pytest_mock import MockerFixture

REPOSITORY_ADDRESS = "github.com/pipelex-tests/fom-methods"
FULL_ADDRESS = f"{REPOSITORY_ADDRESS}/scoring"
OTHER_ADDRESS = f"{REPOSITORY_ADDRESS}/ranking"

OTHER_MANIFEST = """\
[package]
name = "ranking"
address = "github.com/pipelex-tests/fom-methods"
version = "0.1.0"
description = "A second test package for the fetch bounds"
"""

MANIFEST = """\
[package]
name = "scoring"
address = "github.com/pipelex-tests/fom-methods"
version = "0.1.0"
description = "A test package for the fetch bounds"
"""


def _make_package_dir(base: Path, *, name: str = "fetched-pkg") -> Path:
    package_dir = base / name
    package_dir.mkdir(parents=True)
    (package_dir / MANIFEST_FILENAME).write_text(MANIFEST, encoding="utf-8")
    (package_dir / "scoring.mthds").write_text("# placeholder", encoding="utf-8")
    return package_dir


def _make_fetched(package_dir: Path) -> FetchedMethodPackage:
    return FetchedMethodPackage(
        ref=parse_method_ref(FULL_ADDRESS),
        full_address=FULL_ADDRESS,
        commit_sha="c" * 40,
        clone_dir=package_dir.parent,
        package_dir=package_dir,
        manifest=parse_methods_toml(MANIFEST),
    )


def _make_other_fetched(base: Path) -> FetchedMethodPackage:
    package_dir = base / "other-fetched-pkg"
    package_dir.mkdir(parents=True)
    (package_dir / MANIFEST_FILENAME).write_text(OTHER_MANIFEST, encoding="utf-8")
    (package_dir / "ranking.mthds").write_text("# placeholder", encoding="utf-8")
    return FetchedMethodPackage(
        ref=parse_method_ref(OTHER_ADDRESS),
        full_address=OTHER_ADDRESS,
        commit_sha="d" * 40,
        clone_dir=base,
        package_dir=package_dir,
        manifest=parse_methods_toml(OTHER_MANIFEST),
    )


@pytest.fixture(name="isolated_methods_dirs")
def isolated_methods_dirs_fixture(tmp_path: Path, mocker: MockerFixture) -> Path:
    global_dir = tmp_path / "global-methods"
    mocker.patch("pipelex.cli.installed_methods.GLOBAL_METHODS_DIR", global_dir)
    mocker.patch("pipelex.cli.installed_methods.PROJECT_METHODS_DIR", tmp_path / "project-methods")
    return global_dir


class TestFetchBounds:
    @pytest.mark.usefixtures("isolated_methods_dirs")
    def test_a_failed_fetch_is_not_tried_again_at_once(self, mocker: MockerFixture) -> None:
        """A reference whose fetch just failed is answered with that failure, the fetch not run again."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", side_effect=MethodFetchError("repository not found"))

        with pytest.raises(MethodDependencyFetchError, match="repository not found"):
            resolve_address_based_method(full_address=FULL_ADDRESS)
        with pytest.raises(MethodDependencyFetchError, match="repository not found") as second_info:
            resolve_address_based_method(full_address=FULL_ADDRESS)

        assert fetch_mock.call_count == 1
        assert "fetches it again 60 seconds after the failed fetch" in str(second_info.value)

    @pytest.mark.usefixtures("isolated_methods_dirs")
    def test_a_failed_fetch_is_tried_again_once_its_time_has_passed(self, mocker: MockerFixture) -> None:
        """Past the retry time, the reference is fetched again."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        mocker.patch("pipelex.methods.fetch_on_miss.FAILED_FETCH_RETRY_SECONDS", 0)
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", side_effect=MethodFetchError("repository not found"))

        for _attempt in range(2):
            with pytest.raises(MethodDependencyFetchError):
                resolve_address_based_method(full_address=FULL_ADDRESS)

        assert fetch_mock.call_count == 2

    def test_a_load_fetches_no_more_than_its_count(self, mocker: MockerFixture) -> None:
        """Past the count one load fetches, the next fetch of the load is refused."""
        mocker.patch("pipelex.methods.fetch_on_miss.MAX_FETCHES_PER_LOAD", 1)
        load_fetches = LoadFetches()
        load_fetches.claim(ref=parse_method_ref(FULL_ADDRESS))

        with pytest.raises(MethodDependencyFetchError, match="as many as one load fetches"):
            load_fetches.claim(ref=parse_method_ref("github.com/pipelex-tests/fom-methods/other"))

    def test_a_load_fetches_no_longer_than_its_time(self, mocker: MockerFixture) -> None:
        """Once the load's time for fetching has run out, its next fetch is refused."""
        mocker.patch("pipelex.methods.fetch_on_miss.LOAD_FETCH_SECONDS", 10)
        mocker.patch("pipelex.methods.fetch_on_miss.monotonic", side_effect=[100.0, 111.0])
        load_fetches = LoadFetches()
        load_fetches.claim(ref=parse_method_ref(FULL_ADDRESS))

        with pytest.raises(MethodDependencyFetchError, match="spent its 10 seconds of fetching"):
            load_fetches.claim(ref=parse_method_ref("github.com/pipelex-tests/fom-methods/other"))

    def test_addresses_to_fetch_lists_only_what_nothing_answers(self, isolated_methods_dirs: Path, tmp_path: Path, mocker: MockerFixture) -> None:
        """An installed package, an address that is not fetchable and a second tag of one address are not fetches."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        install_method_package(package_dir=_make_package_dir(tmp_path), name="scoring", methods_dir=isolated_methods_dirs)
        other_address = "github.com/pipelex-tests/fom-methods/other"

        to_fetch = addresses_to_fetch(
            full_addresses=[FULL_ADDRESS, "example.com/foo/bar", f"{other_address}@v1.0.0", f"{other_address}@v2.0.0"],
        )

        assert to_fetch == [f"{other_address}@v1.0.0"]

    @pytest.mark.usefixtures("isolated_methods_dirs")
    def test_addresses_to_fetch_is_empty_when_fetching_is_off(self, mocker: MockerFixture) -> None:
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=False)

        assert addresses_to_fetch(full_addresses=[FULL_ADDRESS]) == []

    @pytest.mark.usefixtures("isolated_methods_dirs")
    def test_a_failed_fetch_answers_only_its_tag_as_written(self, mocker: MockerFixture) -> None:
        """Git tags are case-sensitive: the failure of one tag is not the answer for the same tag in another case."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", side_effect=MethodFetchError("tag not found"))

        for full_address in (f"{FULL_ADDRESS}@v1.0.0-RC", f"{FULL_ADDRESS}@v1.0.0-rc"):
            with pytest.raises(MethodDependencyFetchError):
                resolve_address_based_method(full_address=full_address)

        assert fetch_mock.call_count == 2

    @pytest.mark.usefixtures("isolated_methods_dirs")
    def test_a_refused_package_is_not_fetched_again_at_once(self, mocker: MockerFixture) -> None:
        """A package refused for its structure classes is refused again, with the same error, without a second fetch."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        fetch_mock = mocker.patch(
            "pipelex.methods.fetch_on_miss.fetch_method_package", side_effect=MethodStructuresRefusedError("structure classes refused")
        )

        for _attempt in range(2):
            with pytest.raises(MethodStructuresRefusedError, match="structure classes refused"):
                resolve_address_based_method(full_address=FULL_ADDRESS)

        assert fetch_mock.call_count == 1

    @pytest.mark.usefixtures("isolated_methods_dirs")
    def test_a_package_that_could_not_be_installed_is_not_fetched_again_at_once(self, tmp_path: Path, mocker: MockerFixture) -> None:
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", return_value=_make_fetched(_make_package_dir(tmp_path)))
        mocker.patch("pipelex.methods.fetch_on_miss.install_method_package", side_effect=MethodInstallError("install target occupied"))

        for _attempt in range(2):
            with pytest.raises(MethodInstallError, match="install target occupied"):
                resolve_address_based_method(full_address=FULL_ADDRESS)

        assert fetch_mock.call_count == 1

    def test_a_package_installed_while_the_load_waited_is_not_fetched(
        self, isolated_methods_dirs: Path, tmp_path: Path, mocker: MockerFixture
    ) -> None:
        """A load that misses, then finds the package installed by another load once it holds its fetch slot, uses it."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        install_method_package(package_dir=_make_package_dir(tmp_path), name="scoring", methods_dir=isolated_methods_dirs)
        installed = find_method_by_full_address(FULL_ADDRESS)
        mocker.patch("pipelex.methods.fetch_on_miss.find_method_by_full_address", side_effect=[None, installed])
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package")

        resolved = resolve_address_based_method(full_address=FULL_ADDRESS)

        assert resolved == installed
        fetch_mock.assert_not_called()

    @pytest.mark.usefixtures("isolated_methods_dirs")
    def test_a_load_waits_for_a_fetch_slot_no_longer_than_its_time(self, mocker: MockerFixture) -> None:
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        mocker.patch("pipelex.methods.fetch_on_miss.LOAD_FETCH_SECONDS", 0.05)
        busy_slots = threading.BoundedSemaphore(1)
        busy_slots.acquire()
        mocker.patch("pipelex.methods.fetch_on_miss._FETCH_SLOTS", busy_slots)
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package")

        with pytest.raises(MethodDependencyFetchError, match="seconds of fetching"):
            resolve_address_based_method(full_address=FULL_ADDRESS, load_fetches=LoadFetches())

        fetch_mock.assert_not_called()

    def test_addresses_to_fetch_skips_a_failed_fetch_and_keeps_installed_copies(
        self, isolated_methods_dirs: Path, tmp_path: Path, mocker: MockerFixture
    ) -> None:
        """A reference whose fetch just failed is answered by that failure, not a fetch; an installed copy is kept for the load."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", side_effect=MethodFetchError("repository not found"))
        failed_address = "github.com/pipelex-tests/fom-methods/other"
        with pytest.raises(MethodDependencyFetchError):
            resolve_address_based_method(full_address=failed_address)
        installed = install_method_package(package_dir=_make_package_dir(tmp_path), name="scoring", methods_dir=isolated_methods_dirs)
        load_fetches = LoadFetches()

        to_fetch = addresses_to_fetch(full_addresses=[failed_address, FULL_ADDRESS], load_fetches=load_fetches)

        assert to_fetch == []
        assert load_fetches.relied_on_copies == {installed.path}

    def test_a_fetch_keeps_the_copies_its_load_relies_on(self, isolated_methods_dirs: Path, tmp_path: Path, mocker: MockerFixture) -> None:
        """After installing, the bound on the store spares the new copy and every copy the same load resolves to."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", return_value=_make_fetched(_make_package_dir(tmp_path)))
        bound_mock = mocker.patch("pipelex.methods.fetch_on_miss.bound_fetched_copies")
        relied_on = tmp_path / "relied-on-copy"
        load_fetches = LoadFetches()
        load_fetches.rely_on(method_dir=relied_on)

        installed = resolve_address_based_method(full_address=FULL_ADDRESS, load_fetches=load_fetches)

        bound_mock.assert_called_once_with(store_root=installed.path.parent, keep={installed.path, relied_on})
        assert installed.path.parent == isolated_methods_dirs.resolve()


@pytest.mark.usefixtures("isolated_methods_dirs")
class TestFetchesOffTheLoad:
    @pytest.mark.asyncio
    async def test_a_load_gives_its_thread_back_while_its_package_is_fetched(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """Under `fetching_off_the_load`, the load stops before it fetches, the fetch runs in the fetch pool, and the load runs again."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        events: list[tuple[str, str]] = []
        fetched = _make_fetched(_make_package_dir(tmp_path))

        def fetch_noting_the_thread(**_kwargs: object) -> FetchedMethodPackage:
            events.append(("fetch", threading.current_thread().name))
            return fetched

        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", side_effect=fetch_noting_the_thread)

        def load() -> Path:
            events.append(("load", threading.current_thread().name))
            to_fetch = addresses_to_fetch(full_addresses=[FULL_ADDRESS])
            defer_fetches(full_addresses=to_fetch, extra_search_dirs=None, load_fetches=LoadFetches())
            return resolve_address_based_method(full_address=FULL_ADDRESS).path

        resolved_path = await fetching_off_the_load(load=lambda: run_method_load(load))

        assert [event for event, _thread in events] == ["load", "fetch", "load"]
        assert events[0][1].startswith(METHOD_LOAD_THREADS.name)
        assert events[1][1].startswith("pipelex-fetch-on-miss")
        assert (resolved_path / "scoring.mthds").is_file()
        assert fetch_mock.call_count == 1

    @pytest.mark.asyncio
    async def test_a_failed_fetch_answers_the_load_that_runs_again(self, mocker: MockerFixture) -> None:
        """A fetch handed out and failed is not made again: the load running again gets its error, as its own fetch would raise it."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", side_effect=MethodFetchError("The clone failed."))
        attempts: list[str] = []

        def load() -> Path:
            attempts.append(threading.current_thread().name)
            return resolve_address_based_method(full_address=FULL_ADDRESS).path

        with pytest.raises(MethodDependencyFetchError) as exc_info:
            await fetching_off_the_load(load=lambda: run_method_load(load))

        assert len(attempts) == 2
        assert fetch_mock.call_count == 1
        assert "The clone failed." in str(exc_info.value)
        assert "fetches it again" not in str(exc_info.value)

    def test_a_load_outside_the_boundary_fetches_itself(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """With no `fetching_off_the_load` around it, handing fetches out does nothing and the load fetches on its own thread."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", return_value=_make_fetched(_make_package_dir(tmp_path)))

        defer_fetches(full_addresses=[FULL_ADDRESS], extra_search_dirs=None, load_fetches=LoadFetches())
        resolved = resolve_address_based_method(full_address=FULL_ADDRESS)

        assert (resolved.path / "scoring.mthds").is_file()

    @pytest.mark.asyncio
    async def test_a_fetch_that_started_in_time_answers_with_what_it_did(self, mocker: MockerFixture) -> None:
        """A fetch that starts within the load's time runs to its end, past that time too, and the load gets its own error."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        mocker.patch("pipelex.methods.fetch_on_miss.LOAD_FETCH_SECONDS", 0.1)

        def slow_failing_fetch(**_kwargs: object) -> FetchedMethodPackage:
            time.sleep(0.3)
            msg = "The repository is not there."
            raise MethodFetchError(msg)

        mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", side_effect=slow_failing_fetch)

        def load() -> Path:
            return resolve_address_based_method(full_address=FULL_ADDRESS).path

        with pytest.raises(MethodDependencyFetchError) as exc_info:
            await fetching_off_the_load(load=lambda: run_method_load(load))

        assert "The repository is not there." in str(exc_info.value)
        assert "seconds of fetching" not in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_a_fetch_still_waiting_for_its_turn_when_the_time_runs_out_is_withdrawn(self, mocker: MockerFixture) -> None:
        """A fetch the pool has not started within the load's time never runs, and the load is told its time ran out."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        mocker.patch("pipelex.methods.fetch_on_miss.LOAD_FETCH_SECONDS", 0.1)
        one_thread_pool = WorkerThreads(name="pipelex-test-fetch-pool", max_workers=1)
        mocker.patch("pipelex.methods.fetch_on_miss._FETCH_THREADS", one_thread_pool)
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package")
        pool_released = threading.Event()
        holding_the_pool = asyncio.ensure_future(one_thread_pool.run(pool_released.wait, 5))

        def load() -> Path:
            return resolve_address_based_method(full_address=FULL_ADDRESS).path

        try:
            with pytest.raises(MethodDependencyFetchError, match="seconds of fetching"):
                await fetching_off_the_load(load=lambda: run_method_load(load))
        finally:
            pool_released.set()
            await holding_the_pool

        fetch_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_cancelled_load_waits_for_the_fetch_its_thread_started(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """A caller cancelled while its package is fetched ends only once the fetch has, as a call to the pool does."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        fetched = _make_fetched(_make_package_dir(tmp_path))
        fetch_started = threading.Event()
        fetch_ended = threading.Event()

        def slow_fetch(**_kwargs: object) -> FetchedMethodPackage:
            fetch_started.set()
            time.sleep(0.3)
            fetch_ended.set()
            return fetched

        mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", side_effect=slow_fetch)

        def load() -> Path:
            return resolve_address_based_method(full_address=FULL_ADDRESS).path

        loading = asyncio.ensure_future(fetching_off_the_load(load=lambda: run_method_load(load)))
        assert await asyncio.to_thread(fetch_started.wait, 5)
        loading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await loading

        assert fetch_ended.is_set()

    @pytest.mark.asyncio
    async def test_a_package_at_the_root_of_its_repository_is_fetched_once(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """A package referenced by its repository's address alone is answered, when the load runs again, by the copy its fetch installed."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        package_dir = _make_package_dir(tmp_path)
        root_fetched = FetchedMethodPackage(
            ref=parse_method_ref(REPOSITORY_ADDRESS),
            full_address=REPOSITORY_ADDRESS,
            commit_sha="c" * 40,
            clone_dir=package_dir.parent,
            package_dir=package_dir,
            manifest=parse_methods_toml(MANIFEST),
        )
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", return_value=root_fetched)
        load_threads: list[str] = []

        def load() -> Path:
            load_threads.append(threading.current_thread().name)
            return resolve_address_based_method(full_address=REPOSITORY_ADDRESS).path

        resolved_path = await fetching_off_the_load(load=lambda: run_method_load(load))

        assert (resolved_path / "scoring.mthds").is_file()
        assert fetch_mock.call_count == 1
        assert len(load_threads) == 2

    @pytest.mark.asyncio
    async def test_a_fetched_copy_removed_before_the_load_runs_again_is_fetched_again(
        self, isolated_methods_dirs: Path, tmp_path: Path, mocker: MockerFixture
    ) -> None:
        """A copy the store's bound removed between the load's attempts is not handed to the load: its package is fetched again."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        package_dir = _make_package_dir(tmp_path)
        root_fetched = FetchedMethodPackage(
            ref=parse_method_ref(REPOSITORY_ADDRESS),
            full_address=REPOSITORY_ADDRESS,
            commit_sha="c" * 40,
            clone_dir=package_dir.parent,
            package_dir=package_dir,
            manifest=parse_methods_toml(MANIFEST),
        )
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", return_value=root_fetched)
        attempts: list[int] = []

        def load() -> Path:
            attempts.append(len(attempts))
            if len(attempts) == 2:
                shutil.rmtree(isolated_methods_dirs / "scoring")
            return resolve_address_based_method(full_address=REPOSITORY_ADDRESS).path

        resolved_path = await fetching_off_the_load(load=lambda: run_method_load(load))

        assert (resolved_path / "scoring.mthds").is_file()
        assert fetch_mock.call_count == 2
        assert len(attempts) == 3

    @pytest.mark.asyncio
    async def test_each_batch_of_a_load_keeps_its_own_count_of_fetches(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """Two batches of one load each fetch up to the count one load fetches, as each did on its own thread."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        mocker.patch("pipelex.methods.fetch_on_miss.MAX_FETCHES_PER_LOAD", 1)
        fetched_by_address = {
            FULL_ADDRESS: _make_fetched(_make_package_dir(tmp_path)),
            OTHER_ADDRESS: _make_other_fetched(tmp_path),
        }

        def fetch_by_address(*, ref: MethodRef, **_kwargs: object) -> FetchedMethodPackage:
            return fetched_by_address[ref.address]

        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", side_effect=fetch_by_address)

        def load() -> list[Path]:
            paths: list[Path] = []
            for full_address in (FULL_ADDRESS, OTHER_ADDRESS):
                load_fetches = LoadFetches(batch=frozenset([full_address]))
                to_fetch = addresses_to_fetch(full_addresses=[full_address], load_fetches=load_fetches)
                defer_fetches(full_addresses=to_fetch, extra_search_dirs=None, load_fetches=load_fetches)
                paths.append(resolve_address_based_method(full_address=full_address, load_fetches=load_fetches).path)
            return paths

        resolved_paths = await fetching_off_the_load(load=lambda: run_method_load(load))

        assert [(path / f"{path.name}.mthds").is_file() for path in resolved_paths] == [True, True]
        assert fetch_mock.call_count == 2

    @pytest.mark.asyncio
    async def test_a_load_on_a_loop_that_takes_no_thread_callbacks_fetches_itself(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """On a loop such as a Temporal workflow's, the load runs once and fetches on its own thread, as it always did there."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        mocker.patch("pipelex.methods.fetch_on_miss.loop_takes_callbacks_from_other_threads", return_value=False)
        fetch_threads: list[str] = []

        def fetch_noting_the_thread(**_kwargs: object) -> FetchedMethodPackage:
            fetch_threads.append(threading.current_thread().name)
            return _make_fetched(_make_package_dir(tmp_path))

        mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", side_effect=fetch_noting_the_thread)
        load_threads: list[str] = []

        def load() -> Path:
            load_threads.append(threading.current_thread().name)
            defer_fetches(full_addresses=[FULL_ADDRESS], extra_search_dirs=None, load_fetches=LoadFetches())
            return resolve_address_based_method(full_address=FULL_ADDRESS).path

        await fetching_off_the_load(load=lambda: run_method_load(load))

        assert len(load_threads) == 1
        assert fetch_threads == load_threads
