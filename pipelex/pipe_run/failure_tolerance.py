"""The absence a tolerated failure becomes: what the run of a pipe whose output is declared `??` gives when it fails.

`pipelex.pipe_run.tolerable_failure` decides which failures are tolerated. The pipe router opens a `FailureTolerance` before it runs
a pipe and asks it for the output when the run fails (`PipeRouterProtocol.run`). A host that runs a pipe without that router, such as
one running the entry pipe of a durable run itself, does the same around its own run.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Self

from pipelex import log
from pipelex.base_exceptions import PipelexError, iter_cause_chain
from pipelex.errors.problem import ProblemView
from pipelex.graph.graph_tracer_manager import GraphTracerManager
from pipelex.graph.stuff_io_spec import copied_contents
from pipelex.pipe_run.tolerable_failure import declares_tolerance, hides_untolerable_failure, is_tolerable_failure
from pipelex.tools.log.error_fields import ERROR_CODE_FIELD, ERROR_TYPE_FIELD, error_fields

if TYPE_CHECKING:
    from pipelex.core.memory.working_memory import WorkingMemory, WorkingMemorySnapshot
    from pipelex.core.pipes.pipe_output import PipeOutput
    from pipelex.errors.problem import PipelexProblem
    from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
    from pipelex.pipe_run.pipe_run_params import PipeRunParams
    from pipelex.system.job_metadata import JobMetadata

FAILURE_TOLERATED_MESSAGE = "A pipe failed and its output tolerates the failure"
"""The warning logged once for each tolerated failure, with the pipe, the failure's code and the class of the exception it started from
in its fields. The run it belongs to
is completed, so this event is what tells an operator that a provider refused a credential or a service was down."""

TOLERATED_PROBLEM_FAULT_MESSAGE = "The problem of a tolerated failure could not be built, so the failure stands"
"""The error logged when a tolerated failure's problem raises while its absence is written."""


def _first_error_class(*, error: PipelexError, raised: BaseException | None) -> str:
    """The class of the exception a failure started from.

    A failure that crossed a process boundary ends, on this side, on the exception of its transport: the class is then the one
    its recovered problem names in the operator's diagnostics, the last of the far side's own cause chain.
    """
    chains: list[BaseException] = [error] if raised is None else [error, raised]
    for node in (node for chain in chains for node in iter_cause_chain(chain)):
        recovered = node.recovered_problem() if isinstance(node, PipelexError) else None
        if recovered is not None and recovered.diagnostics is not None:
            causes = recovered.diagnostics.causes
            return causes[-1].error_class if causes else recovered.diagnostics.error_class
    *_, first_error = iter_cause_chain(chains[-1])
    return type(first_error).__name__


class FailureTolerance:
    """What one run of a pipe whose output is declared `??` needs to turn its failure into an absence, taken before the pipe runs.

    Working memory is changed in place as a pipe runs, so what it held before the run is kept here: a tolerated failure puts it
    back, and nothing the pipe or its steps stored before failing remains.
    """

    def __init__(
        self,
        *,
        pipe: PipeAbstract,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        memory_before_run: WorkingMemorySnapshot,
        output_name: str | None,
    ) -> None:
        self._pipe = pipe
        self._job_metadata = job_metadata
        self._working_memory = working_memory
        self._memory_before_run = memory_before_run
        self._output_name = output_name

    @classmethod
    def open(
        cls,
        *,
        pipe: PipeAbstract,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None,
    ) -> Self | None:
        """Prepare to tolerate the failure of a run about to start, `None` when that run tolerates none.

        Args:
            pipe: The pipe about to run.
            job_metadata: The run's metadata.
            working_memory: The working memory the pipe is about to run on.
            pipe_run_params: The params the pipe is about to run with.
            output_name: The name its result is stored under.
        """
        if not declares_tolerance(output=pipe.output, pipe_run_params=pipe_run_params):
            return None
        return cls(
            pipe=pipe,
            job_metadata=job_metadata,
            working_memory=working_memory,
            memory_before_run=working_memory.take_snapshot(),
            output_name=output_name,
        )

    def tolerated_output(self, *, error: PipelexError, raised: BaseException | None = None) -> PipeOutput | None:
        """The output of the pipe whose run ended with `error`, `None` when the failure is not one `??` tolerates.

        The output is an absence of the kind `failed`, whose problem is the one the run would have failed with, in the caller's
        view and without a status.

        Args:
            error: The failure as the run would raise it, located at the pipe that failed.
            raised: What the pipe's run raised, when `error` was rebuilt from it by a host and is not chained to it.
        """
        if not is_tolerable_failure(error=error):
            return None
        if raised is not None and hides_untolerable_failure(error=raised):
            return None
        problem = self._make_problem(error=error)
        if problem is None:
            return None
        log.warning(
            FAILURE_TOLERATED_MESSAGE,
            fields={
                "pipe_type": self._pipe.pipe_type,
                "pipe_code": self._pipe.code,
                "failed_pipe_code": problem.location.pipe if problem.location is not None else None,
                ERROR_CODE_FIELD: problem.code,
                # The absence holds the caller's view of the failure alone, so the line names the class of the exception it all
                # started from. Never its text, which may quote the run's data.
                ERROR_TYPE_FIELD: _first_error_class(error=error, raised=raised),
            },
        )
        self._working_memory.restore_snapshot(self._memory_before_run)
        if (graph_values := GraphTracerManager.graph_values_recorded_under(trace_context=self._job_metadata.trace_context)) is not None:
            # The memory now holds copies of the values it held before the run.
            graph_values.note_copies(
                copies=copied_contents(root=self._memory_before_run.copied_root, copied_root=self._memory_before_run.root),
                owner=self._working_memory,
            )
        return self._pipe.make_failed_output(
            job_metadata=self._job_metadata,
            working_memory=self._working_memory,
            output_name=self._output_name,
            problem=problem,
        )

    def _make_problem(self, *, error: PipelexError) -> PipelexProblem | None:
        try:
            problem = error.to_problem(view=ProblemView.CALLER)
            # The run's result already names its run and its request, and the absence is written inside it.
            return problem.model_copy(update={"request_id": None, "pipeline_run_id": None}).without_status()
        except Exception as problem_fault:  # ruff: ignore[blind-except]
            # Unbounded code, as in `pipelex.graph.node_problem.make_node_problem`: building a problem reads hooks overridden
            # across the whole error hierarchy, a plugin's errors included. An absence without its problem would hide the
            # failure, so the pipe's own error stands and fails the run.
            log.error(TOLERATED_PROBLEM_FAULT_MESSAGE, fields={"failed_error_type": type(error).__name__, **error_fields(exc=problem_fault)})
            return None
