"""Which template a `PipeDocGen` step naming a `template_role` prints on, chosen from what its run carries.

The host binds files to roles for the run (`RunMetadata.template_bindings`), and run setup checks each bound file against
every step naming its role (`RunMetadata.template_binding_checks`, `pipelex.pipeline.doc_gen_template_bindings`). When
the step composes, it reads both, and prints on the bound file only when setup found it fit: a step with no binding, one
whose bound file does not fit, does not read the step's fields, or could not be read, and one whose binding no setup check judged, print on the step's
own `template_file`, or on the auto-layout of its inputs when it has none. The choice is pure, so it runs where the step
composes, in a workflow on a hosted plane, and the step records it in its execution data, so a run says which template
printed and why.
"""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from pipelex.cogt.doc_gen.doc_gen_format import DocGenFormat
from pipelex.cogt.doc_gen.document_composition import BoundTemplateFile
from pipelex.system.job_metadata import RunMetadata
from pipelex.system.template_bindings import TemplateBindingVerdict, find_template_binding, find_template_binding_check, fold_template_role


class TemplateRoleFallback(StrEnum):
    """What a step naming a role prints on when it does not print on a bound file."""

    TEMPLATE_FILE = "template_file"
    """The step's own `template_file`."""

    AUTO_LAYOUT = "auto_layout"
    """The auto-layout of the step's inputs, for a step with no `template_file`."""


class TemplateRoleFallbackReason(StrEnum):
    """Why a step naming a role does not print on a bound file."""

    NO_BINDING = "no_binding"
    """The run binds no file to the role in the step's format: the fallback is silent."""

    UNFIT = "unfit"
    """Run setup found the bound file of another format, or the step's engine's checker found it does not fit the step."""

    UNCOVERED = "uncovered"
    """The bound file does not read every field the step's own template reads, or every input of a step with none."""

    COVERAGE_UNKNOWN = "coverage_unknown"
    """The step's engine does not say which fields the bound file or the step's own template reads, so the file is not printed."""

    UNAVAILABLE = "unavailable"
    """Run setup could not read the bound file through the method file store under the run's read scope."""

    UNCHECKED = "unchecked"
    """No run setup check judged the bound file for this step, so it is not printed unchecked."""

    @classmethod
    def for_verdict(cls, *, verdict: TemplateBindingVerdict) -> "TemplateRoleFallbackReason | None":
        """The fallback a setup verdict leads to, None for a fitting file."""
        match verdict:
            case TemplateBindingVerdict.FITS:
                return None
            case TemplateBindingVerdict.UNFIT:
                return cls.UNFIT
            case TemplateBindingVerdict.UNCOVERED:
                return cls.UNCOVERED
            case TemplateBindingVerdict.COVERAGE_UNKNOWN:
                return cls.COVERAGE_UNKNOWN
            case TemplateBindingVerdict.UNAVAILABLE:
                return cls.UNAVAILABLE


class TemplateRoleChoice(BaseModel):
    """The template a step naming a role prints on in this run, and why: what its execution data records.

    Exactly one of `bound_sha256` and `fallback` is set: the bound file the step prints on, or what it prints on instead.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: str = Field(description="The template role the step names, as it names it")
    role_key: str = Field(description="The role's fold, which the run's bindings are matched by")
    bound_sha256: str | None = Field(default=None, description="The SHA-256 of the bound file the step prints on, None when it falls back")
    offered_sha256: str | None = Field(
        default=None, description="The SHA-256 of the file the run bound to the role in the step's format, printed or not; None when it binds none"
    )
    fallback: TemplateRoleFallback | None = Field(default=None, strict=False, description="What the step prints on instead of a bound file")
    reason: TemplateRoleFallbackReason | None = Field(default=None, strict=False, description="Why the step falls back")
    finding: str | None = Field(default=None, description="What run setup found in the bound file, when it does not fit or cannot be read")

    def bound_template(self) -> BoundTemplateFile | None:
        """The bound file the step prints on, as its composition names it, or None when it falls back."""
        if self.bound_sha256 is None:
            return None
        return BoundTemplateFile(role=self.role, sha256=self.bound_sha256)


def choose_template_for_role(
    *,
    role: str,
    doc_gen_format: DocGenFormat,
    pipe_ref: str,
    has_template_file: bool,
    run_metadata: RunMetadata,
) -> TemplateRoleChoice:
    """The template a step naming `role` prints on in the run `run_metadata` describes.

    Args:
        role: The step's `template_role`, as the step names it.
        doc_gen_format: The step's format, which the binding must share.
        pipe_ref: The step, as 'domain.pipe_code', which run setup's checks are keyed by.
        has_template_file: Whether the step names a `template_file`, its fallback; otherwise it falls back to the auto-layout.
        run_metadata: The run's metadata, which carries the host's bindings and run setup's checks.
    """
    role_key = fold_template_role(role=role)
    fallback = TemplateRoleFallback.TEMPLATE_FILE if has_template_file else TemplateRoleFallback.AUTO_LAYOUT
    binding = find_template_binding(template_bindings=run_metadata.template_bindings, role=role, doc_gen_format=doc_gen_format)
    if binding is None:
        return TemplateRoleChoice(role=role, role_key=role_key, fallback=fallback, reason=TemplateRoleFallbackReason.NO_BINDING)
    check = find_template_binding_check(checks=run_metadata.template_binding_checks, pipe_ref=pipe_ref, sha256=binding.sha256)
    if check is None:
        return TemplateRoleChoice(
            role=role, role_key=role_key, offered_sha256=binding.sha256, fallback=fallback, reason=TemplateRoleFallbackReason.UNCHECKED
        )
    reason = TemplateRoleFallbackReason.for_verdict(verdict=check.verdict)
    if reason is None:
        return TemplateRoleChoice(role=role, role_key=role_key, bound_sha256=binding.sha256, offered_sha256=binding.sha256)
    return TemplateRoleChoice(role=role, role_key=role_key, offered_sha256=binding.sha256, fallback=fallback, reason=reason, finding=check.finding)
