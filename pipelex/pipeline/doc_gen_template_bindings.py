"""Run setup's check of the office templates a run's host binds to the roles its `PipeDocGen` steps name, before any step starts.

A host binds files to template roles for a run (`pipelex.system.template_bindings`), and most files a host binds are brand
shells that do not carry a given method's fields. So once the run's library is loaded, and before any step starts, every
`PipeDocGen` step of the library naming a role the run binds in its format is checked against the bound file: the file is
read through the method file store by its hash, under the run's read scope, refused when it is not of the step's format,
and handed to the step's engine's template checker with the shapes of the step's inputs, as run setup checks a template a
run input supplies (`pipelex.pipeline.doc_gen_template_inputs`). Unlike that check, which refuses the run as the
caller's, a bound file that does not fit is the host's choice and refuses nothing: the step prints on its own fallback,
and a warning says so.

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
from pipelex.cogt.doc_gen.doc_gen_worker_factory import DocGenWorkerFactory
from pipelex.cogt.doc_gen.document_composition import BoundTemplateFile, bound_template_name
from pipelex.cogt.doc_gen.sheet_range import SHEET_RANGE_REFUSALS
from pipelex.cogt.doc_gen.template_check import TemplateCheckRequest, TemplateFinding, TemplateFindingSeverity
from pipelex.cogt.doc_gen.template_input_format import judge_file_format
from pipelex.core.method_trees.exceptions import MethodFileUnavailableError
from pipelex.interpreter_hub import get_pipes
from pipelex.pipe_operators.doc_gen.pipe_doc_gen import PipeDocGen
from pipelex.runtime_hub import get_report_delegate
from pipelex.system.template_bindings import TemplateBinding, TemplateBindingCheck, TemplateBindingVerdict, find_template_binding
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
            check = await _check_bound_file(pipe_doc_gen=pipe_doc_gen, bound_file=bound_file, read_file=read_file)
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
    *, pipe_doc_gen: PipeDocGen, bound_file: BoundTemplateFile, read_file: bytes | MethodFileUnavailableError
) -> TemplateBindingCheck:
    """The verdict on one bound file for one step: read, of the step's format, and found fit by the step's engine's checker."""
    pipe_ref = pipe_doc_gen.pipe_ref
    if isinstance(read_file, MethodFileUnavailableError):
        return TemplateBindingCheck(
            pipe_ref=pipe_ref, sha256=bound_file.sha256, verdict=TemplateBindingVerdict.UNAVAILABLE, finding=read_file.message
        )
    doc_gen_format = pipe_doc_gen.doc_gen_format
    file_format = judge_file_format(data=read_file, mime_type=None, file_name=None)
    if file_format != doc_gen_format.suffix:
        file_desc = describe_file_format(format_key=file_format, mime_type=None) if file_format is not None else "a file of no known format"
        expected_desc = describe_file_format(format_key=doc_gen_format.suffix, mime_type=None)
        finding = f"The file bound to the role '{bound_file.role}' is {file_desc}, and the step prints {expected_desc}."
        return TemplateBindingCheck(pipe_ref=pipe_ref, sha256=bound_file.sha256, verdict=TemplateBindingVerdict.UNFIT, finding=finding)
    findings = await _engine_findings(pipe_doc_gen=pipe_doc_gen, bound_file=bound_file, template=read_file)
    errors = [finding for finding in findings if finding.severity.is_error]
    if errors:
        finding_text = "; ".join(finding.message + (f" ({finding.location})" if finding.location else "") for finding in errors)
        return TemplateBindingCheck(pipe_ref=pipe_ref, sha256=bound_file.sha256, verdict=TemplateBindingVerdict.UNFIT, finding=finding_text)
    for warning in findings:
        log.warning(
            "The template check of a PipeDocGen found a warning in its template file",
            fields={"pipe_code": pipe_doc_gen.code, "template_file": bound_template_name(role=bound_file.role), "finding_message": warning.message},
        )
    return TemplateBindingCheck(pipe_ref=pipe_ref, sha256=bound_file.sha256, verdict=TemplateBindingVerdict.FITS)


async def _engine_findings(*, pipe_doc_gen: PipeDocGen, bound_file: BoundTemplateFile, template: bytes) -> list[TemplateFinding]:
    """What the step's engine's template checker finds in the bound file, a check that failed on it being one error finding.

    The checker is handed the shapes of the step's inputs and no data, as run setup's check of a template input is: a
    file that fits the step's structure fits every run of it.
    """
    doc_gen_format = pipe_doc_gen.doc_gen_format
    doc_gen_setting = pipe_doc_gen.resolve_engine(source=DocGenSource.TEMPLATE_FILE)
    inference_model = get_doc_gen_inference_model(
        model_handle=doc_gen_setting.model, doc_gen_format=doc_gen_format, source=DocGenSource.TEMPLATE_FILE, pipe_code=pipe_doc_gen.code
    )
    worker = DocGenWorkerFactory.make_doc_gen_worker(inference_model=inference_model, reporting_delegate=get_report_delegate())
    request = TemplateCheckRequest(
        format=doc_gen_format,
        template=template,
        template_name=bound_template_name(role=bound_file.role),
        inputs=pipe_doc_gen.input_shapes(),
        data=None,
        table_fill=pipe_doc_gen.table_fill,
        match_on=pipe_doc_gen.match_on,
        match_row=pipe_doc_gen.match_row,
        cells=pipe_doc_gen.cells,
        sheet_range=pipe_doc_gen.sheet_range,
    )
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


# What a failed check says of a bound file. The finding reaches the step's execution data, which the caller reads, so it
# never carries the engine's own words, which may name the server's paths or endpoints: those go to the operator's log.
_CHECK_FAILED_FINDING = "The engine's template check failed on the bound file."


def _check_failed_finding(*, pipe_doc_gen: PipeDocGen, exc: Exception) -> TemplateFinding:
    """The finding of a check that failed on a bound file, the failure's own words going to the operator's log alone."""
    log.warning(
        "A template check failed on a bound template, which was skipped",
        fields={"pipe_ref": pipe_doc_gen.pipe_ref, "error_type": type(exc).__name__, "error_message": str(exc)},
    )
    return _error_finding(message=_CHECK_FAILED_FINDING)


def _error_finding(*, message: str) -> TemplateFinding:
    return TemplateFinding(severity=TemplateFindingSeverity.ERROR, message=message)
