"""The work policy: the question costly work asks before it is done, and what a plugin's answer does to it."""

import asyncio
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor

import pytest
from mthds.protocol.problem.registry import RetryVerdict
from pytest_mock import MockerFixture

from pipelex.errors.error_codes import error_code_spec
from pipelex.errors.problem import ProblemView
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.validate_bundle_translation import translate_to_validate_bundle_error
from pipelex.system.caller_identity import CallerIdentity, scoped_caller_identity
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.work_policy import (
    WorkMeasure,
    WorkPlace,
    WorkRefusal,
    WorkRequest,
    check_work,
    has_work_policy,
    is_work_policy_askable,
    scoped_run_work_policy,
    work_policy_slot,
)

_ALICE = CallerIdentity(user_id="user-alice", extras={"organization": "org_acme"})
_BOB = CallerIdentity(user_id="user-bob")
_REFUSAL = WorkRefusal(reason="A package may hold at most 10 files here.", advice="Remove files from the package.")


class RecordingPolicy:
    """A policy that keeps every request it receives and refuses more than ten items."""

    def __init__(self) -> None:
        self.requests: list[WorkRequest] = []

    def __call__(self, request: WorkRequest, /) -> WorkRefusal | None:
        self.requests.append(request)
        return _REFUSAL if request.amounts.get(WorkMeasure.ITEMS, 0) > 10 else None


@pytest.fixture
def policy() -> Generator[RecordingPolicy, None, None]:
    recording_policy = RecordingPolicy()
    previous = work_policy_slot.current()
    work_policy_slot.install(policy=recording_policy)
    yield recording_policy
    if previous is None:
        work_policy_slot.reset()
    else:
        work_policy_slot.install(policy=previous)


def _ask(*, items: int, caller_identity: CallerIdentity | None = None) -> None:
    check_work(place=WorkPlace.METHOD_PACKAGE_FETCH, amounts={WorkMeasure.ITEMS: items}, caller_identity=caller_identity)


