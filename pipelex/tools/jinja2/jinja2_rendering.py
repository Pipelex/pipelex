import hashlib
import re
import string
import sys
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from typing import Any, NamedTuple, Protocol, TypeVar

from jinja2 import nodes
from jinja2.exceptions import (
    FilterArgumentError,
    SecurityError,
    TemplateAssertionError,
    TemplateError,
    TemplateNotFound,
    TemplateRuntimeError,
    TemplateSyntaxError,
    UndefinedError,
)
from mthds.protocol.problem.registry import CoreCode, MethodNameConflictConflict, PipeTemplateBudgetExceededOperation

from pipelex.base_exceptions import PipelexError, PipelexUnexpectedError
from pipelex.system.exceptions import ToolError
from pipelex.tools.jinja2 import jinja2_parsing
from pipelex.tools.jinja2.exceptions import (
    TEMPLATE_NESTING_ERRORS,
    TEMPLATE_NESTING_FAULT,
    Jinja2ContextError,
    Jinja2StuffError,
    Jinja2TemplateBudgetError,
    Jinja2TemplateInvalidError,
    Jinja2TemplateRenderError,
    Jinja2TemplateSecurityError,
    MissingItemReadError,
    SandboxRefusalError,
    TemplateNestingError,
    TemplateSizeError,
)
from pipelex.tools.jinja2.jinja2_environment import (
    make_jinja2_env_from_registry,
    make_jinja2_env_without_loader,
    shared_jinja2_env,
)
from pipelex.tools.jinja2.jinja2_models import Jinja2ContextKey
from pipelex.tools.jinja2.jinja2_parsing import parse_jinja2_template, template_node_count
from pipelex.tools.jinja2.jinja2_render_budget import RenderBudgetExceededError
from pipelex.tools.jinja2.jinja2_sandbox import PipelexTemplateEnvironment
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.tools.jinja2.template_limits import COMPILED_TEMPLATES_CACHE_BYTES, COMPILED_TEMPLATES_CACHE_ENTRY_BYTES
from pipelex.tools.jinja2.template_owner import TemplateOwner
from pipelex.tools.misc.async_utils import WorkerThreads
from pipelex.tools.misc.byte_budget_cache import ByteBudgetCache
from pipelex.tools.templating.templating_style import TemplatingStyle

_TemplateError = TypeVar("_TemplateError", bound=PipelexError)


def _coded_by_owner(*, error: _TemplateError, template_owner: TemplateOwner) -> _TemplateError:
    """A failure of a template, coded by whose template it is.

    On a method's template the error keeps the code its raise site gave it, or its class's default; on Pipelex's own
    template the failure is ours, `runtime.unexpected`, whose message never reaches a caller, since a caller must not
    read that template's source. Every class it serves declares `runtime.unexpected` among its codes.
    """
    match template_owner:
        case TemplateOwner.METHOD:
            return error
        case TemplateOwner.PIPELEX:
            return error.with_error_code(CoreCode.RUNTIME_UNEXPECTED)


def _add_to_templating_context(
    templating_context: dict[str, Any], *, jinja2_context_key: Jinja2ContextKey, value: Any, template_owner: TemplateOwner
) -> None:
    if jinja2_context_key in templating_context:
        # On a method's template, a method variable named like the reserved key: `method.name_conflict`, the default,
        # which names the key; on Pipelex's own, `runtime.unexpected`, which declares no parameter.
        msg = f"Jinja2 context key '{jinja2_context_key}' already in templating_context"
        refusal = Jinja2StuffError(msg)
        if template_owner == TemplateOwner.METHOD:
            refusal = refusal.with_params(name=jinja2_context_key, conflict=MethodNameConflictConflict.DUPLICATE_DECLARATION)
        raise _coded_by_owner(error=refusal, template_owner=template_owner)
    templating_context[jinja2_context_key] = value


class _Jinja2Template(Protocol):
    def render(self, **kwargs: Any) -> str: ...

    def render_async(self, **kwargs: Any) -> Awaitable[str]: ...


class _CompiledTemplate(NamedTuple):
    template: _Jinja2Template

    weight: int
    """About the bytes the compiled template holds: its static text, and the code of its nodes."""


# About the most memory the compiled code of one node of a template holds, a macro's: most nodes hold a few hundred bytes.
_COMPILED_NODE_BYTES = 1024


def _compile_with_env(*, jinja2_env: PipelexTemplateEnvironment, template_source: str) -> _CompiledTemplate:
    # Parsed through the bounded parse, so that a template nested too deeply is refused before Jinja2 compiles it.
    parsed_template = parse_jinja2_template(jinja2_env=jinja2_env, template_source=template_source)
    weight = sys.getsizeof(template_source) + template_node_count(parsed_template=parsed_template) * _COMPILED_NODE_BYTES
    return _CompiledTemplate(template=jinja2_env.from_string(parsed_template), weight=weight)


