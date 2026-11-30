"""`template_bindings`: the office templates a host binds to the template roles a run's `PipeDocGen` steps name.

A `PipeDocGen` step may name a **template role** (`template_role`, such as "letterhead") rather than, or beside, a
template file of its method: the role says what kind of template the step prints on, never which one. Which file plays
that role is decided per run by whoever runs the method, so the method that names "letterhead" prints the letterhead of
the team running it. **The runtime does not know what an organization is, and must not learn** (`pipelex.system.run_extras`
states the rule): the host resolves the roles to files and hands the run its **template bindings**, a list of
`{role_key, format, sha256}`, and the runtime only matches a step's role to a binding.

**A binding names its file by content hash.** The print reads the bound file through the method file store's
`read_blob(sha256, read_scope)`, the seam every method file is read through, so the host puts the file where its method
files are read from, under the run's read scope, and a file replaced mid-run cannot change what the run prints.

**Roles match by a fold**, `fold_template_role`: Unicode NFKC, then case folding, then trimmed of surrounding blanks.
"Letterhead" in a method matches "letterhead" in a host's binding, and so do a full-width or a padded spelling. A binding
is held to one file per folded role and format, so a step's lookup is never ambiguous.

**A bound file must fit the step.** Most templates a host binds are brand shells that do not carry a method's fields, so
run setup checks each bound file against every step naming its role, with that step's engine's template checker, and
holds it to the fields the step prints: the file must read every field the step's own `template_file` reads, or every
input of a step printing on its auto-layout (`pipelex.cogt.doc_gen.template_field_reads`). It records the verdict on the
run (`TemplateBindingCheck`): a fitting file is printed, an unfit, uncovered or unreadable one, or one whose coverage the
engine cannot tell, is
skipped with a warning and the step prints on its own `template_file` or its auto-layout, and a step with no binding falls
back silently. A step whose binding no setup check judged, which only a run built without run setup can hold, falls back
too: a file nobody checked is never printed.
"""

import unicodedata
from enum import StrEnum

from mthds.method_tree.digest import is_sha256_hex
from pydantic import BaseModel, ConfigDict, Field, field_validator

from pipelex.cogt.doc_gen.doc_gen_format import DocGenFormat
from pipelex.system.exceptions import RunParameterError

# The longest role key a binding takes, in characters. A host's roles are short names ("letterhead", "report"); the
# bound keeps a key, which is quoted into log lines, from carrying an unbounded payload.
TEMPLATE_ROLE_KEY_MAX_LENGTH = 128

# How many bindings one run may carry. A host binds at most one file per role and format, from a set of templates a
# person curates, so a run never needs many; the bound keeps an unbounded list off the run's metadata, which crosses
# every process boundary with the run.
TEMPLATE_BINDINGS_MAX_ENTRIES = 64


def holds_control_character(*, text: str) -> bool:
    """Whether `text` holds a character of Unicode category C (a control, format or unassigned character), which no role holds."""
    return any(unicodedata.category(character).startswith("C") for character in text)


def fold_template_role(*, role: str) -> str:
    """The form two template roles are compared by: Unicode NFKC, then case folded, then trimmed of surrounding blanks.

    A method's `template_role` and a host's binding match when their folds are equal, so "Letterhead", " letterhead "
    and the word spelled in full-width Latin letters all name the role "letterhead".
    """
    return unicodedata.normalize("NFKC", role).casefold().strip()


