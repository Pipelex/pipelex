"""Run setup's check of the office templates a run's host binds to the roles its `PipeDocGen` steps name, before any step starts.

A host binds files to template roles for a run (`pipelex.system.template_bindings`), and most files a host binds are brand
shells that do not carry a given method's fields. So once the run's library is loaded, and before any step starts, every
`PipeDocGen` step of the library naming a role the run binds in its format is checked against the bound file: the file is
read through the method file store by its hash, under the run's read scope, refused when it is not of the step's format,
and handed to the step's engine's template checker with the shapes of the step's inputs, as run setup checks a template a
run input supplies (`pipelex.pipeline.doc_gen_template_inputs`). The checker only looks from the template towards the
step's fields, so a brand shell with no placeholder would pass it: a file it finds no error in must also read every field
the step's own `template_file` reads, or every input of a step falling back to its auto-layout, as the engine reports
both (`DocGenWorkerAbstract.read_template_fields`, `pipelex.cogt.doc_gen.template_field_reads`), and an engine that does
not say what a template reads leaves the file unprinted. Unlike the check of a template input, which refuses the run as
the caller's, a bound file that does not fit is the host's choice and refuses nothing: the step prints on its own
fallback, and a warning says so.

Every step of the library is checked, not only those certain to run, since a step's fit depends only on its declared
inputs and its fill, never on the run's data, and a step a condition reaches must not print a file nobody checked. The
verdicts ride the run's metadata (`TemplateBindingCheck`), so a step composing in another process reads the verdict this
check reached (`pipelex.pipe_operators.doc_gen.template_role_choice`).
"""

import asyncio

from pipelex import log
from pipelex.base_exceptions import PipelexError
from pipelex.cogt.content_generation.doc_gen_bound_template import read_bound_template
from pipelex.cogt.doc_gen.doc_gen_engine import get_doc_gen_inference_model
from pipelex.cogt.doc_gen.doc_gen_format import DocGenSource
from pipelex.cogt.doc_gen.doc_gen_worker_abstract import DocGenWorkerAbstract
from pipelex.cogt.doc_gen.doc_gen_worker_factory import DocGenWorkerFactory
from pipelex.cogt.doc_gen.document_composition import BoundTemplateFile, bound_template_name
from pipelex.cogt.doc_gen.sheet_range import SHEET_RANGE_REFUSALS
from pipelex.cogt.doc_gen.template_check import TemplateCheckRequest, TemplateFinding, TemplateFindingSeverity
from pipelex.cogt.doc_gen.template_field_reads import TemplateFieldReads, uncovered_field_paths
from pipelex.cogt.doc_gen.template_input_format import judge_file_format
from pipelex.core.method_trees.exceptions import MethodFileUnavailableError
from pipelex.core.method_trees.method_files import read_method_file
from pipelex.interpreter_hub import get_pipes
from pipelex.pipe_operators.doc_gen.pipe_doc_gen import PipeDocGen
from pipelex.runtime_hub import get_report_delegate
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.template_bindings import TemplateBinding, TemplateBindingCheck, TemplateBindingVerdict, find_template_binding
from pipelex.tools.log.error_fields import error_fields
from pipelex.tools.misc.filetype_utils import describe_file_format


