"""Shared template lints, applied by every pipe that renders authored templates over its inputs
(PipeLLM prompts, PipeCompose templates and construct templates, PipeImgGen and PipeSearch prompts,
PipeJudge prompts and questions, PipeCondition expressions, PipeSpeechGen texts, PipeDocGen HTML
templates and filenames):

- the guard-lint (optionals design D7): each reference to a declared-optional (`?`) input must be
  guarded, otherwise validation fails with `OPTIONAL_INPUT_UNGUARDED` and the precise fix;
- the item-guard lint: each read of a field of an item of an input declared `X?[]` must be guarded, since the item may be
  missing, otherwise validation fails with the same error;
- the private-name lint: a template may not read, with a dot, a name starting with an underscore,
  other than the metadata fields of an input, otherwise validation fails with `TEMPLATE_PRIVATE_NAME`.
  The template sandbox refuses the same reads at render time; this lint turns the visible ones into a
  located error.

Both judge what the author wrote, and write nothing a run reads, so a load of templates already judged skips them
(`trusting_authored_templates`): the worker's load of a library crate its runner validated.
"""

from mthds.protocol.problem.registry import MethodOptionalUnhandledSite

from pipelex.cogt.templating.template_preprocessor import rewrite_template_sigils
from pipelex.core.pipes.exceptions import PipeValidationError
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.stuffs.stuff_artefact import StuffArtefact
from pipelex.tools.jinja2.exceptions import Jinja2DetectVariablesError
from pipelex.tools.jinja2.jinja2_item_guards import detect_unguarded_item_reads
from pipelex.tools.jinja2.jinja2_optional_guards import detect_unguarded_optional_references
from pipelex.tools.jinja2.jinja2_parsing import are_authored_templates_trusted
from pipelex.tools.jinja2.jinja2_private_names import detect_private_name_references
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.validation_error_types import PipeValidationErrorType


def lint_authored_template(
    *,
    pipe_code: str,
    domain_code: str | None,
    inputs: InputStuffSpecs,
    template_source: str,
    template_category: TemplateCategory,
    template_label: str,
) -> None:
    """Run every template lint over one authored template of a pipe: private names, optional inputs, items that may be missing.

    Args:
        pipe_code: The pipe being validated (for the error).
        domain_code: The pipe's domain (for the error).
        inputs: The pipe's declared inputs.
        template_source: The authored template source.
        template_category: The template's category (LLM_PROMPT, EXPRESSION, ...).
        template_label: Which template this is, for the message.
    """
    if are_authored_templates_trusted():
        return
    lint_template_private_names(
        pipe_code=pipe_code,
        domain_code=domain_code,
        template_source=template_source,
        template_category=template_category,
        template_label=template_label,
    )
    lint_optional_input_guards(
        pipe_code=pipe_code,
        domain_code=domain_code,
        inputs=inputs,
        template_source=template_source,
        template_category=template_category,
        template_label=template_label,
    )
    lint_missing_item_guards(
        pipe_code=pipe_code,
        domain_code=domain_code,
        inputs=inputs,
        template_source=template_source,
        template_category=template_category,
        template_label=template_label,
    )


def lint_optional_input_guards(
    *,
    pipe_code: str,
    domain_code: str | None,
    inputs: InputStuffSpecs,
    template_source: str,
    template_category: TemplateCategory,
    template_label: str,
) -> None:
    """Raise `OPTIONAL_INPUT_UNGUARDED` when the template references a declared-optional input
    without a guard.

    The template is given in authored form: sigils (`@var`, `@?var`, `$var`) are rewritten to
    their Jinja2 form before the walk, so `@?var` counts as a guard and a plain `@var` on an
    optional input counts as an unguarded reference (the `tag` filter raises on an undefined
    value at render time).

    Args:
        pipe_code: The pipe being validated (for the error).
        domain_code: The pipe's domain (for the error).
        inputs: The pipe's declared inputs — optional (`?`) ones drive the lint.
        template_source: The authored template source.
        template_category: The template's category (LLM_PROMPT, EXPRESSION, ...).
        template_label: Which template this is, for the message ("prompt", "system_prompt",
            "template", "expression", "construct field 'x'").
    """
    if are_authored_templates_trusted():
        return
    optional_variable_names = {input_name for input_name, stuff_spec in inputs.root.items() if stuff_spec.presence.is_optional}
    if not optional_variable_names:
        return
    try:
        findings = detect_unguarded_optional_references(
            template_category=template_category,
            template_source=rewrite_template_sigils(template_source),
            optional_variable_names=optional_variable_names,
        )
    except Jinja2DetectVariablesError:
        # An unparseable template is not this lint's concern: the template-parsing gates
        # (blueprint validation, the dry-run variable detection) report syntax errors through
        # their own typed channels. Raising here — often inside a pydantic model validator —
        # would leak an internal exception type past callers expecting ValidationError.
        return
    if not findings:
        return
    finding = findings[0]
    msg = (
        f"In the {template_label} of pipe '{pipe_code}', the reference '{{{{ {finding.path} }}}}' uses the optional input "
        f"'{finding.variable_name}' unguarded — when the value is absent, the variable is undefined in the template. "
        f"Guard every use: write `@?{finding.variable_name}` instead of `@{finding.variable_name}`, wrap the block in "
        f"`{{% if {finding.variable_name} %}}...{{% endif %}}`, or use an inline conditional "
        f"(`... if {finding.variable_name} is defined else ...`)."
    )
    raise PipeValidationError(
        message=msg,
        error_type=PipeValidationErrorType.OPTIONAL_INPUT_UNGUARDED,
        domain_code=domain_code,
        pipe_code=pipe_code,
        variable_names=[finding.variable_name],
        explanation=f"Unguarded reference '{finding.path}' to optional input '{finding.variable_name}' in the {template_label}.",
    ).with_params(input=finding.variable_name, site=MethodOptionalUnhandledSite.TEMPLATE)