class TestWorkPolicy:
    def test_every_question_passes_when_no_plugin_answers(self) -> None:
        assert has_work_policy() is False
        _ask(items=10**12)

    def test_the_policy_receives_the_place_the_amounts_and_the_caller(self, policy: RecordingPolicy) -> None:
        with scoped_caller_identity(caller_identity=_ALICE):
            _ask(items=10)

        assert has_work_policy() is True
        assert policy.requests == [WorkRequest(place=WorkPlace.METHOD_PACKAGE_FETCH, amounts={WorkMeasure.ITEMS: 10}, caller_identity=_ALICE)]

    def test_a_caller_the_place_names_wins_over_the_ambient_one(self, policy: RecordingPolicy) -> None:
        with scoped_caller_identity(caller_identity=_ALICE):
            _ask(items=1, caller_identity=_BOB)
        _ask(items=1)

        assert [request.caller_identity for request in policy.requests] == [_BOB, None]

    def test_a_refusal_is_a_coded_error_stating_the_reason_and_the_advice(self, policy: RecordingPolicy) -> None:
        with pytest.raises(WorkRefusedError) as exc_info:
            _ask(items=11)

        assert len(policy.requests) == 1
        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == PipelexErrorCode.DEPLOYMENT_WORK_REFUSED
        assert error_code_spec(PipelexErrorCode.DEPLOYMENT_WORK_REFUSED).status == 422
        assert problem.retry == RetryVerdict.NO
        assert problem.params is not None
        assert problem.params.model_dump(exclude_none=True) == {"place": "method_package_fetch", "reason": _REFUSAL.reason, "advice": _REFUSAL.advice}
        assert problem.detail is not None
        assert _REFUSAL.reason in problem.detail
        assert _REFUSAL.advice in problem.detail

    def test_a_fault_of_the_policy_reaches_the_place_as_it_is(self) -> None:
        def broken_policy(_request: WorkRequest, /) -> WorkRefusal | None:
            msg = "the policy is broken"
            raise KeyError(msg)

        previous = work_policy_slot.current()
        work_policy_slot.install(policy=broken_policy)
        try:
            with pytest.raises(KeyError, match="the policy is broken"):
                _ask(items=1)
        finally:
            work_policy_slot.reset()
            if previous is not None:
                work_policy_slot.install(policy=previous)

    @pytest.mark.asyncio
    async def test_the_caller_follows_the_question_into_tasks_and_worker_threads(self, policy: RecordingPolicy) -> None:
        async def ask_in_a_task() -> None:
            await asyncio.sleep(0)
            _ask(items=2)

        with scoped_caller_identity(caller_identity=_ALICE):
            await asyncio.create_task(ask_in_a_task())
            await asyncio.to_thread(_ask, items=3)
            with pytest.raises(WorkRefusedError):
                await asyncio.to_thread(_ask, items=11)

        assert [request.caller_identity for request in policy.requests] == [_ALICE, _ALICE, _ALICE]

    def test_a_bare_executor_asks_the_same_policy_with_the_caller_the_place_names(self, policy: RecordingPolicy) -> None:
        with scoped_caller_identity(caller_identity=_ALICE), ThreadPoolExecutor(max_workers=1) as executor:
            executor.submit(_ask, items=1, caller_identity=_ALICE).result()

        assert policy.requests[0].caller_identity == _ALICE

    @pytest.mark.usefixtures("policy")
    def test_a_refusal_while_a_method_loads_is_an_item_of_the_invalid_verdict(self) -> None:
        with pytest.raises(ValidateBundleError) as exc_info, translate_to_validate_bundle_error():
            _ask(items=11)

        items = exc_info.value.to_problem(view=ProblemView.CALLER).errors
        assert items is not None
        assert len(items) == 1
        item_text = items[0].model_dump_json()
        assert _REFUSAL.reason in item_text
        assert _REFUSAL.advice in item_text

    def test_workflow_code_asks_the_policy_its_run_carries_and_never_the_process(self, policy: RecordingPolicy, mocker: MockerFixture) -> None:
        run_policy = RecordingPolicy()
        mocker.patch("pipelex.system.work_policy.get_workflow_execution", return_value=mocker.MagicMock())

        with scoped_run_work_policy(policy=run_policy):
            assert is_work_policy_askable() is True
            _ask(items=10)
            with pytest.raises(WorkRefusedError):
                _ask(items=11)

        assert [request.amounts[WorkMeasure.ITEMS] for request in run_policy.requests] == [10, 11]
        assert policy.requests == []

    def test_workflow_code_never_asks_the_policy_of_its_process(self, policy: RecordingPolicy, mocker: MockerFixture) -> None:
        mocker.patch("pipelex.system.work_policy.get_workflow_execution", return_value=mocker.MagicMock())

        assert is_work_policy_askable() is False
        _ask(items=11)

        assert policy.requests == []

    def test_a_run_policy_answers_workflow_code_in_a_process_that_holds_none(self, mocker: MockerFixture) -> None:
        mocker.patch("pipelex.system.work_policy.get_workflow_execution", return_value=mocker.MagicMock())

        with scoped_run_work_policy(policy=RecordingPolicy()), pytest.raises(WorkRefusedError):
            _ask(items=11)
        assert is_work_policy_askable() is False

    def test_outside_workflow_code_the_process_answers_whatever_a_run_carries(self, policy: RecordingPolicy) -> None:
        run_policy = RecordingPolicy()

        with scoped_run_work_policy(policy=run_policy):
            _ask(items=1)

        assert len(policy.requests) == 1
        assert run_policy.requests == []

    @pytest.mark.asyncio
    async def test_the_tasks_of_a_run_ask_its_policy_and_those_of_another_run_do_not(self, mocker: MockerFixture) -> None:
        mocker.patch("pipelex.system.work_policy.get_workflow_execution", return_value=mocker.MagicMock())
        run_policies = [RecordingPolicy(), RecordingPolicy()]

        async def ask_from_a_run(*, run_policy: RecordingPolicy, items: int) -> None:
            async def ask_in_a_branch() -> None:
                await asyncio.sleep(0)
                _ask(items=items)

            with scoped_run_work_policy(policy=run_policy):
                await asyncio.gather(ask_in_a_branch(), ask_in_a_branch())

        await asyncio.gather(*(ask_from_a_run(run_policy=run_policy, items=index + 1) for index, run_policy in enumerate(run_policies)))

        assert [[request.amounts[WorkMeasure.ITEMS] for request in run_policy.requests] for run_policy in run_policies] == [[1, 1], [2, 2]]