class _CompiledTemplateKey(NamedTuple):
    """What decides the template compiled from a source: a digest of the source, the settings of its environment and the node limit."""

    source_digest: bytes
    template_category: TemplateCategory
    use_registry: bool
    enable_async: bool
    is_undefined_strict: bool
    max_template_nodes: int


# How many compiled templates a process keeps: far more than the distinct templates of the methods it runs at once.
_COMPILED_TEMPLATES_KEPT = 512

# The templates compiled in a shared environment (`shared_jinja2_env`), without a caller's `finalize`, for the life of the
# process and within a byte budget (`template_limits.py`). A compiled template holds no state of a render, so every render
# of the same source with the same settings reuses it, concurrently and from any thread. Only a template that compiled is
# kept: one that fails raises again each time.
_COMPILED_TEMPLATES: ByteBudgetCache[_CompiledTemplateKey, _Jinja2Template] = ByteBudgetCache(
    budget_bytes=COMPILED_TEMPLATES_CACHE_BYTES, entry_bytes=COMPILED_TEMPLATES_CACHE_ENTRY_BYTES, max_entries=_COMPILED_TEMPLATES_KEPT
)


def _compiled_template_key(
    *,
    template_source: str,
    template_category: TemplateCategory,
    use_registry: bool,
    enable_async: bool,
    is_undefined_strict: bool,
) -> _CompiledTemplateKey:
    return _CompiledTemplateKey(
        source_digest=hashlib.sha256(template_source.encode("utf-8", "surrogatepass")).digest(),
        template_category=template_category,
        use_registry=use_registry,
        enable_async=enable_async,
        is_undefined_strict=is_undefined_strict,
        max_template_nodes=jinja2_parsing.MAX_TEMPLATE_NODES,
    )


def _compile_jinja2_template(
    template_source: str,
    *,
    template_category: TemplateCategory,
    template_owner: TemplateOwner,
    use_registry: bool = False,
    enable_async: bool = True,
    finalize: Callable[[Any], Any] | None = None,
    is_undefined_strict: bool = False,
) -> _Jinja2Template:
    """Compile a template, or reuse the one compiled before from the same source with the same settings.

    Without a caller's `finalize`, the template compiles in the environment shared by its settings
    (`shared_jinja2_env`) and is kept in `_COMPILED_TEMPLATES`, keyed by a digest of its source, those settings and the
    node limit in force (`_CompiledTemplateKey`), until it is the least recently used of a full cache. A template
    rendered with a caller's `finalize` compiles afresh in an environment of its own, the `finalize` being the render's,
    such as one holding the render's images.
    """
    try:
        if finalize is None:
            key = _compiled_template_key(
                template_source=template_source,
                template_category=template_category,
                use_registry=use_registry,
                enable_async=enable_async,
                is_undefined_strict=is_undefined_strict,
            )
            template = _COMPILED_TEMPLATES.get(key=key)
            if template is None:
                jinja2_env = shared_jinja2_env(
                    template_category=template_category,
                    use_registry=use_registry,
                    enable_async=enable_async,
                    is_undefined_strict=is_undefined_strict,
                )
                compiled = _compile_with_env(jinja2_env=jinja2_env, template_source=template_source)
                template = compiled.template
                _COMPILED_TEMPLATES.keep(key=key, value=template, weight=compiled.weight)
            return template
        if use_registry:
            jinja2_env = make_jinja2_env_from_registry(
                template_category=template_category,
                enable_async=enable_async,
                finalize=finalize,
                is_undefined_strict=is_undefined_strict,
            )
        else:
            jinja2_env = make_jinja2_env_without_loader(
                template_category=template_category,
                enable_async=enable_async,
                finalize=finalize,
                is_undefined_strict=is_undefined_strict,
            )
        return _compile_with_env(jinja2_env=jinja2_env, template_source=template_source).template
    except TemplateNestingError as exc:
        raise Jinja2TemplateInvalidError.make_for_owner(fault=TEMPLATE_NESTING_FAULT, template_owner=template_owner) from exc
    except TemplateSizeError as exc:
        raise Jinja2TemplateInvalidError.make_for_owner(fault=exc.message or "", template_owner=template_owner) from exc
    except TemplateSyntaxError as exc:
        # A filter or test the environment does not define, outside any branch, is a `TemplateAssertionError`
        # that compiling finds; a method's template is only parsed at load, so this is where it surfaces.
        raise _make_invalid_template_error(template_error=exc, template_source=template_source, template_owner=template_owner) from exc
    except TEMPLATE_NESTING_ERRORS as exc:
        # Nested past what Python's compiler can follow, such as more `{% for %}` blocks inside one another than it
        # nests statically: the template cannot render as written.
        raise Jinja2TemplateInvalidError.make_for_owner(fault=TEMPLATE_NESTING_FAULT, template_owner=template_owner) from exc


