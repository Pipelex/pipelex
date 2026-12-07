"""The base of every pipe that runs: the one place the input gate reaches the content generator's contract check.

`PipeAbstract.ensure_inputs_honour_their_contracts` checks each constrained input's real value through the content
generator's ``check_input_contracts`` leaf, which reads the stored values first and checks every value under the run's
pattern-search budget. Reaching the leaf goes through `pipelex.kernel.stored_value_ops`, which `pipe_abstract` cannot
import: the chain (`runtime_hub`, `orchestrator_registry`, `pipe_job`) comes back to `pipe_abstract`, a cycle pyright
reports even for a deferred import. This module sits above both, and `PipeOperator`, `PipeController` and
`PipeSignature` derive from it, so they share one implementation; a pipe class deriving from `PipeAbstract` directly
keeps the base's body, which checks in process and reads nothing, and the gate refuses a stored value it cannot read.
"""

from typing import Any

from typing_extensions import override

from pipelex.core.pipes.inputs.input_contract_check import InputContractBreak
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.kernel.stored_value_ops import check_input_contracts_through_leaf
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
from pipelex.pipe_run.pipe_run_params import PipeRunParams
from pipelex.system.job_metadata import JobMetadata


class PipeReadingStoredInputs(PipeAbstract):
    """A pipe whose input gate checks its inputs through the content generator's leaf, which reads the stored values it checks."""

    @override
    async def _check_input_contracts_through_leaf(
        self, *, roots: dict[str, Any], constrained_specs: dict[str, StuffSpec], job_metadata: JobMetadata, pipe_run_params: PipeRunParams
    ) -> InputContractBreak | None:
        return await check_input_contracts_through_leaf(
            roots=roots, constrained_specs=constrained_specs, job_metadata=job_metadata, cogt_run_params=pipe_run_params.cogt_run_params
        )
