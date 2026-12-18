"""Canonical MTHDS Protocol validation report for the Pipelex family.

`PipelexValidationReport` is the one report shape every Pipelex backend produces for the
protocol `validate` operation — the local runtime (`PipelexMTHDSProtocol.validate`) and the
hosted API (`ApiRunner.validate`, direct and Temporal alike). All fields are typed models,
not raw dumps, so the schemas flow into the hosted API's committed OpenAPI artifact.

`build_validation_report` is the single assembly point: both backends construct the report
through it from the same ingredients, so a future report field is populated everywhere or
nowhere. Primary-blueprint selection (`bundle_blueprint`) goes through
`select_primary_blueprint` — the same rule the graph arm uses for its target when the method is
given as contents; a method tree's graph is drawn from its entry pipe.
"""

from collections.abc import Sequence
from typing import Any, Literal

from mthds.protocol.models import ValidationReport
from pydantic import Field

from pipelex.base_exceptions import ValidationErrorItem
from pipelex.core.method_trees.tree_file_reads import TreeFileRead
from pipelex.graph.graphspec import GraphSpec
from pipelex.mthds_parsing.pipelex_bundle_blueprint import PipelexBundleBlueprint
from pipelex.pipeline.blueprint_selection import select_primary_blueprint
from pipelex.pipeline.bundle_validator import DryRunOutput
from pipelex.pipeline.input_form import InputForm, OutputForm
from pipelex.pipeline.liftable_pipes import LiftablePipeEntry
from pipelex.pipeline.pipe_io_contracts import PipeIOContracts
from pipelex.pipeline.tree_files_read import TreeFilesRead, build_tree_file_readers
from pipelex.pipeline.validate_bundle import ValidatedPipeEntry, build_validated_pipes
from pipelex.tools.typing.pydantic_utils import empty_list_factory_of


class PipelexValidationReport(ValidationReport[Any]):
    """Pipelex's validation artifacts — this implementation's extensions on the
    protocol's `ValidationReport` (which declares no body fields).

    Field naming follows the brand boundary: blueprints are MTHDS-language artifacts
    (the parsed form of `.mthds` content), so the field is `bundle_blueprint` — no
    `pipelex_` prefix inside this already-Pipelex-branded envelope.
    """

    is_valid: Literal[True] = True
    """Always `True` on this report — the discriminant of the valid arm of the HTTP response
    union (mirrored by pipelex-api's `InvalidReport` `Literal[False]`). Self-describing, sits
    beside `is_runnable`: a sound bundle may still be not-yet-runnable (pending signatures)."""

    bundle_blueprint: PipelexBundleBlueprint
    """The batch's primary blueprint: first declaring `main_pipe`, else first."""

    pipe_io_contracts: PipeIOContracts = Field(default_factory=dict)
    """Per-pipe input/output contracts, keyed by namespaced `pipe_ref` (`domain.code`)."""

    input_form: InputForm
    """Per-pipe input-form descriptors (the MTHDS input-form descriptor, derived from authored
    facts — never from `json_schema`), keyed exactly like `pipe_io_contracts`. Required, no
    default: the shared-assembly rule says a report field is populated on every backend or none,
    so a backend that forgets it fails loudly instead of shipping an empty view. The HTTP route
    decides whether the field travels on the wire (absent unless a caller opts in via `views`)."""

    output_form: OutputForm
    """Per-pipe output-form descriptors — what each pipe RESOLVES TO, described with the same node
    vocabulary the input form uses, because an output is a concept ref exactly like an input is.
    Keyed exactly like `pipe_io_contracts`. Required and defaultless for the same reason
    `input_form` is: a backend that forgets it must fail loudly rather than ship an empty view.
    Read with `pipe_io_contracts[...].output.json_schema`, which states the payload's shape — the
    descriptor says what the field IS, the schema names the property it arrives under, and neither
    is sufficient alone."""

    liftable_pipes: list[LiftablePipeEntry] = Field(default_factory=empty_list_factory_of(LiftablePipeEntry))
    """Pipes that may be skipped (lifted) when an optional slot resolves absent — the
    build-time visibility that the implicit-lifting design (D3) commits to."""

    tree_files_read: dict[str, list[TreeFileRead]] = Field(
        default_factory=dict,
        description=(
            "Per pipe, the files of the method's tree the step reads, keyed by namespaced `pipe_ref` like `pipe_io_contracts`: "
            "each file by its tree path, with what the step reads it as. A PipeDocGen step reads its template and the images, "
            "stylesheets and fonts its HTML template names by literal relative URLs; a PipeFunc step reads the module of its "
            "function. A pipe that reads no file of the tree, a controller included, has an empty list."
        ),
    )

    # Derived from `tree_files_read` by `build_validation_report`, never assembled apart from it.
    tree_file_readers: dict[str, list[str]] = Field(
        default_factory=dict,
        description=(
            "The per-file view of `tree_files_read`: each tree path a step reads, in sorted order, to the namespaced refs of "
            "the pipes that read it. A file of the method's tree absent here is read by no step."
        ),
    )

    graph_spec: GraphSpec | None = None
    """Best-effort execution graph of the pipe named as the graph's target, else of the method's entry pipe;
    `None` when there is no such pipe or the graph dry-run degrades."""

    validated_pipes: list[ValidatedPipeEntry] = Field(default_factory=empty_list_factory_of(ValidatedPipeEntry))
    """Per-pipe sweep outcomes (`{pipe_ref, status}`) — the same entries as the agent-CLI envelope."""

    warnings: list[ValidationErrorItem] = Field(default_factory=empty_list_factory_of(ValidationErrorItem))
    """Advisory findings on a VALID bundle — same item shape as `validation_errors`, but they never
    flip `is_valid`. Composed by `pipelex.pipeline.advisory_warnings`: the static lints, then what the
    sweep's dry runs found without failing, such as a `PipeDocGen` template check's warnings."""

    pending_signatures: list[str] = Field(default_factory=list)
    """Qualified refs of pipes still declared as `PipeSignature` in the assembled library."""

    is_runnable: bool = True
    """`not pending_signatures` — whether the validated library is complete enough to run."""


