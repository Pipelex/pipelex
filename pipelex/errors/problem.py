"""The problem document every Pipelex error becomes, and the views its readers see it through.

A failure, on any wire or at rest, is one problem document: the MTHDS core's :class:`~mthds.protocol.problem.models.Problem`,
an RFC 9457 document carrying a registry code, the code's domain, retry verdict and next step, the code's typed
parameters, the location and the itemized errors, extended by Pipelex with the request id, the problem of a failed
run nested in the problem of a read of its results (``run_error``), and the diagnostics only an operator reads.

**The views.** Who reads a problem decides what of it they see, and the identity a boundary authenticates picks the
view, never a deployment's mode:

- The caller view is the problem without ``diagnostics``, with the step aimed at the caller: the code's actor step,
  except for a code of the ``operator`` domain, whose actor is whoever runs the runtime, where it is the step aimed at
  any other reader.
- The operator view adds ``diagnostics`` and gives the actor's step for every code, rendered with the parameters only
  an operator may read as well.
- The metadata view (:class:`ProblemMetadata`) holds codes, domains, verdicts, step kinds, the shape of the location,
  ids and versions, and no sentence, no parameter and no name a user wrote.

**The sentences.** ``detail`` and the step's ``detail`` are rendered from the code's templates and its parameters, and
a raise site never writes them: the exception's own message rides ``diagnostics.message``. Rendering is total: a
template that cannot be rendered, because a parameter it names was not given, falls back to the code's title for
``detail`` and to a generic sentence of the step's kind for the step, and the failure is logged so that the raise site
can be given the parameter.

**The parameters.** A problem's ``params`` hold the parameters the code declares and the raise site gave, validated
against the code's generated model: an undeclared parameter, or one of the wrong type, is dropped and logged. The
member is present whenever the code declares a parameter a caller may read, an empty object on an occurrence that has
none of them, as the protocol puts it on every problem whose code declares parameters. A parameter a caller may read
that the registry does not mark optional is present on every occurrence, so a problem or an item built without one is a
fault of its raise site, logged with the parameters it lacks (:func:`missing_required_params`), unless the runner
withholds it by rule, as a template refusal withholds a name the run's data chose. A parameter the registry declares
operator-only never rides ``params`` in any view; it renders into the operator's step and rides ``diagnostics.params``.

**One fault, no list.** ``errors`` lists the faults of a problem with several. A problem built with a single item
restating its own code has one fault, so the item is folded into it: its parameters and its location fill those the
problem lacks, and the list is left out (:func:`make_problem`). An item carrying suggestions or a suggested fix fills
them too but stays the list's one item, since only an item has members for those.

**The bound.** Every text a raise site, a provider or a caller wrote is capped at :data:`MAX_PROBLEM_TEXT_LENGTH`
characters, keeping its head, which names the fault: an exception's message, a provider's message and every text
parameter. The full text is left to the logs.

**No null declared member.** A problem is written without a member a model declares whose value is ``null``, since the
protocol leaves a member with no value out and a strict reader refuses a declared member written as ``null``
(:meth:`PipelexProblem.to_wire`). A ``null`` an undeclared member holds, or one inside a free-form object, is a value,
and is written as it was read.
"""

from __future__ import annotations

import functools
import logging
import math
from enum import Enum, StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, cast

from mthds.protocol.problem.client_problems import render_template
from mthds.protocol.problem.models import NextStep, Problem, ProblemItem, ProblemLocation, ProblemParams
from mthds.protocol.problem.registry import ProblemDomain, StepKind
from pydantic import BaseModel, ConfigDict, SerializerFunctionWrapHandler, ValidationError, model_serializer
from pydantic_core import to_jsonable_python
from typing_extensions import override

from pipelex.errors.code_location import RaiseSite
from pipelex.errors.error_codes import ErrorCode, ErrorCodeSpec, error_code_spec, parse_error_code
from pipelex.migration.plan import MigrationPlan
from pipelex.tools.log.log_context import get_log_context
from pipelex.tools.log.log_fields import attach_log_record_extra, build_log_record_extra
from pipelex.tools.misc.package_utils import get_package_version

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

MAX_PROBLEM_TEXT_LENGTH = 2000
"""The most characters a text written by a raise site, a provider or a caller keeps on a problem.

It bounds an exception's message on ``diagnostics.message``, a provider's message on ``diagnostics.provider.message``
and every text parameter. A structured output's validation failure can run to hundreds of thousands of characters,
every completion an output parser retried included, and none of it may travel whole into a stored run report, a
response or a client. A capped text keeps its head, which names the fault, and ends with :data:`TRUNCATION_MARKER`.
"""

TRUNCATION_MARKER = " […]"
"""What a capped text ends with, so that its reader knows the rest was cut."""


def cap_problem_text(*, text: str) -> str:
    """A text bounded to :data:`MAX_PROBLEM_TEXT_LENGTH` characters, its head kept and the cut marked.

    Args:
        text: A text a raise site, a provider or a caller wrote.

    Returns:
        The text itself when it fits, else its head followed by :data:`TRUNCATION_MARKER`, the two within the bound.
    """
    if len(text) <= MAX_PROBLEM_TEXT_LENGTH:
        return text
    return text[: MAX_PROBLEM_TEXT_LENGTH - len(TRUNCATION_MARKER)] + TRUNCATION_MARKER


class ProblemView(StrEnum):
    """The view of a problem document a reader sees, picked by the identity a boundary authenticates.

    The third view, the metadata channel's, is no problem document: :class:`ProblemMetadata`.
    """

    CALLER = "caller"
    OPERATOR = "operator"

    @property
    def shows_diagnostics(self) -> bool:
        """Whether the view carries ``diagnostics``: only the operator's."""
        match self:
            case ProblemView.OPERATOR:
                return True
            case ProblemView.CALLER:
                return False


