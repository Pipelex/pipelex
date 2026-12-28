"""How the fetches on a miss of several callers share the process: whose turn comes next, what the work policy is told, and what a
repository that could not be fetched answers.
"""

from __future__ import annotations

import asyncio
import threading
from typing import TYPE_CHECKING

import pytest
from mthds.package.discovery import MANIFEST_FILENAME
from mthds.package.manifest.parser import parse_methods_toml

from pipelex.libraries.method_load_threads import run_method_load
from pipelex.methods.exceptions import MethodDependencyFetchError, MethodFetchError
from pipelex.methods.fetch_on_miss import LoadFetches, addresses_to_fetch, defer_fetches, fetching_off_the_load, resolve_address_based_method
from pipelex.methods.fetch_turns import FetchTurns
from pipelex.methods.fetching import FetchedMethodPackage
from pipelex.system.caller_identity import CallerIdentity, scoped_caller_identity
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.work_policy import WorkMeasure, WorkPlace, WorkRefusal, WorkRequest, work_policy_slot

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from pathlib import Path

    from pytest_mock import MockerFixture

    from pipelex.methods.method_ref import MethodRef

REPOSITORY_ADDRESS = "github.com/pipelex-tests/fom-shares"
WAIT_SECONDS = 30
BUSY = CallerIdentity(user_id="busy")
OTHER = CallerIdentity(user_id="other")


def _fetched(*, ref: MethodRef, base: Path) -> FetchedMethodPackage:
    """What a fetch of `ref` leaves: a package of the name the reference ends with."""
    name = ref.address.rsplit("/", maxsplit=1)[-1]
    package_dir = base / name
    package_dir.mkdir(parents=True)
    manifest = f'[package]\nname = "{name}"\naddress = "{REPOSITORY_ADDRESS}"\nversion = "0.1.0"\ndescription = "A test package."\n'
    (package_dir / MANIFEST_FILENAME).write_text(manifest, encoding="utf-8")
    (package_dir / f"{name}.mthds").write_text("# placeholder", encoding="utf-8")
    return FetchedMethodPackage(
        ref=ref, full_address=ref.address, commit_sha="c" * 40, clone_dir=base, package_dir=package_dir, manifest=parse_methods_toml(manifest)
    )


@pytest.fixture(name="refuse_queue_past_one")
def refuse_queue_past_one_fixture() -> Generator[list[WorkRequest], None, None]:
    """A policy that lets one caller have one fetch at a time."""
    asked: list[WorkRequest] = []

    def policy(request: WorkRequest, /) -> WorkRefusal | None:
        asked.append(request)
        if request.place == WorkPlace.METHOD_FETCH_QUEUE and request.amounts[WorkMeasure.ITEMS] > 1:
            return WorkRefusal(reason="You already have a package being fetched.", advice="Wait for it to end.")
        return None

    work_policy_slot.install(policy=policy)
    yield asked
    work_policy_slot.reset()


