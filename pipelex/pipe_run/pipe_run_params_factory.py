from typing import Any, Literal

from pipelex.config import get_config
from pipelex.core.pipes.variable_multiplicity import VariableMultiplicity
from pipelex.pipe_run.pipe_run_params import BatchParams, PipeRunParams
from pipelex.runtime_hub import resolve_effective_run_mode
from pipelex.system.pipe_run_mode import PipeRunMode


def resolve_batch_max_concurrency(max_concurrency_setting: int | Literal["unbounded"]) -> int | None:
    """Translate the ``interpreter.pipeline_execution.max_concurrency`` setting into a ``gather_bounded`` bound.

    The config exposes the explicit literal ``"unbounded"``; ``gather_bounded`` takes ``None`` for no
    bound. Any int value is passed through unchanged. Centralizing this guards against passing the
    raw ``"unbounded"`` string into ``gather_bounded``, which would raise ``TypeError`` on its
    ``max_concurrency < 1`` check.

    Lives next to the factory because the factory is where the setting is read: the resolved bound is
    frozen into ``PipeRunParams.batch_max_concurrency`` at construction, never re-read at fan-out time.
    """
    return None if isinstance(max_concurrency_setting, str) else max_concurrency_setting


class PipeRunParamsFactory:
    @classmethod
    def make_run_params(
        cls,
        *,
        pipe_run_mode: PipeRunMode = PipeRunMode.LIVE,
        is_mock_usage: bool = False,
        pipe_stack_limit: int | None = None,
        max_pipe_runs: int | None = None,
        max_loop_turns: int | None = None,
        output_multiplicity: VariableMultiplicity | None = None,
        dynamic_output_concept_ref: str | None = None,
        batch_params: BatchParams | None = None,
        params: dict[str, Any] | None = None,
    ) -> PipeRunParams:
        """Single writer of ``run_mode``, ``is_mock_usage`` and ``batch_max_concurrency`` — direct fields on ``PipeRunParams``.

        The keyless-boot forced-DRY flag (eng review D4) is applied HERE — at the single writer of
        those fields — so every pipe-tier execution entry point is covered (``prepare_pipe_job``,
        the runtime bridge, ``PipeJobFactory`` defaults), not just the pipeline-API path. The rule
        itself lives in ``resolve_run_mode_for_boot`` rather than inline, because the kernel tier's
        ``PipelexKernel.make`` mints its own ``CogtRunParams`` and must apply the identical rule.

        The REQUESTED mode is validated before the forced-DRY coercion, so a contract violation
        (``is_mock_usage`` on a LIVE request) fails loud on every boot — the keyless coercion must
        not silently turn an illegal request into a legal one. Both steps are ``resolve_effective_run_mode``,
        which ``pipeline_run_setup`` also calls before it opens the run's tracer.

        ``batch_max_concurrency`` is resolved here for the same single-writer reason and because the
        read must happen ONCE, at submit time: see the field's docstring on ``PipeRunParams``.
        """
        pipe_run_mode = resolve_effective_run_mode(requested=pipe_run_mode, is_mock_usage=is_mock_usage)
        config = get_config().interpreter
        # Only an absent value takes the deployment's: a zero is passed through, for `PipeRunParams` to refuse.
        if pipe_stack_limit is None:
            pipe_stack_limit = config.pipe_run.pipe_stack_limit
        if max_pipe_runs is None:
            max_pipe_runs = config.pipe_run.max_pipe_runs
        # The run's host may state its own limit on a loop's turns, such as a hosted plane from the caller's plan.
        if max_loop_turns is None:
            max_loop_turns = config.pipe_run.max_loop_turns
        return PipeRunParams(
            run_mode=pipe_run_mode,
            is_mock_usage=is_mock_usage,
            pipe_stack_limit=pipe_stack_limit,
            max_pipe_runs=max_pipe_runs,
            max_loop_turns=max_loop_turns,
            batch_max_concurrency=resolve_batch_max_concurrency(config.pipeline_execution.max_concurrency),
            output_multiplicity=output_multiplicity,
            dynamic_output_concept_ref=dynamic_output_concept_ref,
            batch_params=batch_params,
            params=params or {},
        )