async def check_doc_gen_template_bindings(*, template_bindings: list[TemplateBinding], read_scope: str | None) -> list[TemplateBindingCheck]:
    """Check each bound file against every `PipeDocGen` step of the current library naming its role, in its format.

    Args:
        template_bindings: The host's bindings for the run, already validated.
        read_scope: The run's read scope, under which each bound file is read.

    Returns:
        One verdict per step naming a bound role and per bound file; empty when the run binds nothing.
    """
    if not template_bindings:
        return []
    # The steps naming a bound role, grouped by the file bound to it, so each file is read once and its bytes released
    # before the next is read: a run's setup holds one bound file at a time, whatever the number of bindings.
    steps_by_file: dict[str, list[tuple[PipeDocGen, BoundTemplateFile]]] = {}
    checked_steps: set[int] = set()
    for pipe in get_pipes():
        # A dependency's step may be listed under two keys, as the same step.
        if not isinstance(pipe, PipeDocGen) or pipe.template_role is None or id(pipe) in checked_steps:
            continue
        checked_steps.add(id(pipe))
        binding = find_template_binding(template_bindings=template_bindings, role=pipe.template_role, doc_gen_format=pipe.doc_gen_format)
        if binding is None:
            continue
        bound_file = BoundTemplateFile(role=pipe.template_role, sha256=binding.sha256)
        steps_by_file.setdefault(binding.sha256, []).append((pipe, bound_file))
    checks: dict[tuple[str, str], TemplateBindingCheck] = {}
    for steps in steps_by_file.values():
        read_file = await _read_or_refusal(bound_file=steps[0][1], read_scope=read_scope)
        for pipe_doc_gen, bound_file in steps:
            check = await _check_bound_file(pipe_doc_gen=pipe_doc_gen, bound_file=bound_file, read_file=read_file, read_scope=read_scope)
            key = (check.pipe_ref, check.sha256)
            # Two distinct steps sharing a reference share a verdict, so the file prints only if it fits both.
            previous_check = checks.get(key)
            if previous_check is None or previous_check.verdict.is_fit:
                checks[key] = check
    for check in checks.values():
        if not check.verdict.is_fit:
            log.warning(
                "A bound template does not fit its step and was skipped",
                fields={"pipe_ref": check.pipe_ref, "template_sha256": check.sha256, "verdict": check.verdict, "finding": check.finding or ""},
            )
    return list(checks.values())


async def _read_or_refusal(*, bound_file: BoundTemplateFile, read_scope: str | None) -> bytes | MethodFileUnavailableError:
    """The bound file's bytes, or the refusal of their read, which leaves the step on its fallback."""
    try:
        return await read_bound_template(bound_file=bound_file, read_scope=read_scope)
    except MethodFileUnavailableError as exc:
        return exc


async def _check_bound_file(
    *, pipe_doc_gen: PipeDocGen, bound_file: BoundTemplateFile, read_file: bytes | MethodFileUnavailableError, read_scope: str | None
) -> TemplateBindingCheck:
    """The verdict on one bound file for one step: read, of the step's format, found fit by the step's engine's checker,
    and reading every field the step's own template reads, or every input of a step with none.
    """
    pipe_ref = pipe_doc_gen.pipe_ref
    if isinstance(read_file, MethodFileUnavailableError):
        return TemplateBindingCheck(
            pipe_ref=pipe_ref, sha256=bound_file.sha256, verdict=TemplateBindingVerdict.UNAVAILABLE, finding=read_file.message
        )
    doc_gen_format = pipe_doc_gen.doc_gen_format
    # The check opens the file's archive, which costs its number of entries, so it runs on a worker thread.
    try:
        file_format = await asyncio.to_thread(judge_file_format, data=read_file, mime_type=None, file_name=None)
    except WorkRefusedError as exc:
        # The host chose the file, not the caller, and the step prints on its own fallback without it.
        return TemplateBindingCheck(pipe_ref=pipe_ref, sha256=bound_file.sha256, verdict=TemplateBindingVerdict.UNFIT, finding=exc.message)
    if file_format != doc_gen_format.suffix:
        file_desc = describe_file_format(format_key=file_format, mime_type=None) if file_format is not None else "a file of no known format"
        expected_desc = describe_file_format(format_key=doc_gen_format.suffix, mime_type=None)
        finding = f"The file bound to the role '{bound_file.role}' is {file_desc}, and the step prints {expected_desc}."
        return TemplateBindingCheck(pipe_ref=pipe_ref, sha256=bound_file.sha256, verdict=TemplateBindingVerdict.UNFIT, finding=finding)
    worker = _template_checker(pipe_doc_gen=pipe_doc_gen)
    bound_request = _check_request(pipe_doc_gen=pipe_doc_gen, template=read_file, template_name=bound_template_name(role=bound_file.role))
    findings = await _engine_findings(pipe_doc_gen=pipe_doc_gen, worker=worker, request=bound_request)
    errors = [finding for finding in findings if finding.severity.is_error]
    if errors:
        finding_text = "; ".join(finding.message + (f" ({finding.location})" if finding.location else "") for finding in errors)
        return TemplateBindingCheck(pipe_ref=pipe_ref, sha256=bound_file.sha256, verdict=TemplateBindingVerdict.UNFIT, finding=finding_text)
    for warning in findings:
        log.warning(
            "The template check of a PipeDocGen found a warning in its template file",
            fields={"pipe_code": pipe_doc_gen.code, "template_file": bound_template_name(role=bound_file.role), "finding_message": warning.message},
        )
    coverage_gap = await _coverage_gap(
        pipe_doc_gen=pipe_doc_gen, bound_file=bound_file, worker=worker, bound_request=bound_request, read_scope=read_scope
    )
    if coverage_gap is not None:
        verdict, finding = coverage_gap
        return TemplateBindingCheck(pipe_ref=pipe_ref, sha256=bound_file.sha256, verdict=verdict, finding=finding)
    return TemplateBindingCheck(pipe_ref=pipe_ref, sha256=bound_file.sha256, verdict=TemplateBindingVerdict.FITS)