def _prepare_templating_context(
    templating_context: dict[str, Any],
    *,
    templating_style: TemplatingStyle | None,
    template_owner: TemplateOwner,
) -> dict[str, Any]:
    # Create a copy to avoid mutating the caller's original dictionary
    prepared_templating_context = templating_context.copy()
    if templating_style:
        _add_to_templating_context(
            templating_context=prepared_templating_context,
            jinja2_context_key=Jinja2ContextKey.TAG_STYLE,
            value=templating_style.tag_style,
            template_owner=template_owner,
        )
        _add_to_templating_context(
            templating_context=prepared_templating_context,
            jinja2_context_key=Jinja2ContextKey.TEXT_FORMAT,
            value=templating_style.text_format,
            template_owner=template_owner,
        )
    return prepared_templating_context


#: The file name Jinja2 gives a template compiled from a string, in the frames it rewrites into a render's traceback.
_TEMPLATE_FRAME_FILENAME = "<template>"

# The name a strict undefined's message says is missing: Jinja2 words it "'name' is undefined", "... has no attribute
# 'name'" or "... has no element 'name'", where what comes before the name can quote an object's class.
_UNDEFINED_NAME_PATTERN = re.compile(r"(?:has no (?:attribute|element) |^)'([^']+)'(?: is undefined)?$")


def template_line_of(*, render_error: BaseException) -> int | None:
    """The line of the template a render failed at, read off the frame Jinja2 writes for the template in its traceback.

    The innermost such frame is the one that raised. ``None`` when the traceback holds none, such as for a failure
    raised before the render ran.
    """
    template_line: int | None = None
    traceback = render_error.__traceback__
    while traceback is not None:
        if traceback.tb_frame.f_code.co_filename == _TEMPLATE_FRAME_FILENAME:
            template_line = traceback.tb_lineno
        traceback = traceback.tb_next
    return template_line


class SpelledNames(NamedTuple):
    """The names a template's own source spells, read off the template Jinja2 parses, never off its text.

    ``references`` are the names it reads, stores or reaches as a variable or an attribute: a variable (``invoice``), an
    attribute (``.total``), a key written as a literal (``['total']``, ``attr('total')``, ``{'total': ...}``), a
    keyword's name (``namespace(total=...)``), a namespace's attribute it sets, a macro's name, and a name a replacement
    field of a format string reads, where the literal is the string a ``.format`` or ``.format_map`` call formats
    (``'{0.total}'.format(invoice)``), which the sandboxed formatter reads as an attribute or a key. ``filters_and_tests``
    are the filters and tests it applies. A name the template reaches through a value, ``notes[patient_id]``, is none of
    them: that name is a value of the run's data. Nor is a word any other string literal holds, ``mode == 'debug'``, which
    no access reads.
    """

    references: frozenset[str]
    filters_and_tests: frozenset[str]


# The methods of a string that format it, reading its replacement fields as attributes and keys of their arguments.
_FORMAT_METHODS = frozenset({"format", "format_map"})

# A part of a replacement field's name after its first: an attribute (`.total`) or a key (`[total]`), as `str.format` reads it.
_FORMAT_FIELD_PART_PATTERN = re.compile(r"\.(?P<attribute>[^.\[]*)|\[(?P<key>[^\]]*)\]")


# How deep the scan follows replacement fields nested in format specs: `string.Formatter`, which the sandbox's formatter
# extends, reads a field of the string (depth 0), of its spec (1) and of that spec's spec (2), then refuses to go deeper.
_FORMAT_SPEC_MAX_DEPTH = 2


def _format_string_names(*, format_string: str) -> set[str]:
    """The names the replacement fields of a `str.format` string read: argument names, attributes and keys, nested fields included.

    The scan runs while a refusal is being built, outside the render's own error handling, so it walks the nested specs
    without recursion and never past `_FORMAT_SPEC_MAX_DEPTH`. A string nested deeper, or one that does not parse as a
    format string, counts nothing at all, so a name only it writes is withheld rather than named: the refusal comes out
    as itself, whatever the literal holds.
    """
    names: set[str] = set()
    pending: list[tuple[str, int]] = [(format_string, 0)]
    while pending:
        text, depth = pending.pop()
        if depth > _FORMAT_SPEC_MAX_DEPTH:
            return set()
        try:
            parsed_fields = list(string.Formatter().parse(text))
        except ValueError:
            return set()
        for _, field_name, format_spec, _ in parsed_fields:
            if field_name is None:
                continue
            argument_name = re.split(r"[.\[]", field_name, maxsplit=1)[0]
            if argument_name and not argument_name.isdigit():
                names.add(argument_name)
            for part in _FORMAT_FIELD_PART_PATTERN.finditer(field_name[len(argument_name) :]):
                name = part.group("attribute") if part.group("attribute") is not None else part.group("key")
                if name and not name.isdigit():
                    names.add(name)
            if format_spec:
                pending.append((format_spec, depth + 1))
    return names