class MigrationErrorBlock(BaseModel):
    """A pending configuration migration, reported alongside the error it explains.

    The structured half of the answer to *why does my configuration not load*, carried by the operator's
    ``diagnostics.migration`` and present only when a scan of this machine's configuration directories found something
    to say. **Consumers branch on its presence**, never on the message text: an absent block means the failure is not
    staleness. It describes the host's own configuration directories, so only an operator reads it.

    ``plans`` is the same shape ``pipelex-agent migrate --dry-run --format json`` emits under its own ``plans`` key,
    deliberately: an agent that reads one has already parsed the other.

    > **No value read from a user's file is ever rendered** here either. The plans carry paths, operation kinds and
    > ledger-supplied values, and nothing else.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    remedy: str
    """The command that applies whatever can be applied without a decision."""

    would_write: bool
    """Whether running ``remedy`` would actually rewrite any of these files.

    The block's *presence* says the migration history has something to report about this machine. It does not say the
    remedy repairs it, and this field is what separates the two. A block whose ``would_write`` is False carries a
    diagnosis and nothing to apply. Independent of :attr:`needs_attention`, and the pair is never both False."""

    needs_attention: bool
    """Whether something here is a person's to resolve rather than the tool's: a blocked file, a blocked entry, or a
    path no ledger entry explains. When this is False, running ``remedy`` is expected to be enough."""

    plans: list[MigrationPlan]
    """One per configuration file the scan found something in. Files with nothing to say are left out."""


class DiagnosticCause(BaseModel):
    """One error of a failure's cause chain, by its class and the code it carries by itself."""

    model_config = ConfigDict(frozen=True, extra="allow")

    error_class: str
    code: str | None = None


class ProviderDiagnostics(BaseModel):
    """What the inference provider said about a failed call, for an operator."""

    model_config = ConfigDict(frozen=True, extra="allow")

    name: str | None = None
    status: int | None = None
    code: str | None = None
    request_id: str | None = None
    message: str | None = None


class ProblemDiagnostics(BaseModel):
    """What only an operator reads of a problem: the operator view's ``diagnostics`` member.

    Attributes:
        error_class: The class of the error the problem was built from, the identity ``error_type`` once was.
        message: The error's own message, capped.
        causes: The errors below it on its cause chain, by class and code.
        raised_at: Where the failure was raised, by module, function and line, never a value: the innermost frame of
            its traceback and the innermost frame in the runtime's own code (:class:`~pipelex.errors.code_location.RaiseSite`).
        params: The parameters the code declares operator-only.
        model: The model a failed inference call addressed.
        provider: What the provider said about the call.
        migration: A pending configuration migration that explains the failure.
        runtime_version: The version of the Pipelex runtime that built the problem.
        trace_id: The trace of the Pipelex span the failure happened in.
        span_id: That span.
    """

    model_config = ConfigDict(frozen=True, extra="allow")

    error_class: str
    message: str
    causes: list[DiagnosticCause] | None = None
    raised_at: RaiseSite | None = None
    params: dict[str, Any] | None = None
    model: str | None = None
    provider: ProviderDiagnostics | None = None
    migration: MigrationErrorBlock | None = None
    runtime_version: str | None = None
    trace_id: str | None = None
    span_id: str | None = None


class PipelexProblem(Problem):
    """The MTHDS problem document with Pipelex's members.

    Attributes:
        request_id: The request that carried the failure, when known.
        run_error: On a read of a failed run's results, the run's own problem.
        diagnostics: What only an operator reads; present in the operator view alone.
    """

    request_id: str | None = None
    run_error: PipelexProblem | None = None
    diagnostics: ProblemDiagnostics | None = None

    @model_serializer(mode="wrap")
    def _drop_null_members(self, handler: SerializerFunctionWrapHandler):
        # Unannotated on purpose: a return annotation would replace the model's published serialization schema.
        # Whoever dumps a problem, alone or nested in a model that holds one (a graph node, a trace event, a webhook's
        # payload), gets it with no declared member written as `null`, which a strict reader refuses, and every `null`
        # an extension member or a free-form object holds as it was read. This path is pydantic's, which refuses a
        # value nested past its own depth limit; every write of a problem by itself goes through `to_wire`, which has none.
        return _without_null_declared_members(model=self, dumped=handler(self))

    def to_wire(self) -> dict[str, Any]:
        """The problem in JSON types, with no declared member written as ``null``.

        The members are written by walking the model by hand, as the standard's ``Problem.as_wire`` does, rather than
        through pydantic's serializer, which refuses a value nested past its own depth limit of a few hundred levels as
        a circular reference: a reader accepts a body nested up to ``mthds.protocol.problem.answers.MAX_BODY_NESTING``,
        so every problem a reader accepts, a recovered one with a deep extension member included, can be written back.
        A member a model declares is left out when it holds no value; an undeclared member, and every member of a
        free-form object, is written with the value it holds, ``null`` included, as the standard writes it.

        Returns:
            The members of the problem that hold a value, nested ones included.
        """
        return _model_wire(model=self)

    @override
    def as_wire(self) -> dict[str, Any]:
        return self.to_wire()


def _without_null_declared_members(*, model: BaseModel, dumped: Any) -> Any:
    """``dumped``, pydantic's dump of ``model``, without a member a model declares dumped as ``null``, at any depth.

    The protocol refuses ``null`` on a member a model declares, and on nothing else: a ``null`` an undeclared member
    holds, or one inside a free-form object, is the value it was read with, and is kept. The dump is walked beside the
    model it was dumped from, so that each object of it is known for a model's members or a free-form object.
    """
    if not isinstance(dumped, dict):
        return dumped
    declared_names = type(model).model_fields
    extras = model.model_extra or {}
    kept: dict[str, Any] = {}
    for name, dumped_value in cast("dict[str, Any]", dumped).items():
        if name in declared_names:
            if dumped_value is None:
                continue
            kept[name] = _without_null_declared_members_in(value=getattr(model, name), dumped=dumped_value)
        else:
            kept[name] = _without_null_declared_members_in(value=extras.get(name), dumped=dumped_value)
    return kept