def build_validation_report(
    *,
    blueprints: Sequence[PipelexBundleBlueprint],
    pipe_io_contracts: PipeIOContracts,
    input_form: InputForm,
    output_form: OutputForm,
    dry_run_result: dict[str, DryRunOutput],
    pending_signatures: list[str],
    tree_files_read: TreeFilesRead,
    graph_spec: GraphSpec | None = None,
    liftable_pipes: list[LiftablePipeEntry] | None = None,
    warnings: list[ValidationErrorItem] | None = None,
) -> PipelexValidationReport:
    """Assemble the canonical `PipelexValidationReport` from its ingredients.

    The single constructor every backend calls — local protocol `validate` and the hosted
    API's Temporal mapping. Selects the primary blueprint, projects the dry-run status map
    into `validated_pipes`, derives the per-file `tree_file_readers` from `tree_files_read`,
    and derives the `is_runnable` verdict.

    Args:
        blueprints: The validated batch's blueprints, in declaration order (non-empty).
        pipe_io_contracts: Per-pipe contracts from `build_pipe_io_contracts`, keyed by `pipe_ref`.
        input_form: Per-pipe input-form descriptors from `build_input_form`, keyed by `pipe_ref`.
        output_form: Per-pipe output-form descriptors from `build_output_form`, keyed the same way.
        dry_run_result: The sweep's per-pipe status map (`ValidateBundleResult.dry_run_result`).
        pending_signatures: Library-wide unsatisfied signature refs.
        tree_files_read: The files of the method's tree each pipe reads, from `build_tree_files_read`, keyed like
            `pipe_io_contracts`. Required, so a backend that forgets it fails loudly instead of reporting no file read.
        graph_spec: Best-effort graph of the target or entry pipe, when one was produced.
        liftable_pipes: Entries from `build_liftable_pipes`, when the caller computed them.
        warnings: Advisory items from `build_advisory_warnings`, when the caller computed them.

    Returns:
        The canonical report.
    """
    return PipelexValidationReport(
        bundle_blueprint=select_primary_blueprint(blueprints).blueprint,
        pipe_io_contracts=pipe_io_contracts,
        input_form=input_form,
        output_form=output_form,
        liftable_pipes=liftable_pipes or [],
        tree_files_read=tree_files_read,
        tree_file_readers=build_tree_file_readers(tree_files_read=tree_files_read),
        graph_spec=graph_spec,
        validated_pipes=build_validated_pipes(dry_run_result),
        pending_signatures=pending_signatures,
        is_runnable=not pending_signatures,
        warnings=warnings or [],
    )