@pytest.mark.usefixtures("isolated_methods_dirs")
class TestFetchShares:
    @pytest.mark.asyncio
    async def test_a_caller_with_fetches_waiting_does_not_hold_back_another(self, mocker: MockerFixture) -> None:
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        turns = FetchTurns(max_running=2)
        mocker.patch("pipelex.methods.fetch_on_miss._FETCH_TURNS", turns)
        released = {name: threading.Event() for name in ("busy_one", "busy_two", "busy_three", "other_one")}
        started_names: list[str] = []

        def fetch(*, ref: MethodRef, dest_dir: Path, **_kwargs: object) -> FetchedMethodPackage:
            name = ref.address.rsplit("/", maxsplit=1)[-1]
            started_names.append(name)
            assert released[name].wait(WAIT_SECONDS)
            return _fetched(ref=ref, base=dest_dir)

        mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", side_effect=fetch)

        async def load(*, name: str, caller: CallerIdentity) -> None:
            with scoped_caller_identity(caller_identity=caller):
                await fetching_off_the_load(
                    load=lambda: run_method_load(lambda: resolve_address_based_method(full_address=f"{REPOSITORY_ADDRESS}/{name}"))
                )

        async def wait_until(condition: Callable[[], bool]) -> None:
            for _poll in range(WAIT_SECONDS * 100):
                if condition():
                    return
                await asyncio.sleep(0.01)
            msg = "the condition never held"
            raise AssertionError(msg)

        def fetch_count(caller: CallerIdentity) -> int:
            probe = turns.ask(caller_id=caller.user_id)
            turns.end(turn=probe)
            return probe.caller_fetch_count - 1

        loads: list[asyncio.Task[None]] = []
        for name in ("busy_one", "busy_two", "busy_three"):
            loads.append(asyncio.create_task(load(name=name, caller=BUSY)))
            await wait_until(lambda: fetch_count(BUSY) == len(loads))
        loads.append(asyncio.create_task(load(name="other_one", caller=OTHER)))
        await wait_until(lambda: fetch_count(OTHER) == 1 and len(started_names) == 2)

        released["busy_one"].set()
        await wait_until(lambda: len(started_names) == 3)
        for release in released.values():
            release.set()
        await asyncio.wait_for(asyncio.gather(*loads), timeout=WAIT_SECONDS)

        # The turn that freed went to the caller with none, though the busy one had asked for its third fetch first.
        assert started_names == ["busy_one", "busy_two", "other_one", "busy_three"]

    @pytest.mark.asyncio
    async def test_a_refused_fetch_reaches_its_load_and_is_not_remembered(
        self, mocker: MockerFixture, refuse_queue_past_one: list[WorkRequest]
    ) -> None:
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        turns = FetchTurns(max_running=2)
        mocker.patch("pipelex.methods.fetch_on_miss._FETCH_TURNS", turns)

        def fetch(*, ref: MethodRef, dest_dir: Path, **_kwargs: object) -> FetchedMethodPackage:
            return _fetched(ref=ref, base=dest_dir)

        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", side_effect=fetch)
        address = f"{REPOSITORY_ADDRESS}/scoring"

        async def load() -> Path:
            with scoped_caller_identity(caller_identity=BUSY):
                return await fetching_off_the_load(load=lambda: run_method_load(lambda: resolve_address_based_method(full_address=address).path))

        running = turns.ask(caller_id=BUSY.user_id)
        with pytest.raises(WorkRefusedError, match="Wait for it to end"):
            await load()
        fetch_mock.assert_not_called()
        turns.end(turn=running)

        assert (await load() / "scoring.mthds").is_file()
        queue_requests = [request for request in refuse_queue_past_one if request.place == WorkPlace.METHOD_FETCH_QUEUE]
        assert [request.amounts[WorkMeasure.ITEMS] for request in queue_requests] == [2, 1]
        assert all(request.caller_identity == BUSY for request in queue_requests)
        # Both fetches gave their turn back.
        assert turns.ask(caller_id=BUSY.user_id).caller_fetch_count == 1

    def test_a_repository_that_cannot_be_fetched_answers_every_package_of_it_at_that_tag(self, mocker: MockerFixture) -> None:
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        failure = MethodFetchError("Failed to fetch it").for_whole_repository(reason="Timed out trying to clone it within 120 seconds")
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", side_effect=failure)

        with pytest.raises(MethodDependencyFetchError):
            resolve_address_based_method(full_address=f"{REPOSITORY_ADDRESS}/scoring")
        with pytest.raises(MethodDependencyFetchError) as exc_info:
            resolve_address_based_method(full_address=f"{REPOSITORY_ADDRESS.upper().replace('GITHUB.COM', 'github.com')}/ranking")

        assert fetch_mock.call_count == 1
        message = str(exc_info.value)
        assert "/ranking' is referenced but not installed" in message
        assert "its repository could not be fetched a moment ago: Timed out trying to clone it within 120 seconds" in message
        assert "fetches it again 60 seconds after" in message
        assert addresses_to_fetch(full_addresses=[f"{REPOSITORY_ADDRESS}/sorting"]).missing == []

    @pytest.mark.parametrize(("at_every_tag", "expected_fetches"), [(True, 1), (False, 2)])
    def test_a_repository_that_does_not_answer_is_not_asked_again_at_another_tag(
        self, mocker: MockerFixture, at_every_tag: bool, expected_fetches: int
    ) -> None:
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        failure = MethodFetchError("Failed to fetch it").for_whole_repository(reason="it did not answer", at_every_tag=at_every_tag)
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", side_effect=failure)

        for tag in ("v0.1.0", "v0.2.0"):
            with pytest.raises(MethodDependencyFetchError):
                resolve_address_based_method(full_address=f"{REPOSITORY_ADDRESS}/scoring@{tag}")

        assert fetch_mock.call_count == expected_fetches

    @pytest.mark.asyncio
    async def test_a_load_with_a_refused_package_fetches_none_after_it(self, mocker: MockerFixture) -> None:
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        refusal = WorkRefusedError(
            "Refused. Use a smaller one.", place=WorkPlace.METHOD_PACKAGE_FETCH, reason="The package is large.", advice="Use a smaller one."
        )
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", side_effect=refusal)
        addresses = [f"{REPOSITORY_ADDRESS}/{name}" for name in ("scoring", "ranking", "sorting")]

        def load_missing() -> None:
            defer_fetches(full_addresses=addresses, extra_search_dirs=None, load_fetches=LoadFetches())

        with pytest.raises(WorkRefusedError, match="Use a smaller one"):
            await fetching_off_the_load(load=lambda: run_method_load(load_missing))

        assert fetch_mock.call_count == 1

    def test_a_failure_of_one_package_answers_no_other(self, mocker: MockerFixture) -> None:
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", side_effect=MethodFetchError("This package cannot be read."))

        for name in ("scoring", "ranking"):
            with pytest.raises(MethodDependencyFetchError, match="cannot be read"):
                resolve_address_based_method(full_address=f"{REPOSITORY_ADDRESS}/{name}")

        assert fetch_mock.call_count == 2