def _formatted_literal(*, call: nodes.Call) -> str | None:
    """The string literal a call formats, ``'{0.x}'.format(v)`` or ``'{0.x}' | attr('format')`` called, else ``None``."""
    match call.node:
        case nodes.Getattr(node=nodes.Const(value=str() as format_string), attr=str() as method) if method in _FORMAT_METHODS:
            return format_string
        case nodes.Filter(name="attr", node=nodes.Const(value=str() as format_string), args=[nodes.Const(value=str() as method)]) if (
            method in _FORMAT_METHODS
        ):
            return format_string
        case _:
            return None


def template_spelled_names(*, template_source: str) -> SpelledNames:
    """The names ``template_source`` spells (see ``SpelledNames``), none when it does not parse.

    ``template_source`` is the source Jinja2 compiles, after Pipelex's sigils are rewritten into Jinja2's syntax. Parsing
    runs none of the template.
    """
    jinja2_env = shared_jinja2_env(template_category=TemplateCategory.BASIC, use_registry=False, enable_async=False, is_undefined_strict=False)
    try:
        parsed_template = parse_jinja2_template(jinja2_env=jinja2_env, template_source=template_source)
    except TemplateSyntaxError:
        return SpelledNames(references=frozenset(), filters_and_tests=frozenset())
    references: set[str] = set()
    filters_and_tests: set[str] = set()
    spelling_nodes = (
        nodes.Name,
        nodes.Getattr,
        nodes.NSRef,
        nodes.Keyword,
        nodes.Getitem,
        nodes.Pair,
        nodes.Macro,
        nodes.Filter,
        nodes.Test,
        nodes.Call,
    )
    for node in parsed_template.find_all(spelling_nodes):
        match node:
            case nodes.Call():
                format_string = _formatted_literal(call=node)
                if format_string is not None:
                    references |= _format_string_names(format_string=format_string)
            case nodes.Name(name=str() as name) | nodes.Macro(name=str() as name):
                references.add(name)
            case nodes.Getattr(attr=str() as attribute) | nodes.NSRef(attr=str() as attribute):
                references.add(attribute)
            case nodes.Keyword(key=str() as key):
                references.add(key)
            case nodes.Getitem(arg=nodes.Const(value=str() as key)) | nodes.Pair(key=nodes.Const(value=str() as key)):
                references.add(key)
            case nodes.Filter(name=str() as filter_name):
                filters_and_tests.add(filter_name)
                # `attr('name')` reaches the attribute a literal names.
                if filter_name == "attr" and node.args and isinstance(node.args[0], nodes.Const) and isinstance(node.args[0].value, str):
                    references.add(node.args[0].value)
            case nodes.Test(name=str() as test_name):
                filters_and_tests.add(test_name)
            case _:
                pass
    return SpelledNames(references=frozenset(references), filters_and_tests=frozenset(filters_and_tests))


def undefined_variable_name(*, undefined_error: UndefinedError, template_source: str) -> str | None:
    """The name an undefined's error says is missing, when the template itself spells it, else ``None``.

    Jinja2 names what a template reached for, which is the template's own name for ``{{ invoice.total }}``, but the
    run's value for ``{{ notes[patient_id] }}``, a key of the data: a name is given only when the parsed template spells
    it as a variable or an attribute (see ``template_spelled_names``), so a key drawn from the data, which no message
    carries, never is, even when the same word appears elsewhere in the template's text. ``template_source`` is the
    source Jinja2 compiled, after Pipelex's sigils are rewritten.
    """
    match = _UNDEFINED_NAME_PATTERN.search(undefined_error.message or "")
    if match is None:
        return None
    name = match.group(1)
    return name if name in template_spelled_names(template_source=template_source).references else None


