from __future__ import annotations

from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from pipelex import log
from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams, check_mock_usage_requires_dry
from pipelex.core.memory.working_memory import BATCH_ITEM_STUFF_NAME, MAIN_STUFF_NAME
from pipelex.core.pipes.variable_multiplicity import (
    VariableMultiplicity,
    VariableMultiplicityResolution,
    normalize_variable_multiplicity,
)
from pipelex.pipeline.exceptions import PipeLoopTurnLimitError, PipeStackOverflowError
from pipelex.system.exceptions import RunParameterError
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.pipe_run_param_key import PipeRunParamKey

FORCE_DRY_RUN_MODE_ENV_KEY = "PIPELEX_FORCE_DRY_RUN_MODE"


def validate_max_loop_turns(*, value: int) -> int:
    """Refuse a limit on a loop's turns that no run may take: one that is not a whole number of at least one.

    A host states the limit for a run, so a value refused here is the host's bug, refused before any work. No ceiling is
    needed: a loop's turns are pipe runs nested in one another, which `pipe_stack_limit` bounds whatever this limit says.

    Raises:
        RunParameterError: The value is not a whole number of at least one.
    """
    if isinstance(value, bool) or value < 1:
        msg = f"A limit on a loop's turns must be a whole number of at least 1, got {value!r}."
        raise RunParameterError(msg)
    return value


def output_multiplicity_to_apply(
    *,
    base_multiplicity: VariableMultiplicity | None,
    override_multiplicity: VariableMultiplicity | None,
) -> VariableMultiplicityResolution:
    """Resolve output multiplicity settings by combining base configuration with override.

    This function implements a priority system where override values take precedence over
    base values, with clear logic to handle different type combinations and return
    a structured result indicating how output multiplicity should be applied.

    Args:
        base_multiplicity: Base multiplicity setting (from pipe definition).
            - None: Single output (default)
            - 1: Single output — a count of one is the single form, not a one-item list
            - True: Multiple outputs (LLM decides count)
            - int: Specific number of outputs
        override_multiplicity: Override multiplicity setting (from runtime params).
            - None: Use base value
            - True: Enable multiple outputs
            - False: Force single output (disable multiplicity)
            - int: Specific number of outputs (1 forces the single form, like False)

    Returns:
        VariableMultiplicityResolution: Structured result containing:
            - resolved_multiplicity: The final multiplicity value to use
            - is_multiple_outputs_enabled: True if multiple outputs should be generated
            - specific_output_count: Exact number of outputs if specified, None otherwise

    Resolution Logic:
        - If override is None: Use base value as-is
        - If override is False: Force single output regardless of base
        - If override is True: Enable multiple outputs, preserve base count if it's int
        - If override is int: Use override count, enable multiple outputs
        - If base or override is 1: the single form — a count of one is not a list

    Examples:
        >>> result = output_multiplicity_to_apply(base_multiplicity=None, override_multiplicity=None)
        >>> (result.resolved_multiplicity, result.is_multiple_outputs_enabled, result.specific_output_count)
        (None, False, None)
        >>> result = output_multiplicity_to_apply(base_multiplicity=True, override_multiplicity=None)
        >>> (result.resolved_multiplicity, result.is_multiple_outputs_enabled, result.specific_output_count)
        (True, True, None)
        >>> result = output_multiplicity_to_apply(base_multiplicity=3, override_multiplicity=None)
        >>> (result.resolved_multiplicity, result.is_multiple_outputs_enabled, result.specific_output_count)
        (3, True, 3)

    """
    # `[1]` is the single form, so a base count of one is no multiplicity at all.
    base_multiplicity = normalize_variable_multiplicity(multiplicity=base_multiplicity)
    # A caller asking at run time for exactly one output is asking for that same single form — spelled
    # `False` (force single) on this side, since `None` here means "no override" instead.
    if override_multiplicity is not None and normalize_variable_multiplicity(multiplicity=override_multiplicity) is None:
        override_multiplicity = False

    # Case 1: No override provided - use base value as-is
    if override_multiplicity is None:
        if isinstance(base_multiplicity, bool):
            return VariableMultiplicityResolution(
                resolved_multiplicity=base_multiplicity,
                is_multiple_outputs_enabled=base_multiplicity,
                specific_output_count=None,
            )
        elif isinstance(base_multiplicity, int):
            return VariableMultiplicityResolution(
                resolved_multiplicity=base_multiplicity,
                is_multiple_outputs_enabled=True,
                specific_output_count=base_multiplicity,
            )
        else:
            return VariableMultiplicityResolution(
                resolved_multiplicity=base_multiplicity, is_multiple_outputs_enabled=False, specific_output_count=None
            )

    # Case 2: Override is a boolean
    elif isinstance(override_multiplicity, bool):
        if override_multiplicity:
            if isinstance(base_multiplicity, bool):
                return VariableMultiplicityResolution(resolved_multiplicity=True, is_multiple_outputs_enabled=True, specific_output_count=None)
            else:
                return VariableMultiplicityResolution(
                    resolved_multiplicity=base_multiplicity,
                    is_multiple_outputs_enabled=True,
                    specific_output_count=base_multiplicity if isinstance(base_multiplicity, int) else None,
                )
        else:
            return VariableMultiplicityResolution(resolved_multiplicity=False, is_multiple_outputs_enabled=False, specific_output_count=None)

    else:
        # Case 3: Override is an integer
        return VariableMultiplicityResolution(
            resolved_multiplicity=override_multiplicity,
            is_multiple_outputs_enabled=True,
            specific_output_count=override_multiplicity,
        )