def lint_missing_item_guards(
    *,
    pipe_code: str,
    domain_code: str | None,
    inputs: InputStuffSpecs,
    template_source: str,
    template_category: TemplateCategory,
    template_label: str,
) -> None:
    """Raise `OPTIONAL_INPUT_UNGUARDED` when the template reads a field of an item of an input declared `X?[]` without a guard.

    A missing item leaves a gap in its place, which has no field. The list itself needs no guard, since it is never absent.

    Args:
        pipe_code: The pipe being validated (for the error).
        domain_code: The pipe's domain (for the error).
        inputs: The pipe's declared inputs, whose lists declared `X?[]` drive the lint.
        template_source: The authored template source.
        template_category: The template's category (LLM_PROMPT, EXPRESSION, ...).
        template_label: Which template this is, for the message ("prompt", "system_prompt",
            "template", "expression", "construct field 'x'").
    """
    if are_authored_templates_trusted():
        return
    list_variable_names = {input_name for input_name, stuff_spec in inputs.root.items() if stuff_spec.optional_items}
    if not list_variable_names:
        return
    try:
        findings = detect_unguarded_item_reads(
            template_category=template_category,
            template_source=rewrite_template_sigils(template_source),
            list_variable_names=list_variable_names,
        )
    except Jinja2DetectVariablesError:
        # An unparseable template is not this lint's concern, for the reason the guard-lint gives.
        return
    if not findings:
        return
    finding = findings[0]
    concept_ref = inputs.root[finding.variable_name].concept.concept_ref
    msg = (
        f"In the {template_label} of pipe '{pipe_code}', '{finding.path}' reads a field of an item of '{finding.variable_name}', and "
        f"the items of a list declared '{concept_ref}?[]' may be missing. {finding.remedy} To read only the items "
        f"that exist, declare the input '{concept_ref}[]'."
    )
    raise PipeValidationError(
        message=msg,
        error_type=PipeValidationErrorType.OPTIONAL_INPUT_UNGUARDED,
        domain_code=domain_code,
        pipe_code=pipe_code,
        variable_names=[finding.variable_name],
    ).with_params(input=finding.variable_name, site=MethodOptionalUnhandledSite.TEMPLATE)


def lint_template_private_names(
    *,
    pipe_code: str,
    domain_code: str | None,
    template_source: str,
    template_category: TemplateCategory,
    template_label: str,
) -> None:
    """Raise `TEMPLATE_PRIVATE_NAME` when the template reads, with a dot, a name starting with an
    underscore that is not one of the metadata fields an input declares (`_stuff_name`, `_content_class`, ...).

    The template is given in authored form, like the guard-lint's. Only dot reads written in the
    template are seen here: a bracketed key may be a plain dict's data, which only the render can tell,
    and the template sandbox refuses the rest at render time.

    Args:
        pipe_code: The pipe being validated (for the error).
        domain_code: The pipe's domain (for the error).
        template_source: The authored template source.
        template_category: The template's category (LLM_PROMPT, EXPRESSION, ...).
        template_label: Which template this is, for the message ("prompt", "system_prompt",
            "template", "expression", "construct field 'x'").
    """
    if are_authored_templates_trusted():
        return
    allowed_private_names = StuffArtefact.__template_surface__.private_names
    try:
        refused_names = detect_private_name_references(
            template_category=template_category,
            template_source=rewrite_template_sigils(template_source),
            allowed_private_names=allowed_private_names,
        )
    except Jinja2DetectVariablesError:
        # An unparseable template is not this lint's concern, for the reason the guard-lint gives.
        return
    if not refused_names:
        return
    refused_name = refused_names[0]
    allowed_list = ", ".join(f"'{name}'" for name in sorted(allowed_private_names))
    msg = (
        f"In the {template_label} of pipe '{pipe_code}', the template reads '{refused_name}', a name starting with an underscore. "
        f"Templates read the public fields of their inputs; the only underscore names a dot may read are an input's metadata fields: "
        f"{allowed_list}. A key of a plain dict is read with brackets: record['_id']."
    )
    raise PipeValidationError(
        message=msg,
        error_type=PipeValidationErrorType.TEMPLATE_PRIVATE_NAME,
        domain_code=domain_code,
        pipe_code=pipe_code,
        variable_names=list(refused_names),
        explanation=f"The {template_label} reads the private name '{refused_name}'.",
    )