class TemplateBinding(BaseModel):
    """One office template a host binds to a template role, for one run: the role, the file's format, and its content hash.

    Host-computed and opaque to the runtime beyond this shape: the host decides which file plays the role for whoever
    runs the method, and the runtime reads the file by its hash through the method file store, under the run's read scope.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    role_key: str = Field(
        min_length=1,
        max_length=TEMPLATE_ROLE_KEY_MAX_LENGTH,
        description=(
            "The template role the file plays, such as 'letterhead'. Matched against a step's `template_role` by their folds, "
            "Unicode NFKC, then case folded, then trimmed, so the host may send it folded or as written."
        ),
    )
    format: DocGenFormat = Field(
        strict=False, description="The file's format, an office format: 'docx', 'xlsx' or 'pptx'. A step uses the binding of its own format."
    )
    sha256: str = Field(description="The SHA-256 of the file's bytes, 64 lowercase hexadecimal digits, by which the method file store serves it")

    @field_validator("role_key")
    @classmethod
    def _validate_role_key(cls, value: str) -> str:
        # The key is quoted into log lines and the step's execution data, so a control character could forge a line.
        if holds_control_character(text=value):
            msg = "A template binding's role_key holds a control character: a role is a short name, such as 'letterhead'."
            raise ValueError(msg)
        if not fold_template_role(role=value):
            msg = "A template binding's role_key is blank: it names the role the file plays, such as 'letterhead'."
            raise ValueError(msg)
        return value

    @field_validator("format")
    @classmethod
    def _validate_office_format(cls, value: DocGenFormat) -> DocGenFormat:
        if value.is_template_html:
            msg = (
                f"A template binding binds an office file, 'docx', 'xlsx' or 'pptx', not '{value}': a 'pdf' step's template "
                "is HTML of its method, which no run binds."
            )
            raise ValueError(msg)
        return value

    @field_validator("sha256")
    @classmethod
    def _validate_sha256(cls, value: str) -> str:
        if not is_sha256_hex(value):
            msg = "A template binding's sha256 is the SHA-256 of the file's bytes, as 64 lowercase hexadecimal digits."
            raise ValueError(msg)
        return value

    @property
    def folded_role(self) -> str:
        """The role key's fold, which a step's role is matched against."""
        return fold_template_role(role=self.role_key)


def validate_template_bindings(*, value: list[TemplateBinding]) -> list[TemplateBinding]:
    """Return `value` if it is a usable list of template bindings, else raise `RunParameterError`.

    Each binding's shape is its model's check; this one checks the list: at most `TEMPLATE_BINDINGS_MAX_ENTRIES`
    bindings, and at most one per folded role and format, so the file a step prints on is never a guess.

    Raises:
        RunParameterError: the list is too long, or binds two files to one role and format.
    """
    if len(value) > TEMPLATE_BINDINGS_MAX_ENTRIES:
        msg = f"Invalid template_bindings: {len(value)} bindings, at most {TEMPLATE_BINDINGS_MAX_ENTRIES} are accepted."
        raise RunParameterError(msg)
    seen: set[tuple[str, DocGenFormat]] = set()
    for binding in value:
        key = (binding.folded_role, binding.format)
        if key in seen:
            msg = (
                f"Invalid template_bindings: two files are bound to the role '{binding.folded_role}' in the '{binding.format}' "
                "format. Bind one file per role and format."
            )
            raise RunParameterError(msg)
        seen.add(key)
    return value


def find_template_binding(*, template_bindings: list[TemplateBinding], role: str, doc_gen_format: DocGenFormat) -> TemplateBinding | None:
    """The binding of a step's role in its format, matched by their folds, or None when the host bound none."""
    folded_role = fold_template_role(role=role)
    for binding in template_bindings:
        if binding.folded_role == folded_role and binding.format == doc_gen_format:
            return binding
    return None


class TemplateBindingVerdict(StrEnum):
    """What run setup found when it checked a bound file against a step naming its role."""

    FITS = "fits"
    """The step's engine's checker found no error, and the file reads every field the step's own template reads, or
    every input of a step with none: the step prints on the bound file."""

    UNFIT = "unfit"
    """The file is not of the step's format, or the checker found errors, or failed on it: the step falls back."""

    UNCOVERED = "uncovered"
    """The checker found no error, but the file does not read every field the step's own template reads, or every input
    of a step with none, so it would print without the step's data: the step falls back."""

    COVERAGE_UNKNOWN = "coverage_unknown"
    """The checker found no error, but the step's engine does not say which fields the file, or the step's own template,
    reads, or the step's own template could not be read, so the file is not shown to carry the step's data: the step
    falls back."""

    UNAVAILABLE = "unavailable"
    """The method file store serves no bytes of that hash under the run's read scope, or other bytes: the step falls back."""

    @property
    def is_fit(self) -> bool:
        match self:
            case TemplateBindingVerdict.FITS:
                return True
            case (
                TemplateBindingVerdict.UNFIT
                | TemplateBindingVerdict.UNCOVERED
                | TemplateBindingVerdict.COVERAGE_UNKNOWN
                | TemplateBindingVerdict.UNAVAILABLE
            ):
                return False


class TemplateBindingCheck(BaseModel):
    """Run setup's verdict on one bound file for one step naming its role, which the step reads when it composes.

    Runtime-computed: a host states the bindings and never their checks. The check rides the run's metadata, so a step
    composing in another process, such as a workflow on a hosted plane, reads the verdict setup reached.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    pipe_ref: str = Field(description="The step the file was checked for, as 'domain.pipe_code'")
    sha256: str = Field(description="The bound file's SHA-256")
    verdict: TemplateBindingVerdict = Field(strict=False)
    finding: str | None = Field(
        default=None, description="Why the file does not fit or cannot be read, in the checker's or run setup's words; None when it fits"
    )


def find_template_binding_check(*, checks: list[TemplateBindingCheck], pipe_ref: str, sha256: str) -> TemplateBindingCheck | None:
    """Run setup's verdict on the file `sha256` for the step `pipe_ref`, or None when setup judged none."""
    for check in checks:
        if check.pipe_ref == pipe_ref and check.sha256 == sha256:
            return check
    return None