def _describe_render_error(*, description: str, render_error: BaseException) -> str:
    """A fixed description of a render's failure, with the class Jinja2 or Python raised and the template's line.

    Neither the exception's own text nor the template source is written: Jinja2's and Python's texts can quote a value
    the template reached, which is the run's data, or a name drawn from it, and the source is the method's own text, or
    for Pipelex's own templates the run's data they render.
    """
    template_line = template_line_of(render_error=render_error)
    where = f", at line {template_line} of the template" if template_line is not None else ""
    return f"{description} ({type(render_error).__name__}{where})"


def _spells_every_name(*, named: tuple[str, ...], template_source: str) -> bool:
    """Whether the parsed template spells every name a refusal quotes, the sandbox's and the budget's alike.

    A name spelled as a variable, an attribute or a literal key is the template's own (see ``template_spelled_names``), and
    so is one a replacement field reads in the format string a ``.format`` or ``.format_map`` call formats, such as the
    ``_x`` of ``{{ '{0._x}'.format(v) }}``: the template's own literal holds it, so naming it leaks nothing of the run's
    data. No other text of the template counts, a word another string literal holds (``mode == 'debug _x'``) or the plain
    text outside its expressions, so a key the data chose that the template happens to write elsewhere is still withheld.
    """
    if not named:
        return True
    spelled_references = template_spelled_names(template_source=template_source).references
    return all(name in spelled_references for name in named)


def _make_security_refusal(*, security_error: SecurityError, template_source: str) -> Jinja2TemplateSecurityError:
    """The sandbox's refusal, worded with the names it quotes and naming what it refused only where the template writes them all.

    A refusal names what the template reached for, which a template reading ``obj[key]``, ``obj | attr(key)`` or
    storing ``namespace({key: value})`` takes from the run's data: the sandbox words each refusal twice
    (``SandboxRefusalError``), and the wording with the names, and the refused name passed on as the problem's ``name``,
    are kept only when the parsed template spells every name the refusal quotes (``_spells_every_name``), a format
    string it formats included, such as the ``_x`` of ``{{ '{0._x}'.format(v) }}``. Otherwise the refusal carries
    neither, so the run's input reaches no message and no problem. A refusal worded by Jinja2 itself, not by the sandbox, is written as a
    fixed description and names nothing.
    """
    refused_name: str | None = None
    if isinstance(security_error, SandboxRefusalError):
        if _spells_every_name(named=security_error.named, template_source=template_source):
            refusal = security_error.message or ""
            refused_name = security_error.refused_name
        else:
            refusal = security_error.anonymous_message
    else:
        description = "the template reached for an attribute, a method or a call the sandbox does not allow"
        refusal = _describe_render_error(description=description, render_error=security_error)
    return Jinja2TemplateSecurityError(f"Jinja2 render — refused by the template sandbox: {refusal}", refused_name=refused_name)


# A template nesting macro calls or recursive loops deep enough reaches Python's recursion limit before
# its budget, which is the same overspending by another name.
_RECURSION_MSG = "Jinja2 render — refused by the render budget: the template nests calls deeper than Python allows."


def _make_budget_error_msg(*, budget_error: RenderBudgetExceededError, template_source: str) -> str:
    """The budget's refusal, which names the operation and its size, never the template source or a value.

    A refused call names the callable it called, which a template reading it by ``obj[key]`` or ``obj | attr(key)`` names
    by a value of the run's data: by the sandbox's own rule (``_spells_every_name``), the wording with the names is kept
    only when the parsed template spells every one (``RenderBudgetExceededError``).
    """
    is_spelled = _spells_every_name(named=budget_error.named, template_source=template_source)
    refusal = (budget_error.message or "") if is_spelled else budget_error.anonymous_message
    return f"Jinja2 render — refused by the render budget: {refusal}"


def _make_own_error_msg(*, error_label: str, error: Jinja2StuffError | Jinja2ContextError) -> str:
    # A refusal of Pipelex's own filters, whose message, like every raise site's of Pipelex, holds no run's data: no
    # argument the template handed the filter, which can be a value of the run's, and no value it refused.
    return f"Jinja2 render — {error_label}: '{error}'"


def _make_undefined_error_msg(*, undefined_error: UndefinedError, template_source: str) -> str:
    variable_name = undefined_variable_name(undefined_error=undefined_error, template_source=template_source)
    description = f"the template reads '{variable_name}', which is not defined" if variable_name else "the template reads a value that is not defined"
    return f"Jinja2 render — undefined error: {_describe_render_error(description=description, render_error=undefined_error)}"


# How Jinja2 words a filter or a test its environment does not define: "No filter named 'frob'." when it compiles the
# template, "No filter named 'frob' found." when it renders a branch that applies it.
_UNKNOWN_FILTER_OR_TEST_PATTERN = re.compile(r"^No (?P<kind>filter|test) named '(?P<name>[^']+)'")