def _without_null_declared_members_in(*, value: Any, dumped: Any) -> Any:
    """``dumped``, the dump of ``value``, without a declared member written as ``null`` in any model ``value`` holds."""
    if isinstance(value, PipelexProblem):
        # A nested problem was dumped through its own serializer, which already left its declared members out.
        return dumped
    if isinstance(value, BaseModel):
        return _without_null_declared_members(model=value, dumped=dumped)
    if isinstance(value, dict) and isinstance(dumped, dict):
        value_members = cast("dict[Any, Any]", value)
        return {
            key: _without_null_declared_members_in(value=value_members.get(key), dumped=dumped_item)
            for key, dumped_item in cast("dict[str, Any]", dumped).items()
        }
    if isinstance(value, list | tuple) and isinstance(dumped, list):
        value_items = cast("list[Any] | tuple[Any, ...]", value)
        dumped_items = cast("list[Any]", dumped)
        if len(value_items) != len(dumped_items):
            return dumped_items
        return [
            _without_null_declared_members_in(value=item, dumped=dumped_item) for item, dumped_item in zip(value_items, dumped_items, strict=True)
        ]
    return dumped


def _model_wire(*, model: BaseModel) -> dict[str, Any]:
    """A model's members in JSON types, each declared one that holds a value in the order the model declares it, then each undeclared one.

    A model open to undeclared members, which any problem model is, is walked by hand, one level per call, so that no
    depth limit but the interpreter's applies; a closed one, such as a migration block, holds only the members it
    types and is dumped by pydantic. A declared member that holds no value is left out, and an undeclared one is
    written with the value it holds, ``null`` included.
    """
    if model.model_config.get("extra") != "allow":
        return cast("dict[str, Any]", _without_null_declared_members(model=model, dumped=model.model_dump(mode="json")))
    wire: dict[str, Any] = {}
    for name in type(model).model_fields:
        member = _wire_member(value=getattr(model, name))
        if member is not None:
            wire[name] = member
    for name, value in (model.model_extra or {}).items():
        wire[name] = _wire_member(value=value)
    return wire


