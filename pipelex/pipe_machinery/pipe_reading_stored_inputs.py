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

from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.pipes.inputs.input_contract_check import InputContractBreak
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.kernel.file_format_judgment import JudgedFile, find_files_outside_their_formats
from pipelex.kernel.stored_value_ops import check_input_contracts_through_leaf
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
from pipelex.pipe_machinery.received_file_formats import is_http_file, received_files, refused_received_file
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

    @override
    async def _ensure_received_files_in_formats(
        self, *, working_memory: WorkingMemory, pipe_run_params: PipeRunParams, job_metadata: JobMetadata
    ) -> None:
        """Judge each file a slot of this pipe receives, at a site with formats, on its first bytes, before the pipe runs.

        A file given by an http(s) address is left to the fetch that reads it (`make_fetched_input_constraints`).
        """
        received = [
            received_file
            for received_file in received_files(input_specs=self.inputs, working_memory=working_memory)
            if not is_http_file(content=received_file.content)
        ]
        if not received:
            return
        judged_files = [
            JudgedFile(
                content=received_file.content,
                formats=received_file.formats,
                mime_type_path=received_file.site.mime_type_path,
                position=f"the input '{received_file.slot_name}' at '{received_file.site.mime_type_path}'",
            )
            for received_file in received
        ]
        verdicts = await find_files_outside_their_formats(
            judged_files=judged_files, job_metadata=job_metadata, cogt_run_params=pipe_run_params.cogt_run_params
        )
        if not verdicts:
            return
        refused = verdicts[0]
        received_file = received[judged_files.index(refused.judged_file)]
        raise refused_received_file(
            pipe_code=self.code,
            slot_name=received_file.slot_name,
            mime_type_path=received_file.site.mime_type_path,
            concept_ref=received_file.concept_ref,
            found=refused.found,
            is_callers=refused.is_callers,
        )