def _describe_template_fault(*, template_error: TemplateError, template_source: str) -> str:
    """What Jinja2 refused in a template, as a fixed description and the template's line, never Jinja2's own text.

    A syntax error's text quotes the token Jinja2 stopped at (``expected token 'end of print statement', got 'x'``),
    which is the template's text, and the template can be the run's data, as Pipelex's own templates render it: the
    description names the kind of fault and where it is. A filter or a test the environment does not define is named,
    as the author reads it best, when the parsed template applies it by that name.
    """
    unknown = _UNKNOWN_FILTER_OR_TEST_PATTERN.match(template_error.message or "")
    if unknown is not None:
        kind = unknown["kind"]
        if unknown["name"] in template_spelled_names(template_source=template_source).filters_and_tests:
            description = f"No {kind} named '{unknown['name']}'"
        else:
            description = f"the template applies a {kind} its environment does not define"
    elif isinstance(template_error, TemplateAssertionError):
        description = "the template uses a construct Jinja2 refuses where it stands"
    elif isinstance(template_error, TemplateSyntaxError):
        description = "syntax error"
    else:
        description = "the template uses a construct Jinja2 cannot render"
    template_line = template_error.lineno if isinstance(template_error, TemplateSyntaxError) else template_line_of(render_error=template_error)
    where = f" at line {template_line}" if template_line else ""
    return f"{description}{where}."


def _make_invalid_template_error(*, template_error: TemplateError, template_source: str, template_owner: TemplateOwner) -> Jinja2TemplateInvalidError:
    """The error of a template that cannot render as written, coded by its owner.

    Its message gives what Jinja2 refused as a fixed description and the template's line (see
    ``_describe_template_fault``), never Jinja2's own text, the template source nor the line Jinja2 would quote with
    it, so on a method's template it can be the ``finding`` parameter its problem shows the caller.
    """
    if isinstance(template_error, TemplateNotFound):
        # A template without a loader (every method template) has nothing to include or extend. The name is left out:
        # an include can name its template by a value of the run's data.
        fault = "template not found: the template includes, imports or extends a template it cannot reach."
    else:
        fault = _describe_template_fault(template_error=template_error, template_source=template_source)
    return Jinja2TemplateInvalidError.make_for_owner(fault=fault, template_owner=template_owner)


def _make_data_render_error(*, msg: str, template_owner: TemplateOwner) -> Jinja2TemplateRenderError:
    """The error of a render that failed on this run's data or on the template, which nothing here tells apart."""
    return _coded_by_owner(error=Jinja2TemplateRenderError(msg), template_owner=template_owner)


def _make_context_render_error(*, msg: str, context_error: Jinja2ContextError, template_owner: TemplateOwner) -> Jinja2TemplateRenderError:
    """The error of a render whose filter refused the context or the value: on a method's template, the filter's code."""
    render_error = Jinja2TemplateRenderError(msg)
    if context_error.own_error_code is not None:
        render_error.with_error_code(context_error.own_error_code)
    return _coded_by_owner(error=render_error, template_owner=template_owner)


# What a render can raise, each translated by `_make_render_failure`. `SecurityError`, `MissingItemReadError`, `UndefinedError` and
# `FilterArgumentError` are `TemplateRuntimeError`s, and `RenderBudgetExceededError` a `TemplateError`; they are named
# for the reader.
_RENDER_FAILURES: tuple[type[BaseException], ...] = (
    SecurityError,
    RenderBudgetExceededError,
    RecursionError,
    Jinja2StuffError,
    Jinja2ContextError,
    TemplateSyntaxError,
    MissingItemReadError,
    UndefinedError,
    FilterArgumentError,
    TemplateNotFound,
    TemplateRuntimeError,
    ArithmeticError,
    TypeError,
    ValueError,
)