def _wire_member(*, value: Any) -> Any:
    """A member's value in JSON types, with no declared member written as ``null``; a container is walked one level per call.

    The loops are written out rather than as comprehensions, which cost a frame of their own per level on Python 3.11.
    A number JSON cannot hold, an infinity or ``NaN``, reads as ``null``, as pydantic's JSON serialization writes it.
    A free-form object keeps every member, one whose value is ``null`` included: the protocol refuses ``null`` only on
    a member a model declares.
    """
    if isinstance(value, BaseModel):
        return _model_wire(model=value)
    if isinstance(value, dict):
        wire_object: dict[str, Any] = {}
        for key, item in cast("dict[str, Any]", value).items():
            wire_object[key] = _wire_member(value=item)
        return wire_object
    if isinstance(value, list | tuple):
        wire_array: list[Any] = []
        for item in cast("list[Any] | tuple[Any, ...]", value):
            wire_array.append(_wire_member(value=item))
        return wire_array
    if isinstance(value, Enum):
        return _wire_member(value=value.value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    # A string, an integer, a boolean or null is already a JSON value.
    if value is None or isinstance(value, str | int):
        return value
    return to_jsonable_python(value)


# The sentence of a step whose template could not be rendered: one per kind, naming no parameter.
_GENERIC_STEP_SENTENCES: dict[StepKind, str] = {
    StepKind.RETRY: "Send the request again.",
    StepKind.WAIT: "Wait, then send the request again.",
    StepKind.READ_RUN: "Read the run to learn its outcome before sending the request again.",
    StepKind.REFRESH: "Fetch the latest state, then apply the change again.",
    StepKind.CHANGE_INPUT: "Correct the request or its inputs as the problem describes, then send it again.",
    StepKind.CHANGE_METHOD: "Correct the method as the problem describes, then validate it again.",
    StepKind.CHANGE_MODEL: "Choose another model, then send the request again.",
    StepKind.CHECK_CREDENTIALS: "Check the credential the request carries, then send it again.",
    StepKind.REQUEST_ACCESS: "Ask for the access this operation needs, then send the request again.",
    StepKind.CHECK_ACCOUNT: "Check the account's plan, credit and quotas.",
    StepKind.FIX_CONFIGURATION: "Correct the runtime's configuration, then restart it.",
    StepKind.UPGRADE: "Upgrade the client or the runtime so that both implement the same protocol version.",
    StepKind.CONTACT_OWNER: "Ask the owner of the method or of the account to act on this problem.",
    StepKind.REPORT: "Report this problem with its request id.",
}


class _CodeSentences(NamedTuple):
    """The templates of a code's sentences: its ``detail``, its actor's step and any other reader's step.

    ``excused`` names the further parameters whose absence, beside the ones these sentences are keyed by, is no raise
    site's fault either, because the parameters withheld leave nothing for them to qualify.
    """

    detail: str
    actor_step_detail: str
    other_step_detail: str
    excused: frozenset[str] = frozenset()


# The sentences of a code whose required parameter a runner withholds by rule, keyed by the code and the parameters it
# withholds, until the standard words that occurrence itself. `security.template_refused` requires `name`, but a name the
# template looked up from the run's data is the run's input, which no problem carries (`pipelex.tools.jinja2`), so its
# refusal carries no `name`: its sentences then say what happened without the name, rather than the code's title and the
# generic step. They are worded as the code's own sentences are: the `other` step is written for whoever follows a run
# of a method they did not write, so it names the pipe as "the step" it is, as the standard's error registry asks. No
# raise site is at fault for a parameter withheld by rule, so its absence is not logged (`missing_required_params`); any
# other parameter the code requires still is.
#
# `input.too_large` requires `limit` and `size`, two integers counted in its `unit`, one of `bytes`, `cells` and
# `seconds`. A raise site that knows no bound, such as a converter refusing a body under a limit it does not say,
# withholds `limit`; one whose bound is no size of the input, such as a conversion that ran out of time, withholds
# `limit` and `size`, and then `unit` qualifies nothing, so its absence is excused too, and its sentences say the input
# was too large or too slow to process. A raise site whose count is in none of the registry's units withholds `unit`
# alone, or with `limit`, and its sentences name the count without a unit: a `PipeBatch` refused for the width of its
# list counts the list's items (`pipelex.pipe_controllers.exceptions`). An entry is picked when none of the parameters
# it withholds is given, so an entry withholding more comes before one withholding a part of the same parameters.
_WITHHELD_PARAM_SENTENCES: dict[tuple[str, frozenset[str]], _CodeSentences] = {
    ("input.too_large", frozenset({"limit", "size"})): _CodeSentences(
        detail="The input '{input}' is too large for the step that reads it, in size or in the time it takes to process.",
        actor_step_detail="Make the input '{input}' smaller or simpler, then send the request again.",
        other_step_detail="Pass this to the caller, who must make the input '{input}' smaller or simpler.",
        excused=frozenset({"unit"}),
    ),
    ("input.too_large", frozenset({"limit", "unit"})): _CodeSentences(
        detail="The input '{input}' reaches {size}, past what the step that reads it accepts.",
        actor_step_detail="Make the input '{input}' smaller, then send the request again.",
        other_step_detail="Pass this to the caller, who must make the input '{input}' smaller.",
    ),
    ("input.too_large", frozenset({"unit"})): _CodeSentences(
        detail="The input '{input}' reaches {size}, past the limit of {limit}.",
        actor_step_detail="Make the input '{input}' smaller than {limit}, then send the request again.",
        other_step_detail="Pass this to the caller, who must make the input '{input}' smaller than {limit}.",
    ),
    ("input.too_large", frozenset({"limit"})): _CodeSentences(
        detail="The input '{input}' reaches {size} {unit}, past what the step that reads it accepts.",
        actor_step_detail="Make the input '{input}' smaller, then send the request again.",
        other_step_detail="Pass this to the caller, who must make the input '{input}' smaller.",
    ),
    ("security.template_refused", frozenset({"name"})): _CodeSentences(
        detail="A template of pipe '{pipe}' looked a name up from the run's data, and the template sandbox refused that name.",
        actor_step_detail=(
            "Change the templates of pipe '{pipe}' so that the run's data no longer chooses the names they look up, then run the method again."
        ),
        other_step_detail=(
            "Ask the method's owner to change the templates of the step '{pipe}' so that the run's data no longer chooses the names they look up."
        ),
    ),
}


def _code_sentences(*, spec: ErrorCodeSpec, params: Mapping[str, Any]) -> _CodeSentences:
    """The templates of a code's sentences for the parameters given: the code's own, or the wording of a withheld parameter.

    The wording of :data:`_WITHHELD_PARAM_SENTENCES` replaces the code's own only when every parameter it withholds is
    absent, so every rendering of one problem, in any view and after any projection, picks the same sentences.
    """
    for (code, withheld), sentences in _WITHHELD_PARAM_SENTENCES.items():
        if code == spec.code and not any(name in params for name in withheld):
            return sentences
    return _CodeSentences(detail=spec.detail, actor_step_detail=spec.actor_step_detail, other_step_detail=spec.other_step_detail)


# The logger of the faults of a raise site this module finds while it builds a problem. This module sits under the
# import chain of `pipelex.log` itself, whose configuration loads the error classes that build problems, so it cannot
# import the log, and emits its records on this stdlib logger instead, with the same attached fields, through the
# handlers the log configured, as `pipelex.system.exceptions` does.
_problem_logger = logging.getLogger(__name__)


def _warn(*, message: str, fields: Mapping[str, Any]) -> None:
    """Emit a warning record about a raise site's fault, its values attached as fields, never in the message."""
    if not _problem_logger.isEnabledFor(logging.WARNING):
        return
    record = _problem_logger.makeRecord(
        name=_problem_logger.name,
        level=logging.WARNING,
        fn=__file__,
        lno=0,
        msg=message,
        args=(),
        exc_info=None,
    )
    attach_log_record_extra(record=record, extra=build_log_record_extra(context=get_log_context(), fields=fields, data=None))
    _problem_logger.handle(record)


def _render_sentence(*, template: str, params: Mapping[str, Any], code: str, part: str) -> str | None:
    """A template rendered with the parameters, or ``None``, logged, when it names a parameter not given."""
    try:
        return render_template(template, params=params)
    except ValueError as exc:
        _warn(
            message="A problem's sentence could not be rendered from its template",
            fields={"error.code": code, "template_part": part, "reason": str(exc)},
        )
        return None


class _NotAParamValue:
    """The mark of a raise site's value that is neither a JSON scalar nor a built-in collection of them."""


_NOT_A_PARAM_VALUE = _NotAParamValue()


def _param_scalar(*, value: Any) -> Any:
    """A scalar parameter value in JSON types: a text capped, an enum as its value; :data:`_NOT_A_PARAM_VALUE` for anything else."""
    if isinstance(value, StrEnum):
        return cap_problem_text(text=str(value))
    if isinstance(value, Enum):
        value = value.value
    if isinstance(value, str):
        return cap_problem_text(text=value)
    if isinstance(value, Path):
        return cap_problem_text(text=str(value))
    if isinstance(value, bool | int | float):
        return value
    return _NOT_A_PARAM_VALUE


def _param_value(*, value: Any) -> Any:
    """A parameter's value in the JSON types its model validates, :data:`_NOT_A_PARAM_VALUE` when it cannot be one.

    Every parameter a registry declares is a scalar or a list of scalars, so a value is read as one of those and nothing
    else: a scalar, or a built-in list, tuple or set of scalars, made a list. Anything else, a collection of
    collections, a cyclic one or an object of a class of its own whose iteration runs code the raise site wrote, is no
    parameter value, and is never walked, so that reading it cannot raise in place of the error it reports.
    """
    if isinstance(value, list | tuple | set | frozenset):
        items: list[Any] = []
        for item in cast("list[Any] | tuple[Any, ...] | set[Any] | frozenset[Any]", value):
            item_value = _param_scalar(value=item)
            if item_value is _NOT_A_PARAM_VALUE:
                return _NOT_A_PARAM_VALUE
            items.append(item_value)
        return items
    return _param_scalar(value=value)


def _holds_only_finite_numbers(*, value: Any) -> bool:
    """Whether every number ``value`` holds, itself or as an item, is one JSON can write: never an infinity or ``NaN``."""
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, list):
        return all(_holds_only_finite_numbers(value=item) for item in cast("list[Any]", value))
    return True


