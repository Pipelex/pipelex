"""The run a host hands an orchestrator to start without loading its method, and where that method is.

A fire-and-forget start, `POST /v1/start`, loads nothing: it does not list the method's requirements, load its library,
resolve its entry pipe, shape its inputs or open a tracer. It validates what needs no method, mints the run's id and
hands the orchestrator two things (`make_pipe_run_order` in `pipelex.pipeline.pipeline_run_setup` builds the first):

- a `PipeRunOrder`, JSON-safe, which names the run: its id, the pipe code the caller named (or none, for the method's
  entry pipe), the raw inputs as the caller sent them, and the run's metadata (caller, scopes, extras, method identity,
  telemetry settings, template bindings, request id) together with the runtime version whose validation the host
  vouches for, when it holds a validation stamp for the method;
- an `OrderedMethod`, local to the host, which says where the method is in this process: the directory the host wrote
  its tree into and the methods directories of its dependencies, or the bundles sent as content strings and the files
  submitted beside them.

The orchestrator hands the method to its worker before its `start` returns, as it hands a validation's
(`OrchestratorProtocol`), and the worker alone loads it, through `ordered_run_setup`
(`pipelex.pipeline.ordered_run_setup`), which does what the start used to do in the request: validate the method when no
stamp vouches for it, load it, resolve the entry pipe, shape the inputs, open the tracer and build the `PipeJob`.
"""

from collections.abc import Mapping
from pathlib import Path
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.template_bindings import TemplateBinding
from pipelex.tools.typing.pydantic_utils import empty_list_factory_of


class PipeRunOrder(BaseModel):
    """A run handed to an orchestrator by name, its method not loaded: JSON-safe, so it crosses to a worker as it is.

    Attributes:
        pipeline_run_id: The run's id, the caller's or one the host minted, which the start's acknowledgment reports.
        pipe_code: The pipe the caller named, as it named it; None runs the method's entry pipe, which the worker
            selects by the MTHDS protocol's rule.
        inputs: The run's inputs as the caller sent them, never shaped: the worker shapes them once the method is loaded.
        output_name: The output slot the caller named.
        output_multiplicity: The number of outputs the caller asked for.
        dynamic_output_concept_ref: The output concept the caller named for a pipe whose output is dynamic.
        pipe_run_mode: The mode the host asked for, None to let the worker's runtime decide as a run's setup does.
        user_id: The caller.
        storage_scope: Where the run writes. The local sentinel stays the sentinel: the worker's setup rebinds it to the run's id.
        read_scope: Where the run reads, None for an unscoped run.
        extras: The host's opaque labels for the run.
        method_id: The host's own id of the stored method the run belongs to.
        method_address: The address of the published method package the run addressed.
        capture_pipe_codes: Whether the run's telemetry may carry its pipe codes, None for the deployment's setting.
        max_declared_item_count: The run's own maximum declared item count, None for the deployment's.
        max_loop_turns: The run's own limit on the turns it takes round one loop, None for the deployment's
            `[interpreter.pipe_run] max_loop_turns`.
        template_bindings: The office templates the host binds for the run.
        request_id: The id of the request that started the run.
        validated_runtime_version: The Pipelex runtime version whose validation passed this method, as the host's
            validation stamp records it, or None when the host holds no stamp. A worker running that version loads the
            method only to run it; any other version, or none, validates it first (load and dry run).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    pipeline_run_id: str
    pipe_code: str | None = None
    inputs: dict[str, Any] | None = None
    output_name: str | None = None
    # A `VariableMultiplicity`, spelled out: this module stays import-light, the orchestrator protocol naming its types.
    output_multiplicity: bool | int | None = None
    dynamic_output_concept_ref: str | None = None
    pipe_run_mode: PipeRunMode | None = Field(default=None, strict=False)
    user_id: str
    storage_scope: str
    read_scope: str | None
    extras: dict[str, str] = Field(default_factory=dict)
    method_id: str | None = None
    method_address: str | None = None
    capture_pipe_codes: bool | None = None
    max_declared_item_count: int | None = None
    max_loop_turns: int | None = None
    template_bindings: list[TemplateBinding] = Field(default_factory=empty_list_factory_of(TemplateBinding))
    request_id: str | None = None
    validated_runtime_version: str | None = None

    def is_validated_for(self, *, runtime_version: str) -> bool:
        """Whether the host vouches that `runtime_version` validated the method, so a worker running it skips validation."""
        return self.validated_runtime_version is not None and self.validated_runtime_version == runtime_version


class OrderedMethod(BaseModel):
    """Where the method of a `PipeRunOrder` is in the host's process: a written tree, or content strings.

    Never sent as it is: it names directories of the host and carries bytes. The orchestrator hands the method to its
    worker through its own means, a tree by its digest through the workspace's blob store or carried whole, and the
    worker rebuilds an `OrderedMethod` naming its own copy before it calls `ordered_run_setup`.

    Attributes:
        method_dir: The directory the method's tree was written into and is held as written
            (`pipelex.libraries.written_trees`), the caller's own.
        methods_dirs: The methods directories holding the packages the method ships, laid out like `.mthds/methods/`.
        mthds_contents: The method's bundles, sent as content strings.
        submitted_files: The files submitted beside `mthds_contents`, by canonical bundle-relative path.
    """

    model_config = ConfigDict(frozen=True)

    method_dir: Path | None = None
    methods_dirs: list[Path] | None = None
    mthds_contents: list[str] | None = None
    submitted_files: Mapping[str, bytes] | None = None

    @model_validator(mode="after")
    def _names_one_method(self) -> Self:
        """Refuse a method named both ways or not at all, and files beside the wrong form: each is a host's wiring bug."""
        if (self.method_dir is None) == (self.mthds_contents is None):
            msg = "An ordered method is either a written tree (method_dir) or content strings (mthds_contents), exactly one of them."
            raise ValueError(msg)
        if self.mthds_contents is not None and not self.mthds_contents:
            msg = "An ordered method's mthds_contents holds at least one bundle: an empty list names no method."
            raise ValueError(msg)
        if self.methods_dirs is not None and self.method_dir is None:
            msg = "methods_dirs accompany method_dir, the method whose packages they hold."
            raise ValueError(msg)
        if self.submitted_files is not None and self.mthds_contents is None:
            msg = "submitted_files accompany mthds_contents: a written tree holds its own files."
            raise ValueError(msg)
        return self