def _make_render_failure(
    *, render_error: BaseException, template_source: str, template_owner: TemplateOwner
) -> ToolError | Jinja2TemplateSecurityError:
    """Translate what a render raised into the error the render reports, coded by the template's owner.

    The order of the arms matters: a refusal of the sandbox, an undefined value and a filter refusing its argument are
    `TemplateRuntimeError`s too, and only what is left of that family, the plain `TemplateRuntimeError` Jinja2 raises
    for the template's own constructs, such as a filter or a test inside a branch that the environment does not define,
    is the template's fault on any input.

    What Jinja2 or Python raised while rendering is written as a fixed description, its class and the template's line,
    never its own text, which can quote a value the template reached, such as a key of the run's data
    (``'dict object' has no attribute '<the key>'``) or a type error's operands.
    """
    if isinstance(render_error, SecurityError):
        return _coded_by_owner(
            error=_make_security_refusal(security_error=render_error, template_source=template_source), template_owner=template_owner
        )
    if isinstance(render_error, (RenderBudgetExceededError, RecursionError)):
        budget_msg: str
        budget_kind: PipeTemplateBudgetExceededOperation | None
        budget_limit: int | None
        if isinstance(render_error, RenderBudgetExceededError):
            budget_msg = _make_budget_error_msg(budget_error=render_error, template_source=template_source)
            budget_kind = render_error.kind
            budget_limit = render_error.limit
        else:
            # The bound a recursion passed is Python's own limit on nested calls.
            budget_msg = _RECURSION_MSG
            budget_kind = PipeTemplateBudgetExceededOperation.RECURSION
            budget_limit = sys.getrecursionlimit()
        match template_owner:
            case TemplateOwner.METHOD:
                method_budget_error = Jinja2TemplateBudgetError(budget_msg)
                if budget_kind is not None and budget_limit is not None:
                    method_budget_error.with_params(operation=budget_kind, limit=budget_limit)
                return method_budget_error
            case TemplateOwner.PIPELEX:
                # Pipelex's own template only overspends on data too large to display.
                return Jinja2TemplateBudgetError(budget_msg).with_error_code(CoreCode.INPUT_TOO_LARGE)
    if isinstance(render_error, Jinja2ContextError):
        msg = _make_own_error_msg(error_label="context error", error=render_error)
        return _make_context_render_error(msg=msg, context_error=render_error, template_owner=template_owner)
    if isinstance(render_error, Jinja2StuffError):
        msg = _make_own_error_msg(error_label="stuff error", error=render_error)
        return _make_data_render_error(msg=msg, template_owner=template_owner)
    if isinstance(render_error, MissingItemReadError):
        return _make_data_render_error(msg=f"Jinja2 render — missing item: {render_error.message}", template_owner=template_owner)
    if isinstance(render_error, UndefinedError):
        msg = _make_undefined_error_msg(undefined_error=render_error, template_source=template_source)
        return _make_data_render_error(msg=msg, template_owner=template_owner)
    if isinstance(render_error, FilterArgumentError):
        # A filter refusing its argument may be refusing this run's value (`reverse` on a value that is not iterable)
        # as well as the template's own literal, which nothing here tells apart, so it is not the template's alone.
        description = "a filter refused its argument"
        msg = f"Jinja2 render — filter argument error: {_describe_render_error(description=description, render_error=render_error)}"
        return _make_data_render_error(msg=msg, template_owner=template_owner)
    if isinstance(render_error, (TemplateSyntaxError, TemplateNotFound, TemplateRuntimeError)):
        return _make_invalid_template_error(template_error=render_error, template_source=template_source, template_owner=template_owner)
    if isinstance(render_error, ArithmeticError):
        # The template's own arithmetic, the sandbox's range cap included: `range` raises OverflowError past it.
        description = "the template's arithmetic failed, or a range overran the sandbox's limit"
        msg = f"Jinja2 render — arithmetic error: {_describe_render_error(description=description, render_error=render_error)}"
        return _make_data_render_error(msg=msg, template_owner=template_owner)
    if isinstance(render_error, TypeError):
        # Often an iteration over a method, or an attribute reached the wrong way.
        description = "the template applied an operation to a value of a type that does not support it"
        msg = f"Jinja2 render — type error: {_describe_render_error(description=description, render_error=render_error)}"
        return _make_data_render_error(msg=msg, template_owner=template_owner)
    if isinstance(render_error, ValueError):
        # A filter or a string method refusing this run's value (`wordwrap(0)`, `'{:d}'.format('a')`), or the template's own
        # literal, which nothing here tells apart, so it is not the template's alone.
        description = "a filter or a method refused the value it was given"
        msg = f"Jinja2 render — value error: {_describe_render_error(description=description, render_error=render_error)}"
        return _make_data_render_error(msg=msg, template_owner=template_owner)
    msg = f"Jinja2 render — {type(render_error).__name__} is not a failure the render translates"
    raise PipelexUnexpectedError(msg) from render_error


@contextmanager
def locating_template_refusal(*, template_field: str) -> Generator[None]:
    """Locate a refusal of the template sandbox the block raises on ``template_field``, the field the template is written in.

    The render knows the template's source, never which field of which pipe wrote it, so the code that renders a pipe's
    template wraps the render, naming the field as the method writes it: ``template``, ``prompt``, ``system_prompt``,
    ``expression`` or ``construct.<field>``. A refusal that already names a field keeps it, the innermost site knowing
    best.

    Raises:
        Jinja2TemplateSecurityError: What the block raised, located on the field.
    """
    try:
        yield
    except Jinja2TemplateSecurityError as exc:
        if exc.template_field is None:
            exc.with_template_field(template_field=template_field)
        raise