def accepted_params(*, code: ErrorCode, params: Mapping[str, Any]) -> dict[str, Any]:
    """The parameters of ``params`` the code declares, each of the type its model requires.

    A parameter the code does not declare, or one of the wrong type, is dropped and logged: it is a fault of the
    raise site, which must never turn the error it reports into another. A parameter given as ``None`` is left out,
    and a number JSON cannot write, an infinity or ``NaN``, is of the wrong type whatever the code's model says, since
    it would render into a sentence and then vanish from the wire. So is a value that is neither a JSON scalar nor a
    built-in list, tuple or set of them, which is never walked, so that a cyclic collection, or one whose iteration
    raises, is dropped rather than raise in place of the error. The result validates against the code's model and
    against the problem's own ``params`` model, whatever the raise site gave: a refusal that names no parameter, such
    as a model-level one, drops every parameter rather than let one the models refuse reach the problem, where it would
    fail the problem's construction.

    Args:
        code: The code the parameters are given for.
        params: The parameters the raise site gave, by name.

    Returns:
        The accepted parameters, in JSON types, texts capped.
    """
    spec = error_code_spec(code)
    accepted: dict[str, Any] = {}
    for name, value in params.items():
        if value is None:
            continue
        if name not in spec.param_names:
            _warn(message=UNDECLARED_PARAM_MESSAGE, fields={"error.code": code, "param": name})
            continue
        param_value = _param_value(value=value)
        if param_value is _NOT_A_PARAM_VALUE:
            _warn(
                message="An error gives a parameter of the wrong type for its code",
                fields={"error.code": code, "param": name, "reason": "not_a_json_value"},
            )
            continue
        if not _holds_only_finite_numbers(value=param_value):
            _warn(
                message="An error gives a parameter of the wrong type for its code",
                fields={"error.code": code, "param": name, "reason": "non_finite_number"},
            )
            continue
        accepted[name] = param_value
    # The code's own model, then the wire's, which types a parameter every reader reads the same way.
    for params_model in (spec.params_model, ProblemParams):
        _drop_refused_params(accepted=accepted, params_model=params_model, code=code)
    return accepted


def _drop_refused_params(*, accepted: dict[str, Any], params_model: type[BaseModel], code: ErrorCode) -> None:
    """Drop from ``accepted`` every parameter ``params_model`` refuses, and all of them when a refusal names none.

    A missing parameter is no refusal: the code's sentences that name it fall back when they are rendered.
    """
    try:
        params_model.model_validate(accepted)
    except ValidationError as validation_error:
        unattributed_reasons: list[str] = []
        for error in validation_error.errors(include_url=False, include_input=False):
            if error["type"] == "missing":
                continue
            if not error["loc"]:
                unattributed_reasons.append(error["type"])
                continue
            refused_name = str(error["loc"][0])
            if accepted.pop(refused_name, None) is not None:
                _warn(
                    message="An error gives a parameter of the wrong type for its code",
                    fields={"error.code": code, "param": refused_name, "reason": error["type"]},
                )
        if unattributed_reasons and accepted:
            _warn(
                message="An error gives parameters its code refuses as a whole",
                fields={"error.code": code, "params": sorted(accepted), "reason": ", ".join(unattributed_reasons)},
            )
            accepted.clear()


UNDECLARED_PARAM_MESSAGE = "An error gives a parameter its code does not declare"
"""The message of the warning logged when an error gives a parameter its code does not declare, which is dropped."""

MISSING_REQUIRED_PARAMS_MESSAGE = "A problem lacks a parameter its code requires"
"""The message of the warning logged when a problem or an item is built without a parameter its code requires.

It names a fault of the raise site, as the warnings about a parameter dropped or a sentence not rendered do, and the
test suites fail a test during which it is logged, so that no raise site they reach answers less than its code promises.
"""


def missing_required_params(*, code: ErrorCode, params: Mapping[str, Any]) -> list[str]:
    """The parameters the code requires on every occurrence that ``params`` does not give, by name.

    A parameter a caller may read that the registry does not mark optional is a fact every caller relies on, and the
    protocol puts it on every occurrence: a problem or an item that lacks one tells its caller less than its code
    promises, and its sentences fall back on the code's title and the step's generic sentence. An operator-only
    parameter is not counted, as no caller's problem carries it, and neither is a parameter withheld by rule, such as
    the `name` of a template refusal whose name the run's data chose: :data:`_WITHHELD_PARAM_SENTENCES` words that
    occurrence without it, and no raise site is at fault for its absence.

    Args:
        code: The code of the problem or the item.
        params: The parameters it was given, by name.

    Returns:
        The names of the required parameters ``params`` lacks, sorted; empty when it gives them all.
    """
    missing = error_code_spec(code).required_params - params.keys()
    for (withheld_code, withheld), sentences in _WITHHELD_PARAM_SENTENCES.items():
        if withheld_code == code and withheld <= missing:
            missing -= withheld | sentences.excused
    return sorted(missing)


def _report_missing_required_params(*, code: ErrorCode, params: Mapping[str, Any], part: str) -> None:
    """Log a raise site that built a problem or an item without a parameter its code requires."""
    missing = missing_required_params(code=code, params=params)
    if missing:
        _warn(message=MISSING_REQUIRED_PARAMS_MESSAGE, fields={"error.code": code, "params": missing, "problem_part": part})


