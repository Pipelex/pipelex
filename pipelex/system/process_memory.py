"""The memory a process started for one piece of work may use, which the plugin installed for it may answer with a cap.

Some work runs in a process of its own, started for it and gone when it ends, because nothing tells beforehand how much memory
it takes. Before it starts such a process, the place about to do so calls :func:`process_memory_cap`, saying which work the
process does (:class:`ProcessPlace`) and for whom. A plugin claims the answer for the whole process with
``PluginRegistrar.claim_process_memory``: it gives a :class:`ProcessMemoryCap`, the bytes such a process may hold with the
refusal its caller reads past them, or None, which sets no cap. How much is allowed is the plugin's alone: this module holds no
number. When no plugin claims it, no process has a cap.

It stands beside the work policy (``pipelex.system.work_policy``), which answers about amounts known before the work is done.
The cap is applied by the process itself, as ``pipelex.system.child_process`` says.

The module sits below both hubs, as the work policy does. ``RuntimeBoot`` installs the claimed function and resets the slot on
both teardown paths.
"""

from enum import StrEnum
from typing import NamedTuple, Protocol

from pydantic import BaseModel, ConfigDict, Field

from pipelex.system.caller_identity import CallerIdentity, get_current_caller_identity
from pipelex.system.work_policy import WorkRefusal


class ProcessPlace(StrEnum):
    """The work a process of its own is started for. A name is part of the plugin contract, and a caller reads it in a refusal."""

    # Reading one PDF with PDFium: its text, its embedded images, its page views or how many pages it has.
    PDF_READING_PROCESS = "pdf_reading_process"

    # Printing one document, for an engine that prints in a process of its own.
    DOCUMENT_PRINT_PROCESS = "document_print_process"


class ProcessMemoryRequest(NamedTuple):
    """What the plugin is asked about: the work the process is started for, and the caller it is done for, None when nothing names one."""

    place: ProcessPlace
    caller_identity: CallerIdentity | None


class ProcessMemoryCap(BaseModel):
    """The most memory a process may hold, and what its caller is told when the work needs more."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    max_bytes: int = Field(gt=0, description="The most memory the process may hold, all it loads to start included.")
    refusal: WorkRefusal = Field(description="The reason and the advice the caller receives when the process passes it.")


class ProcessMemoryFn(Protocol):
    """A plugin's answer: the request in, a cap or None out, None setting no cap.

    Called synchronously, from any thread, before each process is started: like a work policy, it answers from memory, and
    neither blocks nor awaits.
    """

    def __call__(self, request: ProcessMemoryRequest, /) -> ProcessMemoryCap | None: ...


class ProcessMemorySlot:
    """Process-global slot holding the function a plugin claimed, or None, which sets no cap."""

    def __init__(self) -> None:
        self._process_memory: ProcessMemoryFn | None = None

    def install(self, *, process_memory: ProcessMemoryFn) -> None:
        self._process_memory = process_memory

    def reset(self) -> None:
        self._process_memory = None

    def current(self) -> ProcessMemoryFn | None:
        return self._process_memory


process_memory_slot = ProcessMemorySlot()


def process_memory_cap(*, place: ProcessPlace, caller_identity: CallerIdentity | None = None) -> ProcessMemoryCap | None:
    """The cap on the process about to be started, or None when it has none.

    Args:
        place: The work the process is started for.
        caller_identity: The caller the work is done for. None reads the ambient one.
    """
    process_memory = process_memory_slot.current()
    if process_memory is None:
        return None
    return process_memory(ProcessMemoryRequest(place=place, caller_identity=caller_identity or get_current_caller_identity()))