def _render_template_sync(
    *, template: _Jinja2Template, template_source: str, templating_context: dict[str, Any], template_owner: TemplateOwner
) -> str:
    try:
        generated_text: str = template.render(**templating_context)
    except _RENDER_FAILURES as exc:
        raise _make_render_failure(render_error=exc, template_source=template_source, template_owner=template_owner) from exc
    return generated_text


async def _render_template_async(
    *, template: _Jinja2Template, template_source: str, templating_context: dict[str, Any], template_owner: TemplateOwner
) -> str:
    try:
        generated_text: str = await template.render_async(**templating_context)
    except _RENDER_FAILURES as exc:
        raise _make_render_failure(render_error=exc, template_source=template_source, template_owner=template_owner) from exc
    return generated_text


# The longest template an async render compiles on the event loop: Jinja2 and Python compile a template of this length
# in a few milliseconds at most, less than handing it to a thread would cost to wait for.
_INLINE_COMPILE_MAX_CHARS = 1024

#: How many long templates compile at once in a process.
_TEMPLATE_COMPILE_MAX_THREADS = 4

# The pool a long template compiles in. On a loop that takes no callbacks from other threads, the deterministic loop that
# runs Temporal workflow code among them, the compile runs inline instead, since that loop lends no thread
# (`WorkerThreads.run`). The pool is bounded, so a burst of renders never takes the threads asyncio's default executor
# lends every other blocking call of the process.
_TEMPLATE_COMPILE_THREADS = WorkerThreads(name="pipelex-template-compile", max_workers=_TEMPLATE_COMPILE_MAX_THREADS)


def render_jinja2_sync(
    template_source: str,
    *,
    template_category: TemplateCategory,
    templating_context: dict[str, Any],
    templating_style: TemplatingStyle | None = None,
    use_registry: bool = False,
    template_owner: TemplateOwner = TemplateOwner.PIPELEX,
) -> str:
    """Render a template; `template_owner` decides whose fault a failure is, Pipelex's own unless said otherwise."""
    template = _compile_jinja2_template(
        template_source=template_source,
        template_category=template_category,
        template_owner=template_owner,
        use_registry=use_registry,
        enable_async=False,
    )
    prepared_templating_context = _prepare_templating_context(
        templating_context=templating_context,
        templating_style=templating_style,
        template_owner=template_owner,
    )
    return _render_template_sync(
        template=template,
        template_source=template_source,
        templating_context=prepared_templating_context,
        template_owner=template_owner,
    )


async def render_jinja2_async(
    template_source: str,
    *,
    template_category: TemplateCategory,
    templating_context: dict[str, Any],
    templating_style: TemplatingStyle | None = None,
    use_registry: bool = False,
    finalize: Callable[[Any], Any] | None = None,
    is_undefined_strict: bool = False,
    template_owner: TemplateOwner = TemplateOwner.PIPELEX,
) -> str:
    """Render a template; `template_owner` decides whose fault a failure is, Pipelex's own unless said otherwise.

    A method's template is rendered through `pipelex.cogt.templating.template_rendering.render_template`, which says so.
    A template longer than `_INLINE_COMPILE_MAX_CHARS` is compiled in a worker thread, so that compiling it never
    holds the event loop the other runs of the process share, and inline on a loop that lends no thread, such as the one
    running Temporal workflow code. A template compiled before from the same source and settings is reused as it is,
    on the loop (`_compile_jinja2_template`).
    """

    def compile_template() -> _Jinja2Template:
        return _compile_jinja2_template(
            template_source=template_source,
            template_category=template_category,
            template_owner=template_owner,
            use_registry=use_registry,
            finalize=finalize,
            is_undefined_strict=is_undefined_strict,
        )

    kept_template = (
        None
        if finalize is not None
        else _COMPILED_TEMPLATES.get(
            key=_compiled_template_key(
                template_source=template_source,
                template_category=template_category,
                use_registry=use_registry,
                enable_async=True,
                is_undefined_strict=is_undefined_strict,
            )
        )
    )
    if kept_template is not None:
        template = kept_template
    elif len(template_source) <= _INLINE_COMPILE_MAX_CHARS:
        template = compile_template()
    else:
        template = await _TEMPLATE_COMPILE_THREADS.run(compile_template)
    prepared_templating_context = _prepare_templating_context(
        templating_context=templating_context,
        templating_style=templating_style,
        template_owner=template_owner,
    )
    return await _render_template_async(
        template=template,
        template_source=template_source,
        templating_context=prepared_templating_context,
        template_owner=template_owner,
    )
