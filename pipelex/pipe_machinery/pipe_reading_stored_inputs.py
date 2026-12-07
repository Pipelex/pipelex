"""The base of every pipe that runs: the one place the input gate's stored values are loaded.

`PipeAbstract.ensure_inputs_honour_their_contracts` reads the real value of each constrained input, so it loads the
stored ones first through `_load_stored_input_values`. Loading reaches `pipelex.kernel.stored_value_ops`, which
`pipe_abstract` cannot import: the loader's chain (`runtime_hub`, `orchestrator_registry`, `pipe_job`) comes back to
`pipe_abstract`, a cycle pyright reports even for a deferred import. This module sits above both, and `PipeOperator`,
`PipeController` and `PipeSignature` derive from it, so they share one implementation; a pipe class deriving from
`PipeAbstract` directly keeps the base's body, which loads nothing, and the gate refuses a stored value it cannot read.

The gate's pattern searches share the run's inputs' budget, which the deployment's configuration sets and `pipe_abstract`
cannot read for the same cycle: it is read here too (`_run_input_pattern_search_budget`).

The check a dispatcher makes before it hands a run to another process (`check_entry_inputs_ahead`) loads the stored
values here as well, in this process, and leaves each value it loaded inline, so the run reads the value checked.
"""

from typing import Any

from typing_extensions import override

from pipelex.cogt.content_generation.content_generator import ContentGenerator
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.pipes.pattern_search_budgets import run_input_pattern_search_budget
from pipelex.core.stuffs.stored_value_walker import find_unloaded_stored_values
from pipelex.kernel.stored_value_ops import load_stored_values_through_leaf
from pipelex.language.contract_facts import PatternSearchBudget
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
from pipelex.pipe_run.pipe_run_params import PipeRunParams
from pipelex.runtime_hub import scoped_content_generator
from pipelex.system.job_metadata import JobMetadata


class PipeReadingStoredInputs(PipeAbstract):
    """A pipe whose input gate loads the stored values it checks, through the content generator's leaf."""

    @override
    async def _load_stored_input_values(self, *, roots: dict[str, Any], job_metadata: JobMetadata, pipe_run_params: PipeRunParams) -> None:
        await load_stored_values_through_leaf(
            roots=roots, read_paths=None, job_metadata=job_metadata, cogt_run_params=pipe_run_params.cogt_run_params
        )

    @override
    def _run_input_pattern_search_budget(self) -> PatternSearchBudget:
        return run_input_pattern_search_budget()

    @override
    async def check_entry_inputs_ahead(self, *, working_memory: WorkingMemory, pipe_run_params: PipeRunParams, job_metadata: JobMetadata) -> bool:
        """Check the entry pipe's input contracts before dispatch, loading their stored values in this process.

        The dispatcher's content generator may be a workflow engine's, whose leaf runs only inside a workflow, so the
        stored values the check reads are loaded by an inline generator. Each value the check loaded, which the caller
        gave by URL, is then held inline: the run reads the value that was checked rather than reading the URL again.
        """
        values_read_ahead = find_unloaded_stored_values(roots=self._constrained_input_contents(working_memory=working_memory))
        with scoped_content_generator(ContentGenerator.make_inline()):
            is_checked = await super().check_entry_inputs_ahead(
                working_memory=working_memory, pipe_run_params=pipe_run_params, job_metadata=job_metadata
            )
        if is_checked:
            for stored_value in values_read_ahead:
                stored_value.content.hold_value_inline()
        return is_checked