async def _coverage_gap(
    *,
    pipe_doc_gen: PipeDocGen,
    bound_file: BoundTemplateFile,
    worker: DocGenWorkerAbstract,
    bound_request: TemplateCheckRequest,
    read_scope: str | None,
) -> tuple[TemplateBindingVerdict, str] | None:
    """Why the bound file is not shown to read the step's data, as a verdict and a finding; None when it reads all of it.

    The file must read every field path the step's own `template_file` reads, as the step's engine reports both
    (`DocGenWorkerAbstract.read_template_fields`), or, for a step with no `template_file`, which falls back to the
    auto-layout of all its inputs, every input. An engine that does not say what a template reads, a report that fails,
    and a step's own template that cannot be read all leave the coverage unknown, and the file is not printed.
    """
    bound_name = bound_template_name(role=bound_file.role)
    bound_reads = await _field_reads(pipe_doc_gen=pipe_doc_gen, worker=worker, request=bound_request)
    if bound_reads is None:
        return TemplateBindingVerdict.COVERAGE_UNKNOWN, _UNKNOWN_READS_FINDING.format(template=bound_name)
    required: list[str]
    if pipe_doc_gen.template_file is None:
        required = list(bound_request.inputs)
    else:
        own_name = f"the step's template file '{pipe_doc_gen.template_file}'"
        own_template = await _read_own_template(pipe_doc_gen=pipe_doc_gen, read_scope=read_scope)
        if own_template is None:
            return TemplateBindingVerdict.COVERAGE_UNKNOWN, _UNREADABLE_OWN_TEMPLATE_FINDING.format(template=own_name, bound=bound_name)
        own_request = _check_request(pipe_doc_gen=pipe_doc_gen, template=own_template, template_name=pipe_doc_gen.template_file)
        own_reads = await _field_reads(pipe_doc_gen=pipe_doc_gen, worker=worker, request=own_request)
        if own_reads is None:
            return TemplateBindingVerdict.COVERAGE_UNKNOWN, _UNKNOWN_READS_FINDING.format(template=own_name)
        required = sorted(own_reads.paths)
    uncovered = uncovered_field_paths(required=required, reads=bound_reads)
    if not uncovered:
        return None
    quoted = ", ".join(f"'{path}'" for path in uncovered)
    what = f"the field {quoted}" if len(uncovered) == 1 else f"the fields {quoted}"
    if pipe_doc_gen.template_file is None:
        reason = "which the step prints in the auto-layout of its inputs, having no template file"
        what = f"the input {quoted}" if len(uncovered) == 1 else f"the inputs {quoted}"
    else:
        reason = f"which the step's template file '{pipe_doc_gen.template_file}' reads"
    finding = f"{bound_name[0].upper()}{bound_name[1:]} does not read {what}, {reason}, so it would print without them."
    return TemplateBindingVerdict.UNCOVERED, finding


# What run setup says of a template whose engine does not report the fields it reads, which leaves the bound file unprinted.
_UNKNOWN_READS_FINDING = "The step's engine does not say which fields {template} reads, so the bound template is not shown to read the step's data."
# What run setup says when the step's own template cannot be read, its store's words going to the operator's log alone.
_UNREADABLE_OWN_TEMPLATE_FINDING = "Run setup could not read {template}, so {bound} is not shown to read the fields it reads."


async def _read_own_template(*, pipe_doc_gen: PipeDocGen, read_scope: str | None) -> bytes | None:
    """The bytes of the step's own template file, read through the method file store; None when it cannot be read."""
    file_ref = pipe_doc_gen.template_file_ref
    if file_ref is None:
        return None
    try:
        return await read_method_file(file_ref=file_ref, read_scope=read_scope)
    except MethodFileUnavailableError as exc:
        log.warning(
            "Run setup could not read the template file of a step naming a role",
            fields={"pipe_ref": pipe_doc_gen.pipe_ref, **error_fields(exc=exc)},
        )
        return None