def _params_member(*, spec: ErrorCodeSpec, caller_params: Mapping[str, Any]) -> ProblemParams | None:
    """The ``params`` member of a problem or an item: present whenever its code declares a parameter a caller may read."""
    if not caller_params and not spec.caller_param_names:
        return None
    return ProblemParams.model_validate(dict(caller_params))


def _lone_item_restating(*, code: ErrorCode, errors: list[ProblemItem] | None) -> ProblemItem | None:
    """The one item of ``errors`` when it is the only one and restates ``code``: a single fault, which no list carries."""
    if errors is None or len(errors) != 1:
        return None
    lone_item = errors[0]
    return lone_item if lone_item.code == code else None


def _item_carries_remedies(*, item: ProblemItem) -> bool:
    """Whether an item carries suggestions or a suggested fix, which a problem has no member for: only the item keeps them."""
    return bool(item.suggestions) or item.suggested_fix is not None


def _caller_step_is_actor_step(*, domain: ProblemDomain) -> bool:
    """Whether the caller reads the actor's step: for every domain but ``operator``, whose actor is whoever runs the runtime."""
    match domain:
        case ProblemDomain.INPUT | ProblemDomain.METHOD | ProblemDomain.ACCOUNT | ProblemDomain.RUNTIME:
            return True
        case ProblemDomain.OPERATOR:
            return False


def _next_step(*, spec: ErrorCodeSpec, view: ProblemView, params: Mapping[str, Any]) -> NextStep:
    """The step of a view, rendered with the parameters the view may read, a generic sentence of its kind when it cannot be."""
    kind: StepKind
    template: str
    sentences = _code_sentences(spec=spec, params=params)
    match view:
        case ProblemView.OPERATOR:
            kind, template = spec.actor_step, sentences.actor_step_detail
        case ProblemView.CALLER:
            if _caller_step_is_actor_step(domain=spec.domain):
                kind, template = spec.actor_step, sentences.actor_step_detail
            else:
                kind, template = spec.other_step, sentences.other_step_detail
    detail = _render_sentence(template=template, params=params, code=spec.code, part=f"step.{kind}")
    return NextStep(kind=kind, detail=detail or _GENERIC_STEP_SENTENCES[kind])


def _is_usable_delay(*, seconds: float | None) -> bool:
    """Whether a delay before a retry can ride a problem: a finite, non-negative number of seconds."""
    return seconds is not None and math.isfinite(seconds) and seconds >= 0


def _members(**members: Any) -> dict[str, Any]:
    """The members that hold a value, so that no declared member is built as ``null``."""
    return {name: value for name, value in members.items() if value is not None}


def make_problem(
    *,
    code: ErrorCode,
    view: ProblemView,
    params: Mapping[str, Any] | None = None,
    location: ProblemLocation | None = None,
    errors: list[ProblemItem] | None = None,
    retry_after: float | None = None,
    pipeline_run_id: str | None = None,
    request_id: str | None = None,
    diagnostics: ProblemDiagnostics | None = None,
) -> PipelexProblem:
    """Build a problem in a view, reading from the registry everything its code decides.

    Args:
        code: The registry code.
        view: The view of the reader the problem is built for.
        params: The parameters the raise site gave, operator-only ones included; they are validated by
            :func:`accepted_params`.
        location: Where the error happened.
        errors: One item per fault, for a refusal with several; a parameter an item's code declares operator-only is
            taken out of it in every view, and the caller's view of an item whose code neither registry of this process
            holds carries no parameter (:func:`item_in_view`). A single item restating ``code`` is the problem's one
            fault, so it is folded into the problem: its parameters and its location fill those the problem lacks, and
            the problem carries no ``errors``, unless the item carries suggestions or a suggested fix, which only an
            item has members for: it then stays the list's one item.
        retry_after: The delay before a retry, kept only when the code's verdict is ``yes`` and the delay is a finite,
            non-negative number of seconds: a provider can send any value, ``inf`` included, and the wire takes none of those.
        pipeline_run_id: The run the error belongs to.
        request_id: The request that carried it.
        diagnostics: What only an operator reads; kept in the operator view alone, with the operator-only parameters.

    Returns:
        The problem, without a ``status``, which the HTTP response that carries it adds.
    """
    spec = error_code_spec(code)
    lone_fault = _lone_item_restating(code=code, errors=errors)
    if lone_fault is not None:
        params = {**(lone_fault.params.as_wire() if lone_fault.params is not None else {}), **(params or {})}
        if lone_fault.location is not None:
            location = lone_fault.location if location is None else merge_locations(base=lone_fault.location, override=location)
        if not _item_carries_remedies(item=lone_fault):
            errors = None
    given = accepted_params(code=code, params=params or {})
    _report_missing_required_params(code=code, params=given, part="problem")
    caller_params = {name: value for name, value in given.items() if name not in spec.operator_only_params}
    operator_params = {name: value for name, value in given.items() if name in spec.operator_only_params}
    detail = _render_sentence(template=_code_sentences(spec=spec, params=caller_params).detail, params=caller_params, code=code, part="detail")
    detail = detail or spec.title
    step_params = given if view.shows_diagnostics else caller_params
    view_diagnostics: ProblemDiagnostics | None = None
    if view.shows_diagnostics and diagnostics is not None:
        view_diagnostics = diagnostics.model_copy(update={"params": operator_params or None}) if operator_params else diagnostics
    invites_retry = spec.invites_retry
    return PipelexProblem.model_validate(
        _members(
            type=spec.type_uri,
            title=spec.title,
            detail=detail,
            code=spec.code,
            domain=spec.domain,
            retry=spec.retry,
            retry_after=retry_after if invites_retry and _is_usable_delay(seconds=retry_after) else None,
            next_step=_next_step(spec=spec, view=view, params=step_params),
            params=_params_member(spec=spec, caller_params=caller_params),
            location=location,
            errors=[item_in_view(item=item, view=view) for item in errors] if errors else None,
            pipeline_run_id=pipeline_run_id,
            request_id=request_id,
            diagnostics=view_diagnostics,
        )
    )


