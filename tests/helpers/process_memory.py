"""A memory cap for tests, on every process started for one piece of work."""

from collections.abc import Generator
from contextlib import contextmanager

from pipelex.system.process_memory import ProcessMemoryCap, ProcessMemoryRequest, process_memory_slot
from pipelex.system.work_policy import WorkRefusal

MEMORY_REFUSAL = WorkRefusal(reason="The document needs more memory than a run may use here.", advice="Split the document into parts.")


@contextmanager
def process_memory_capped(*, max_bytes: int) -> Generator[list[ProcessMemoryRequest], None, None]:
    """Cap the processes started in the block, and give the questions asked about them; the slot is put back after."""
    requests: list[ProcessMemoryRequest] = []

    def cap(request: ProcessMemoryRequest, /) -> ProcessMemoryCap | None:
        requests.append(request)
        return ProcessMemoryCap(max_bytes=max_bytes, refusal=MEMORY_REFUSAL)

    previous = process_memory_slot.current()
    process_memory_slot.install(process_memory=cap)
    try:
        yield requests
    finally:
        process_memory_slot.reset()
        if previous is not None:
            process_memory_slot.install(process_memory=previous)