class BatchParams(BaseModel):
    input_list_stuff_name: str
    input_item_stuff_name: str
    # The dotted `batch_over` its author wrote, when a PipeSequence bound the list at that path under a private name, which
    # `input_list_stuff_name` then holds; `None` when the list name is the author's own.
    batch_over_path: str | None = None

    @property
    def input_list_label(self) -> str:
        """How a message names the list: the path its author wrote, never the private name a sequence bound it under."""
        return self.batch_over_path or self.input_list_stuff_name

    @classmethod
    def make_batch_params(
        cls,
        *,
        input_list_name: str,
        input_item_name: str,
        batch_over_path: str | None = None,
    ) -> BatchParams:
        return BatchParams(
            input_list_stuff_name=input_list_name,
            input_item_stuff_name=input_item_name,
            batch_over_path=batch_over_path,
        )

    @classmethod
    def make_default(cls) -> BatchParams:
        return BatchParams(
            input_list_stuff_name=MAIN_STUFF_NAME,
            input_item_stuff_name=BATCH_ITEM_STUFF_NAME,
        )


class PipeRunParams(BaseModel):
    # `extra="forbid"` so a stale `PipeRunParams(cogt_run_params=...)` constructor fails loudly
    # instead of silently building a LIVE-mode instance (cogt_run_params is derived now, not a field).
    model_config = ConfigDict(extra="forbid")

    # REQUIRED (no default): a payload missing the run mode must fail loud instead of silently
    # running LIVE (the spending direction) or DRY (the mock direction). `frozen=True` because a
    # post-construction DRY→LIVE flip would bypass the validator below and flow straight into
    # real provider spend via the derived carrier — written once at construction by
    # `PipeRunParamsFactory.make_run_params`; operators slice the derived `cogt_run_params` off
    # and thread it into the content-generator protocol so the cogt leaf sees the same mode on
    # any backend.
    run_mode: PipeRunMode = Field(frozen=True)

    # Internal sub-flag of DRY — only CLI access is the hidden `--mock-usage` test trigger
    # (requires `--dry-run`, not shown in --help): when True, the dry LLM leaves report
    # *non-zero* synthetic usage so the end-of-run cost report renders — the cheap, deterministic
    # cross-worker cost-report validation affordance. Rejected on a LIVE run (validator below);
    # frozen for the same reason as `run_mode`.
    is_mock_usage: bool = Field(default=False, frozen=True)

    # Bounded fan-out for PipeBatch, resolved from `interpreter.pipeline_execution.max_concurrency`
    # once at construction (`PipeRunParamsFactory.make_run_params`). `None` means unbounded —
    # `gather_bounded`'s own no-bound sentinel, so the field is passed straight through.
    #
    # REQUIRED (no default), for the same reason as `run_mode` above: `None` is *also* the
    # resolved value of an authored `max_concurrency = "unbounded"`, so a default would make
    # "never written" indistinguishable from "authored unbounded" — and would point the omission
    # at the dangerous direction, launching every branch at once. An omission must fail loud.
    #
    # Frozen and payload-borne rather than read live at fan-out time: the bound is the width of
    # PipeBatch's sliding window, and that width decides which branch dispatches a distributed
    # backend issues at each of its task boundaries. Read from live worker config, a redeploy that
    # changed the setting mid-run would make a replay start branches in a different order than the
    # recorded history. Carried in the payload, the fan-out shape is a pure function of the run.
    batch_max_concurrency: int | None = Field(frozen=True)

    final_stuff_code: str | None = None
    output_multiplicity: VariableMultiplicity | None = None
    # Whether a controller compares its result with `output_multiplicity`. False below a condition declaring one `Anything` or
    # `Dynamic` and asked for a single output, which may be a list: the request still reaches a pipe that honours it, such as a
    # PipeLLM, but a list is no refusal, until a step makes a request of its own.
    is_output_multiplicity_compared: bool = True
    dynamic_output_concept_ref: str | None = None
    batch_params: BatchParams | None = None
    params: dict[str, Any] = Field(default_factory=dict)

    pipe_stack_limit: int
    # The most pipe runs the run starts in all (`pipelex.pipe_run.pipe_run_budget`). Payload-borne, so a worker applies
    # the budget the run was started with. No default, as for `pipe_stack_limit`: a silent default would point at the
    # dangerous direction, an unbounded run, so `PipeRunParamsFactory` writes it from the configuration.
    max_pipe_runs: int = Field(ge=1)
    # The most turns the run takes round one loop: a pipe started while it is already on `pipe_stack` closes a loop and
    # starts one more turn of it (`push_pipe_to_stack`). Payload-borne and required for the same reasons as `max_pipe_runs`:
    # `PipeRunParamsFactory` writes the deployment's `[interpreter.pipe_run] max_loop_turns`, unless the run's host states
    # its own, such as a hosted plane from the caller's plan, and a worker applies the limit the run was started with.
    max_loop_turns: int = Field(ge=1)
    pipe_stack: list[str] = Field(default_factory=list)
    # The library key (`PipeAbstract.library_key`) of each pipe on `pipe_stack`, pushed and popped with it. A loop is a pipe
    # started while the same pipe is already running below itself, which only the key tells: two pipes of different domains
    # may share a code, and a consumer's pipe and a dependency package's pipe may share a `domain.code`, and one calling the
    # other closes no loop.
    pipe_ref_stack: list[str] = Field(default_factory=list)
    pipe_layers: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_mock_usage_requires_dry(self) -> Self:
        check_mock_usage_requires_dry(run_mode=self.run_mode, is_mock_usage=self.is_mock_usage)
        return self

    @property
    def cogt_run_params(self) -> CogtRunParams:
        """Mint the cogt-tier slice of these params — what generators stamp on every assignment.

        Derived (not stored) from the run-mode fields above, so there is exactly one copy of the
        facts; the carrier exists because the cogt layer must stay pipe-agnostic and the assignment
        payloads cross the Temporal activity boundary.
        """
        return CogtRunParams(run_mode=self.run_mode, is_mock_usage=self.is_mock_usage)

    @property
    def compared_output_multiplicity(self) -> VariableMultiplicity | None:
        """The request a controller run with these params compares its result with, None when there is none to compare."""
        return self.output_multiplicity if self.is_output_multiplicity_compared else None

    @property
    def pipe_stack_str(self) -> str:
        return ".".join(self.pipe_stack)

    @field_validator("params")
    @classmethod
    def validate_param_keys(cls, value: dict[str, Any]) -> dict[str, Any]:
        for key in value:
            if key == PipeRunParamKey.DYNAMIC_OUTPUT_CONCEPT:
                # TODO: validate the concept code
                pass
            if not key.startswith("_"):
                msg = f"Parameter key '{key}' must start with an underscore '_'"
                raise ValueError(msg)
        return value

    def make_deep_copy(self) -> Self:
        return self.model_copy(deep=True)

    @classmethod
    def copy_by_injecting_multiplicity(
        cls,
        pipe_run_params: Self,
        *,
        applied_output_multiplicity: VariableMultiplicity | None,
    ) -> Self:
        """Copy the run params the nb_output into the params, and remove the attribute.
        This is useful to make a single prompt with multiple outputs.
        """
        new_run_params = pipe_run_params.model_copy()

        # inject the nb_output into the params, and remove the attribute
        if isinstance(applied_output_multiplicity, bool):
            new_run_params.output_multiplicity = applied_output_multiplicity
        elif isinstance(applied_output_multiplicity, int):
            new_run_params.output_multiplicity = False
            new_run_params.params[PipeRunParamKey.NB_OUTPUT] = applied_output_multiplicity
        return new_run_params

    @property
    def is_multiple_output_required(self) -> bool:
        return isinstance(self.output_multiplicity, int) and self.output_multiplicity > 1

    def loop_turn_of(self, *, pipe_ref: str) -> int:
        """The turn of a loop that starting the pipe `pipe_ref` now would be: how many times it is already on the stack, 0 for none.

        A pipe started while it is already running below itself closes a loop, from its last frame on the stack back to it.
        The pipe is told by its library key (`PipeAbstract.library_key`), never by its code alone, which another domain's
        pipe may share, nor by its `domain.code` alone, which a dependency package's pipe may share.
        """
        return self.pipe_ref_stack.count(pipe_ref)

    def loop_closed_by(self, *, pipe_ref: str) -> list[str]:
        """The codes of the pipes around the loop that starting the pipe `pipe_ref` now would close, from its last frame back to itself.

        Empty when the pipe is not on the stack, so starting it closes no loop.
        """
        if pipe_ref not in self.pipe_ref_stack:
            return []
        last_index = len(self.pipe_ref_stack) - 1 - self.pipe_ref_stack[::-1].index(pipe_ref)
        return [_code_of_pipe_ref(pipe_ref=stacked_ref) for stacked_ref in [*self.pipe_ref_stack[last_index:], pipe_ref]]

    def push_pipe_to_stack(self, pipe_code: str, *, pipe_ref: str) -> None:
        # Both checks come *before* the append: run_pipe() calls push_pipe_to_stack() outside its push/pop try/finally,
        # so a frame appended here on a refusal would never be popped and would corrupt the stack of any later reuse.
        # The loop's turn is checked first, so a loop that never leaves is refused naming the loop rather than as a
        # generic overflow.
        loop_turn = self.loop_turn_of(pipe_ref=pipe_ref)
        if loop_turn > self.max_loop_turns:
            loop = self.loop_closed_by(pipe_ref=pipe_ref)
            msg = (
                f"The run went round the loop {' -> '.join(loop)} more than {self.max_loop_turns} times, the most this runtime "
                f"allows for one loop: starting '{pipe_code}' again would be turn {loop_turn}. Make the condition of the loop "
                "leave it sooner, or raise `max_loop_turns` under `[interpreter.pipe_run]` in `.pipelex/pipelex.toml`."
            )
            raise PipeLoopTurnLimitError(msg, pipe_code=pipe_code, loop=loop, turns=loop_turn, limit=self.max_loop_turns)
        limit = self.pipe_stack_limit
        if len(self.pipe_stack) >= limit:
            msg = f"Exceeded pipe stack limit of {limit}. You can raise that limit in the config. Stack:\n{self.pipe_stack}"
            raise PipeStackOverflowError(message=msg, limit=limit, pipe_stack=self.pipe_stack)
        self.pipe_stack.append(pipe_code)
        self.pipe_ref_stack.append(pipe_ref)

    def pop_pipe_from_stack(self, pipe_code: str) -> None:
        popped_pipe_code = self.pipe_stack.pop()
        if self.pipe_ref_stack:
            self.pipe_ref_stack.pop()
        if popped_pipe_code != pipe_code:
            # A mismatch means the push/pop discipline was broken upstream. run_pipe() pushes
            # and pops each frame in a `try`/`finally`, so a frame stays balanced even when its
            # pipe fails — a mismatch here should not happen in normal flow. We log rather than
            # raise: this runs inside run_pipe()'s `finally`, where raising would mask the
            # in-flight exception.
            log.error(
                "The pipe popped off the pipe stack is not the last one pushed",
                fields={"pipe_code": pipe_code, "popped_pipe_code": popped_pipe_code},
            )

    def push_pipe_layer(self, pipe_code: str) -> None:
        if self.pipe_layers and self.pipe_layers[-1] == pipe_code:
            return
        self.pipe_layers.append(pipe_code)

    def pop_pipe_code(self) -> str:
        return self.pipe_layers.pop()


def _code_of_pipe_ref(*, pipe_ref: str) -> str:
    """The pipe code a domain-qualified pipe reference ends with: a domain may hold dots, a pipe code never does."""
    return pipe_ref.rsplit(".", maxsplit=1)[-1]