def make_problem_item(
    *,
    code: ErrorCode,
    params: Mapping[str, Any] | None = None,
    location: ProblemLocation | None = None,
    suggestions: list[str] | None = None,
    suggested_fix: Mapping[str, Any] | None = None,
) -> ProblemItem:
    """Build one item of a problem with several faults, its sentence rendered from its code's template.

    An item is the same in every view: its parameters are the caller's, a parameter its code declares operator-only
    being left out, and its sentence falls back on the code's title when the template cannot be rendered.

    Args:
        code: The item's registry code.
        params: The parameters the raise site gave.
        location: Where the fault is.
        suggestions: The names a near miss most likely meant.
        suggested_fix: The deterministic fix of the fault, in its wire form.

    Returns:
        The item.
    """
    spec = error_code_spec(code)
    given = accepted_params(code=code, params=params or {})
    _report_missing_required_params(code=code, params=given, part="item")
    caller_params = {name: value for name, value in given.items() if name not in spec.operator_only_params}
    detail = _render_sentence(template=_code_sentences(spec=spec, params=caller_params).detail, params=caller_params, code=code, part="detail")
    detail = detail or spec.title
    return ProblemItem.model_validate(
        _members(
            code=spec.code,
            detail=detail,
            params=_params_member(spec=spec, caller_params=caller_params),
            location=location,
            suggestions=suggestions or None,
            suggested_fix=dict(suggested_fix) if suggested_fix is not None else None,
        )
    )


UNKNOWN_CODE_ITEM_DETAIL = "A fault of a kind this runtime cannot describe; its code names it."
"""The sentence the caller reads of an item whose code neither registry of this process holds (:func:`item_in_view`)."""


def item_in_view(*, item: ProblemItem, view: ProblemView) -> ProblemItem:
    """An item as a view reads it: without a parameter its code declares operator-only, in every view.

    :func:`make_problem_item` builds every item so, but an item may come from elsewhere: a raise site that built it by
    hand, a plugin, or a stored record read back. When a parameter is taken out, the item's sentence, which may quote
    it, is rendered again from the parameters left, falling back on the code's title.

    An item whose code neither registry of this process holds, such as one a newer worker or a stored record carries,
    fails closed for the caller, as :func:`caller_view_of` does for such a problem's step: its parameters cannot be told
    apart, and its sentence may quote an operator-only one, so the caller's view of it carries no parameter and reads
    :data:`UNKNOWN_CODE_ITEM_DETAIL`. The operator's view keeps it as it is.

    Args:
        item: An item of a problem.
        view: The view of the reader the item is projected for.

    Returns:
        The item, or a copy of it without what the view may not read.
    """
    code = parse_error_code(item.code)
    if code is None:
        match view:
            case ProblemView.OPERATOR:
                return item
            case ProblemView.CALLER:
                unknown_members = item.as_wire()
                unknown_members.pop("params", None)
                unknown_members["detail"] = UNKNOWN_CODE_ITEM_DETAIL
                return ProblemItem.model_validate(unknown_members)
    if item.params is None:
        return item
    spec = error_code_spec(code)
    params = item.params.as_wire()
    if not any(name in spec.operator_only_params for name in params):
        return item
    caller_params = {name: value for name, value in params.items() if name not in spec.operator_only_params}
    members = item.as_wire()
    detail_template = _code_sentences(spec=spec, params=caller_params).detail
    members["detail"] = _render_sentence(template=detail_template, params=caller_params, code=code, part="detail") or spec.title
    members.pop("params")
    params_member = _params_member(spec=spec, caller_params=caller_params)
    if params_member is not None:
        members["params"] = params_member
    return ProblemItem.model_validate(members)


def make_location(
    *,
    pipe: str | None = None,
    path: Sequence[str] | None = None,
    input_name: str | None = None,
    field: str | None = None,
    item: int | None = None,
    attempt: int | None = None,
    file: str | None = None,
    line: int | None = None,
    column: int | None = None,
) -> ProblemLocation | None:
    """A location holding the members given, ``None`` when none is.

    Args:
        pipe: The failing pipe's code.
        path: The pipe codes from the run's main pipe down to the failing one.
        input_name: An input's name.
        field: A dotted path inside an input or a request body.
        item: An index in a batch.
        attempt: The attempt, from 1.
        file: The method's source file.
        line: The line in it, from 1.
        column: The column in it, from 1.

    Returns:
        The location, or ``None`` when it would be empty.
    """
    members = _members(
        pipe=pipe,
        path=list(path) if path else None,
        input=input_name,
        field=field,
        item=item,
        attempt=attempt,
        file=file,
        line=line,
        column=column,
    )
    if not members:
        return None
    return ProblemLocation.model_validate(members)


def merge_locations(*, base: ProblemLocation | None, override: ProblemLocation) -> ProblemLocation:
    """A location holding the members of both, ``override``'s winning where both hold one.

    Args:
        base: The location an error knows about itself, such as the input or the field at fault.
        override: The location found around it, such as the failing pipe and its path.

    Returns:
        The merged location.
    """
    base_members = base.as_wire() if base is not None else {}
    return ProblemLocation.model_validate({**base_members, **override.as_wire()})


def caller_view_of(*, problem: PipelexProblem) -> PipelexProblem:
    """The caller's view of a problem built in the operator's: ``diagnostics`` dropped, the step re-aimed at the caller.

    The operator view holds everything the caller view does, so a reader holding the operator's record, such as the
    hosted plane's stored run report, serves its caller from it. The step is rendered again from the problem's
    ``params``, which never hold an operator-only parameter, since the operator's step may have been rendered with one.

    The projection fails closed for a code neither registry of this process holds, such as one a newer worker or a
    stored record carries: its step cannot be rendered again, and the operator's may quote an operator-only parameter,
    so the caller reads the generic sentence of the step's kind, and ``report`` for a code of the ``operator`` domain,
    whose actor's step is not the caller's. A nested ``run_error`` is projected the same way, and each item loses a
    parameter its code declares operator-only, and every parameter and its sentence when its code is unknown
    (:func:`item_in_view`), since a stored record's items may not have been built by :func:`make_problem`.

    Args:
        problem: A problem in any view.

    Returns:
        The caller view.
    """
    members = problem.to_wire()
    members.pop("diagnostics", None)
    if problem.run_error is not None:
        members["run_error"] = caller_view_of(problem=problem.run_error).to_wire()
    if problem.errors:
        members["errors"] = [item_in_view(item=item, view=ProblemView.CALLER).as_wire() for item in problem.errors]
    code = parse_error_code(problem.code)
    if code is None:
        members["next_step"] = _unknown_code_caller_step(problem=problem).as_wire()
    else:
        params = problem.params.as_wire() if problem.params is not None else {}
        members["next_step"] = _next_step(spec=error_code_spec(code), view=ProblemView.CALLER, params=params).as_wire()
    return PipelexProblem.model_validate(members)


