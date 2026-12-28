"""A work policy for tests, which keeps every request it is asked about and refuses those past the given amounts."""

from collections.abc import Generator, Mapping
from contextlib import contextmanager

from pipelex.system.work_policy import WorkMeasure, WorkPlace, WorkRefusal, WorkRequest, work_policy_slot


@contextmanager
def recorded_work_policy(*, limits: Mapping[tuple[WorkPlace, WorkMeasure], int] | None = None) -> Generator[list[WorkRequest], None, None]:
    """Hold the policy for the block, yielding the requests as they come."""
    requests: list[WorkRequest] = []

    def policy(request: WorkRequest, /) -> WorkRefusal | None:
        requests.append(request)
        for (place, measure), limit in (limits or {}).items():
            if request.place == place and request.amounts.get(measure, 0) > limit:
                return WorkRefusal(reason=f"At most {limit} {measure} here.", advice="Give less at a time.")
        return None

    previous = work_policy_slot.current()
    work_policy_slot.install(policy=policy)
    try:
        yield requests
    finally:
        if previous is None:
            work_policy_slot.reset()
        else:
            work_policy_slot.install(policy=previous)


def amounts_asked(*, requests: list[WorkRequest], place: WorkPlace, measure: WorkMeasure) -> list[int]:
    return [request.amounts[measure] for request in requests if request.place == place]