def _template_checker(*, pipe_doc_gen: PipeDocGen) -> DocGenWorkerAbstract:
    """The worker of the step's engine for a template file, whose checker judges the bound file and the step's own template."""
    doc_gen_setting = pipe_doc_gen.resolve_engine(source=DocGenSource.TEMPLATE_FILE)
    inference_model = get_doc_gen_inference_model(
        model_handle=doc_gen_setting.model, doc_gen_format=pipe_doc_gen.doc_gen_format, source=DocGenSource.TEMPLATE_FILE, pipe_code=pipe_doc_gen.code
    )
    return DocGenWorkerFactory.make_doc_gen_worker(inference_model=inference_model, reporting_delegate=get_report_delegate())


def _check_request(*, pipe_doc_gen: PipeDocGen, template: bytes, template_name: str) -> TemplateCheckRequest:
    """The request a template is checked with at run setup: the shapes of the step's inputs and its fill, and no data.

    No data, as run setup's check of a template input sends none: a file that fits the step's structure fits every run of it.
    """
    return TemplateCheckRequest(
        format=pipe_doc_gen.doc_gen_format,
        template=template,
        template_name=template_name,
        inputs=pipe_doc_gen.input_shapes(),
        data=None,
        table_fill=pipe_doc_gen.table_fill,
        match_on=pipe_doc_gen.match_on,
        match_row=pipe_doc_gen.match_row,
        cells=pipe_doc_gen.cells,
        sheet_range=pipe_doc_gen.sheet_range,
    )


async def _engine_findings(*, pipe_doc_gen: PipeDocGen, worker: DocGenWorkerAbstract, request: TemplateCheckRequest) -> list[TemplateFinding]:
    """What the step's engine's template checker finds in the bound file, a check that failed on it being one error finding."""
    try:
        return await asyncio.to_thread(worker.check_template, request=request)
    except SHEET_RANGE_REFUSALS as exc:
        return [_error_finding(message=exc.message)]
    except PipelexError as exc:
        # A refusal the checker raised on purpose: the bound file is the host's choice, so it leaves the step on its fallback.
        return [_check_failed_finding(pipe_doc_gen=pipe_doc_gen, exc=exc)]
    except Exception as exc:  # ruff: ignore[blind-except]
        # Dynamic plugin dispatch: a checker is plugin code whose exceptions cannot be enumerated, and anything else it
        # raises is a check that failed on this file, which leaves the step on its fallback rather than failing the run.
        return [_check_failed_finding(pipe_doc_gen=pipe_doc_gen, exc=exc)]


async def _field_reads(*, pipe_doc_gen: PipeDocGen, worker: DocGenWorkerAbstract, request: TemplateCheckRequest) -> TemplateFieldReads | None:
    """The field paths the step's engine says a template reads, None when it does not say or fails to."""
    try:
        return await asyncio.to_thread(worker.read_template_fields, request=request)
    except Exception as exc:  # ruff: ignore[blind-except]
        # Dynamic plugin dispatch: the report is plugin code whose exceptions cannot be enumerated, and a report that
        # fails leaves the coverage unknown, which leaves the step on its fallback rather than failing the run.
        log.warning(
            "A template's field report failed at run setup, so its coverage is unknown",
            fields={"pipe_ref": pipe_doc_gen.pipe_ref, **error_fields(exc=exc, validated_type=TemplateFieldReads)},
        )
        return None


# What a failed check says of a bound file. The finding reaches the step's execution data, which the caller reads, so it
# never carries the engine's own words, which may name the server's paths or endpoints: those go to the operator's log.
_CHECK_FAILED_FINDING = "The engine's template check failed on the bound file."


def _check_failed_finding(*, pipe_doc_gen: PipeDocGen, exc: Exception) -> TemplateFinding:
    """The finding of a check that failed on a bound file, the failure's own words going to the operator's log alone."""
    log.warning(
        "A template check failed on a bound template, which was skipped",
        fields={"pipe_ref": pipe_doc_gen.pipe_ref, **error_fields(exc=exc)},
    )
    return _error_finding(message=_CHECK_FAILED_FINDING)


def _error_finding(*, message: str) -> TemplateFinding:
    return TemplateFinding(severity=TemplateFindingSeverity.ERROR, message=message)