def recovered_problem_in_view(
    *,
    problem: PipelexProblem,
    view: ProblemView,
    request_id: str | None = None,
    pipeline_run_id: str | None = None,
    failure_location: ProblemLocation | None = None,
) -> PipelexProblem:
    """A problem recovered across a transport boundary, as the error carrying it reports it in a view.

    The problem was built on the far side, in the operator's view, so it is taken as it is: the location a run found
    for it is merged over its own, the run's failing pipe and path winning; the request and the run fill the members
    it does not hold; and a caller reads its caller view (:func:`caller_view_of`).

    Args:
        problem: The recovered problem, in the operator's view.
        view: The view of the reader the problem is reported to.
        request_id: The request that carried the failure, when known.
        pipeline_run_id: The run the failure belongs to, when one exists.
        failure_location: Where a run's failing pipe is, when the failure was located at a pipe.

    Returns:
        The problem in the view asked for.
    """
    update: dict[str, Any] = {}
    if failure_location is not None:
        update["location"] = merge_locations(base=problem.location, override=failure_location)
    if request_id is not None and problem.request_id is None:
        update["request_id"] = request_id
    if pipeline_run_id is not None and problem.pipeline_run_id is None:
        update["pipeline_run_id"] = pipeline_run_id
    reported = problem.model_copy(update=update) if update else problem
    match view:
        case ProblemView.OPERATOR:
            return reported
        case ProblemView.CALLER:
            return caller_view_of(problem=reported)


def _unknown_code_caller_step(*, problem: PipelexProblem) -> NextStep:
    """The caller's step of a problem whose code this process's registries do not hold, naming no parameter.

    The kind is the problem's own, read the way a reader reads a kind it does not know, except for a code of the
    ``operator`` domain, whose step is the actor's in the operator's record, and whose caller reports the problem.
    """
    kind: StepKind
    if _caller_step_is_actor_step(domain=problem.effective_domain):
        kind = problem.effective_step_kind
    else:
        kind = StepKind.REPORT
    return NextStep(kind=kind, detail=_GENERIC_STEP_SENTENCES[kind])


class LocationShape(BaseModel):
    """The shape of a problem's location, naming nothing: how deep the failing pipe is, the attempt and the batch index."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    depth: int | None = None
    attempt: int | None = None
    item: int | None = None


class ProblemMetadata(BaseModel):
    """The metadata view of a problem: what may leave a perimeter, with no sentence, parameter or name a user wrote.

    Attributes:
        code: The registry code.
        domain: Who must act.
        retry: The retry verdict.
        next_step_kind: The kind of the problem's step.
        location: The shape of the location, when the problem has one.
        item_codes: The codes of the problem's items, in order.
        pipeline_run_id: The run the problem belongs to.
        request_id: The request that carried it.
        runtime_version: The version of the Pipelex runtime that built it.
        run_error: The metadata of a nested run problem.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str
    domain: str
    retry: str
    next_step_kind: str
    location: LocationShape | None = None
    item_codes: list[str] | None = None
    pipeline_run_id: str | None = None
    request_id: str | None = None
    runtime_version: str | None = None
    run_error: ProblemMetadata | None = None

    def to_wire(self) -> dict[str, Any]:
        """The metadata in JSON types, with no member written as ``null``."""
        return self.model_dump(mode="json", exclude_none=True)


def problem_metadata(*, problem: PipelexProblem) -> ProblemMetadata:
    """The metadata view of a problem built in any view.

    Args:
        problem: The problem.

    Returns:
        Its codes, domain, verdict, step kind, location shape, ids and versions.
    """
    location_shape: LocationShape | None = None
    if problem.location is not None:
        location_shape = LocationShape(
            depth=len(problem.location.path) if problem.location.path else None,
            attempt=problem.location.attempt,
            item=problem.location.item,
        )
    return ProblemMetadata(
        code=problem.code,
        domain=str(problem.domain),
        retry=str(problem.retry),
        next_step_kind=str(problem.next_step.kind),
        location=location_shape,
        item_codes=[item.code for item in problem.errors] if problem.errors else None,
        pipeline_run_id=problem.pipeline_run_id,
        request_id=problem.request_id,
        runtime_version=problem.diagnostics.runtime_version if problem.diagnostics is not None else None,
        run_error=problem_metadata(problem=problem.run_error) if problem.run_error is not None else None,
    )


@functools.cache
def runtime_version() -> str:
    """The version of the installed Pipelex runtime, which an operator's diagnostics name."""
    return get_package_version()


# The HTTP status of a problem whose code the registry gives none, which only a client's own failure has.
FALLBACK_PROBLEM_STATUS = 500


def problem_status_of(*, problem: PipelexProblem) -> int:
    """The HTTP status of the response a problem is the body of, or would be if one were answered: its code's, from the registry.

    The API server answers a problem with this status, and the runtime weighs a failure it answers no request for, a
    run's on the CLI or a worker, by the same status, so the two judge one failure alike.
    """
    code = parse_error_code(problem.code)
    if code is None:
        return FALLBACK_PROBLEM_STATUS
    return error_code_spec(code).status or FALLBACK_PROBLEM_STATUS
