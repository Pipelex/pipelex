"""A work policy for tests: it keeps every request it receives, and refuses the places it is told to."""

from collections.abc import Generator
from contextlib import contextmanager

from pipelex.system.work_policy import WorkMeasure, WorkPlace, WorkRefusal, WorkRequest, work_policy_slot

REFUSAL = WorkRefusal(reason="This is more than a run may hold here.", advice="Give the run fewer values.")


class RecordingWorkPolicy:
    """Refuses a place past the amount given for it, whatever the measure or for the one given, and lets everything else pass."""

    def __init__(self, *, limits: dict[WorkPlace, int], limited_measure: WorkMeasure | None = None) -> None:
        self.requests: list[WorkRequest] = []
        self._limits = limits
        self._limited_measure = limited_measure

    def __call__(self, request: WorkRequest, /) -> WorkRefusal | None:
        self.requests.append(request)
        limit = self._limits.get(request.place)
        if limit is None:
            return None
        amount = max(request.amounts.values()) if self._limited_measure is None else request.amounts.get(self._limited_measure, 0)
        return REFUSAL if amount > limit else None

    def amounts_at(self, *, place: WorkPlace, measure: WorkMeasure) -> list[int]:
        """The amounts of one measure the place stated, in the order it asked."""
        return [request.amounts[measure] for request in self.requests if request.place == place and measure in request.amounts]


@contextmanager
def recording_work_policy(
    *, limits: dict[WorkPlace, int] | None = None, limited_measure: WorkMeasure | None = None
) -> Generator[RecordingWorkPolicy, None, None]:
    """Install a recording policy for the block, then put back the one it replaced."""
    policy = RecordingWorkPolicy(limits=limits or {}, limited_measure=limited_measure)
    previous = work_policy_slot.current()
    work_policy_slot.install(policy=policy)
    try:
        yield policy
    finally:
        work_policy_slot.reset()
        if previous is not None:
            work_policy_slot.install(policy=previous)
