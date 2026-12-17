"""Rendering helpers shared by the two Python types emitters (structures + plain pydantic).

Only the target-agnostic pieces live here: the module's names (`PythonModuleNames`, which registers each import and
spells each name a class body reads so that no field or class of the module shadows it), default-value formatting, the generated-file header
(carrying the extension-file subclassing story), the `= Field(...)` assignment, the `Literal[...]`
annotation, and the import block. String escaping and the class docstring are rendered by
`pipelex.tools.misc.python_literals`. Each Python emitter keeps its own
resolved-type -> annotation walker, because the concept spelling (runtime content classes vs.
generated models) differs.
"""

import ast
import builtins
import sys
from collections import defaultdict
from collections.abc import Iterable
from datetime import date, datetime, time
from typing import Any, Self, cast

from pipelex.codegen.exceptions import CodegenEmissionError
from pipelex.codegen.resolved_concepts import ResolvedConcept
from pipelex.core.concepts.resolved_fields import ResolvedField, iter_imprecision_reasons
from pipelex.tools.misc.generated_module_shape import generated_module_shape_refusal
from pipelex.tools.misc.python_literals import comment_lines, escape_py_string

# Ruff's own default `line-length`, and deliberately not this repo's 150. It is the *tightest* width a
# consumer is likely to lint at, and the threshold has to be the tightest one to be safe: anything we
# leave flat must fit under every config we claim to support. Past it we emit an already-exploded form
# with a magic trailing comma, which the formatter pins at any width — so the only shapes still at the
# mercy of a consumer's setting are flat lines under 88 columns, which a narrower config would rewrap.
PY_EXPLODE_WIDTH = 88

# One level of the generated class body. Emitted code is always 4-space indented.
_PY_INDENT = "    "

# The class attributes an emitted class assigns without an annotation: the `model_config` that keeps an opaque concept's
# fields on validation.
_CLASS_ATTRIBUTE_ASSIGNMENTS = frozenset({"model_config"})

# What leads the alias of a shadowed name. No field name starts with an underscore (`structure_field_name_refusal`) and no
# class name does, a concept code starting with a capital, so an alias spelled this way can never be shadowed in turn.
_SHADOWED_NAME_ALIAS_PREFIX = "_"

# The separator of an aliased import, `from datetime import date as _date`.
_ALIAS_SEPARATOR = " as "


class PythonModuleNames:
    """The imports of an emitted module, and the spelling by which its class bodies read each name they import or a builtin.

    An emitted class binds each of its fields in its own namespace by the field's assignment, and pydantic resolves the
    annotations of the class there before the module's globals. So a field named like a name the class body reads would
    shadow that name for its own annotation and for every line after it: `date: date = Field(...)` annotates the field
    with its own `FieldInfo`, which pydantic 2.12 and later refuse at import, and a field named `Field`, `str` or
    `TextContent` breaks the fields declared after it. A class of the module rebinds its name the same way for every class
    after it: a concept `Field` would replace pydantic's `Field`, and a concept `BaseModel` would become the base of the
    models after it. Every name a class reads from a module, the builtins included, is spelled through `read`, which
    imports a name any field or class of the module is named like under an alias led by an underscore
    (`from datetime import date as _date`, `from builtins import str as _str`), and any other name under its own
    spelling, so a module that shadows nothing is written as before. The runtime structure generator builds its classes
    from data, where no name is read, so only the emitters need this.

    The names of the concept classes the module defines are not imports and cannot be aliased: a field named like the
    class of a concept its structure refers to still shadows it.
    """

    def __init__(self, *, shadowed_names: Iterable[str]):
        self.statements: set[str] = set()
        self._shadowed_names = frozenset(shadowed_names)

    def read(self, *, module: str, name: str) -> str:
        """The spelling by which a class body reads `name` from `module`, registering its import.

        Args:
            module: The module the name is imported from, `builtins` for a builtin, which is imported only when aliased
            name: The name the class body reads

        Returns:
            The name itself, or its alias when a field or a class of the module is named like it
        """
        if name in self._shadowed_names:
            alias = f"{_SHADOWED_NAME_ALIAS_PREFIX}{name}"
            self.statements.add(f"from {module} import {name}{_ALIAS_SEPARATOR}{alias}")
            return alias
        if module != builtins.__name__:
            self.statements.add(f"from {module} import {name}")
        return name

    @classmethod
    def for_module(cls, *, concepts: Iterable[ResolvedConcept], class_names: Iterable[str]) -> Self:
        """The names of a module emitting these concepts as these classes, aliasing every name a field or a class is named like."""
        field_names = {concept_field.name for concept in concepts for concept_field in concept.fields}
        return cls(shadowed_names=field_names.union(class_names))


def python_header(*, target: str) -> str:
    """The generated-file header: an AUTOGENERATED marker plus the extension-file (subclassing) story."""
    return (
        "# ---------------------------------------------------------------------------\n"
        "# AUTOGENERATED by Pipelex codegen — DO NOT EDIT.\n"
        "#\n"
        "# This file is a projection of a normalized MTHDS library crate. It is\n"
        "# regenerated from the method; any hand edit here is overwritten.\n"
        "#\n"
        "# To customize a generated type, do NOT edit this file. Create a sibling\n"
        "# module and subclass — subclasses survive regeneration:\n"
        "#\n"
        "#     # my_types_ext.py\n"
        "#     from .structures import Report\n"
        "#\n"
        "#     class MyReport(Report):\n"
        "#         ...\n"
        "#\n"
        f"# projection: types / {target}\n"
        "# ---------------------------------------------------------------------------\n"
    )


def format_default_value(value: Any, *, names: PythonModuleNames) -> str:
    """Format a default value as Python source. Temporal values rebuild via `fromisoformat` on the `date` / `datetime` /
    `time` names the generated module imports (repr module-qualifies them), read through `names`, which imports them.
    """
    if isinstance(value, str):
        return escape_py_string(value)
    if isinstance(value, datetime):
        return f'{names.read(module="datetime", name="datetime")}.fromisoformat("{value.isoformat()}")'
    if isinstance(value, date):
        return f'{names.read(module="datetime", name="date")}.fromisoformat("{value.isoformat()}")'
    if isinstance(value, time):
        return f'{names.read(module="datetime", name="time")}.fromisoformat("{value.isoformat()}")'
    if isinstance(value, list):
        items = cast("list[Any]", value)
        return f"[{', '.join(format_default_value(item, names=names) for item in items)}]"
    if isinstance(value, dict):
        pairs = cast("dict[str, Any]", value)
        rendered = [f"{format_default_value(key, names=names)}: {format_default_value(pairs[key], names=names)}" for key in sorted(pairs)]
        return f"{{{', '.join(rendered)}}}"
    return repr(value)


def field_line(field: ResolvedField, *, annotation: str, names: PythonModuleNames) -> str:
    """Render one `name: <annotation> = Field(...)` line, surfacing any type-tree imprecision inline.

    `annotation` must already carry optionality in the emitter's own idiom (`Optional[...]` or `... | None`).

    Registers its own `Field` import, through `names`, like every other renderer here: an import nobody uses is an `F401`
    that `ruff check --fix` deletes, which rewrites the body bytes and breaks the stamp. Demand-driven
    is the only way that stays true for every crate shape — a crate of only opaque concepts, or only
    concepts refining a native, emits no field line at all.
    """
    field_call = names.read(module="pydantic", name="Field")
    params: list[str]
    if field.required and field.default_value is None:
        params = ["..."]
    elif field.default_value is not None:
        params = [f"default={format_default_value(field.default_value, names=names)}"]
    else:
        params = ["default=None"]
    params.append(f"description={escape_py_string(field.description)}")

    comment, comment_continuation = _imprecision_comment(field)

    flat = f"    {field.name}: {annotation} = {field_call}({', '.join(params)})"
    # The trailing comment counts toward the width: ruff splits the call to fit `)  # imprecise: …` too. An annotation
    # the emitter already exploded over several lines is never part of a flat line.
    is_exploded_annotation = "\n" in annotation
    if not is_exploded_annotation and len(flat) + len(comment) <= PY_EXPLODE_WIDTH:
        return flat + comment + comment_continuation

    # Too long to be left alone: hand the formatter an already-exploded call with a magic trailing comma,
    # which pins the shape at *any* line-length (verified 60..200). A long authored description or choice
    # list has no width-independent flat form, so this is the only rendering a consumer's `ruff format`
    # cannot rewrite. The annotation gets the same treatment when the head line alone is still too long.
    opening = f"    {field.name}: "
    head_overhead = len(opening) + len(f" = {field_call}(")
    head_annotation = annotation if is_exploded_annotation else explode_bracket(annotation, budget=PY_EXPLODE_WIDTH - head_overhead)
    head = f"{opening}{head_annotation} = {field_call}("
    body = "".join(f"        {param},\n" for param in params)
    return f"{head}\n{body}    ){comment}{comment_continuation}"


def _imprecision_comment(field: ResolvedField) -> tuple[str, str]:
    """The `# imprecise:` comment of a field, as its trailing part and the comment lines that continue it, or two empty strings.

    The reasons quote authored names, so the comment is written through `comment_lines`: each line of it is led by its
    own `#`, and no line break in a reason can end the comment and leave the rest of the reason to be read as code.
    Its first line trails the field; any further one sits on its own line below it, at the field's indentation.
    """
    reasons = list(dict.fromkeys(iter_imprecision_reasons(field.resolved_type)))
    if not reasons:
        return "", ""
    first_line, *continuation = comment_lines(f"imprecise: {'; '.join(reasons)}")
    return f"  # {first_line}", "".join(f"\n{_PY_INDENT}# {line}".rstrip() for line in continuation)


def _split_top_level(inner: str) -> list[str]:
    """Split `a, b[c, d], e` on its top-level commas only — outside a bracket *and* outside a literal.

    The literal half is not decoration: a `Literal[...]` member is authored text, and an ordinary choice
    like `"yes, absolutely"` carries a comma. Split on it and the exploded annotation is two unterminated
    strings — generated Python that does not parse. Both quote styles have to be walked, because
    `escape_py_string` falls back to a single-quoted `repr` for a choice that itself contains a `"`.
    """
    members: list[str] = []
    depth = 0
    current = ""
    quote: str | None = None
    escaped = False
    for char in inner:
        if escaped:
            escaped = False
        elif quote is not None:
            if char == "\\":
                escaped = True
            elif char == quote:
                quote = None
        elif char in {'"', "'"}:
            quote = char
        elif char == "," and depth == 0:
            members.append(current.strip())
            current = ""
            continue
        else:
            # Every bracket nests: a member may be a call or a table, such as `ContractFacts({...})`, whose commas are its own.
            depth += {"[": 1, "]": -1, "(": 1, ")": -1, "{": 1, "}": -1}.get(char, 0)
        current += char
    members.append(current.strip())
    return members


def explode_bracket(text: str, *, budget: int) -> str:
    """Split a `Name[a, b, c]` annotation (optionally `| None`) across lines, if it exceeds `budget`.

    Only the outermost bracket, and only when splitting it actually helps — that mirrors `ruff format`,
    which breaks at the outermost bracket first and stops as soon as the result fits, so the emitted shape
    is the one the formatter would have produced and therefore the one it leaves alone. The magic trailing
    comma is what pins it: with it, no line-length setting can rejoin the members.

    An optional annotation needs the parenthesized union form ruff wraps it in, one indent level deeper —
    `X[…] | None` is not a bracket at its tail, so the flat spelling would otherwise be left too long.
    """
    if len(text) <= budget:
        return text
    optional_suffix = " | None"
    base, is_optional = (text[: -len(optional_suffix)], True) if text.endswith(optional_suffix) else (text, False)
    if not base.endswith("]"):
        return text
    name, _, inner = base.partition("[")
    if not name or not inner:
        return text

    members = _split_top_level(inner[:-1])
    if len(members) < 2:
        return text

    depth = 3 if is_optional else 2
    rendered = "".join(f"{_PY_INDENT * depth}{member},\n" for member in members)
    exploded = f"{name}[\n{rendered}{_PY_INDENT * (depth - 1)}]"
    if not is_optional:
        return exploded
    return f"(\n{_PY_INDENT * 2}{exploded}\n{_PY_INDENT * 2}| None\n{_PY_INDENT})"


def any_annotation(*, names: PythonModuleNames) -> str:
    """The `Any` annotation, registering its import — the honest spelling for an imprecise type."""
    return names.read(module="typing", name="Any")


def literal_annotation(*, choices: list[str] | None, names: PythonModuleNames) -> str:
    """The `Literal[...]` annotation, with double-quoted members (`repr()` would pick single quotes)."""
    members = ", ".join(escape_py_string(choice) for choice in choices or [])
    return f"{names.read(module='typing', name='Literal')}[{members}]"


def render_import_block(imports: set[str]) -> str:
    """Render the collected imports the way isort would, so the artifact is lint-clean on arrival.

    A flat `sorted()` over the raw statements is not isort order. Three things it misses: `from X import a`
    and `from X import b` have to merge into one line, stdlib has to be separated from third-party by
    a blank line, and a merged line past `PY_EXPLODE_WIDTH` has to arrive already exploded (see
    `_import_statement`) or the consumer's formatter explodes it for us.

    Grouping targets the **consumer's** tree, where `pipelex` is an installed dependency and therefore
    third-party. In this repo `pipelex` is first-party, so ruff here wants the opposite order — but no
    generated artifact is ever committed to this repo, and the consumer is the only one who lints these
    files. `tests/unit/pipelex/codegen/test_emitted_artifacts_are_lint_clean.py` lints them as a consumer
    would, for that reason.

    An aliased name (`from datetime import date as _date`) is a statement of its own, as isort writes it by default, and
    the statements of one module are ordered by their first member the way isort orders them: constants, then classes,
    then the rest, each by name, the plain statement before the aliased ones of the same name.
    """
    names_by_module: dict[str, set[str]] = defaultdict(set)
    aliases_by_module: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for statement in imports:
        module, _, members = statement.removeprefix("from ").partition(" import ")
        for member in members.split(","):
            name, separator, alias = member.strip().partition(_ALIAS_SEPARATOR)
            if separator:
                aliases_by_module[module].add((name, alias))
            else:
                names_by_module[module].add(name)

    stdlib: list[str] = []
    third_party: list[str] = []
    for module in sorted(names_by_module.keys() | aliases_by_module.keys()):
        keyed_statements: list[tuple[tuple[int, str, str, str], str]] = []
        plain_names = sorted(names_by_module.get(module, set()), key=lambda member_name: _member_sort_key(name=member_name))
        if plain_names:
            keyed_statements.append(((*_member_sort_key(name=plain_names[0]), ""), _import_statement(module=module, names=plain_names)))
        for name, alias in aliases_by_module.get(module, set()):
            keyed_statements.append(
                ((*_member_sort_key(name=name), alias), _import_statement(module=module, names=[f"{name}{_ALIAS_SEPARATOR}{alias}"]))
            )
        group = stdlib if module.partition(".")[0] in sys.stdlib_module_names else third_party
        group.extend(statement for _, statement in sorted(keyed_statements))

    return "\n\n".join("\n".join(group) for group in (stdlib, third_party) if group)


def _member_sort_key(*, name: str) -> tuple[int, str, str]:
    """The key isort orders imported names by: a constant, then a class, then any other name, each by name, case aside first."""
    if len(name) > 1 and name.isupper():
        member_rank = 0
    elif name[:1].isupper():
        member_rank = 1
    else:
        member_rank = 2
    return member_rank, name.lower(), name


def _import_statement(*, module: str, names: list[str]) -> str:
    """One `from … import …` statement, pre-exploded past `PY_EXPLODE_WIDTH` like its sibling renderers.

    A flat import line is a formatter's business exactly like a flat `Field(...)` call: past the
    consumer's `line-length`, `ruff format` rewrites it into this parenthesized, magic-trailing-comma
    form — which changes the body bytes and makes `codegen check` report the file as hand-edited.
    Emitting the exploded form ourselves makes the artifact a fixed point at any width >= the
    threshold. Ruff wraps a single overlong name the same way, so the rule needs no name-count arm.
    """
    flat = f"from {module} import {', '.join(names)}"
    if len(flat) <= PY_EXPLODE_WIDTH:
        return flat
    rendered = "".join(f"{_PY_INDENT}{name},\n" for name in names)
    return f"from {module} import (\n{rendered})"


def python_module_body(*, header: str, imports: set[str], blocks: list[str]) -> str:
    """Assemble a generated module; a projection with nothing to emit is its header alone.

    The empty artifact needs an explicit canonical form, because the populated one degenerates into
    something no formatter leaves alone: the import block has no class left to use it (`F401`, which
    `ruff check --fix` deletes) and the block separator becomes a trailing blank-line run (which
    `ruff format` collapses). Either rewrite changes the body bytes the stamp hashes, so `codegen
    check` reports the file as hand-edited. A header is inert under both.

    This is reachable without a degenerate crate: `python-structures` skips natives, so an ordinary
    method that declares no concepts of its own leaves that emitter with nothing to write.

    Every module both Python emitters write is assembled here, so this is where it is gated: the assembled module
    goes through `refuse_unexpected_python_module_shape` before it is returned.
    """
    body = header
    if blocks:
        body = f"{header}from __future__ import annotations\n\n{render_import_block(imports)}\n\n\n" + "\n\n\n".join(blocks) + "\n"
    refuse_unexpected_python_module_shape(body)
    return body


def refuse_unexpected_python_module_shape(body: str) -> None:
    """Refuse an emitted Python module of any shape other than the one the Python emitters write.

    They write only imports and plain classes whose body is a docstring followed by annotated fields, plus the
    `model_config` of an opaque concept, and authored text reaches the module only inside string literals and comments.
    A module of any other shape means a text was rendered as code: it is refused here, before it is stamped, written or
    served, because the developer who imports it would run that code. The check is `generated_module_shape_refusal`.

    Raises:
        CodegenEmissionError: When the module does not parse, or holds a statement the emitters never write.
    """
    try:
        module = ast.parse(body)
    except SyntaxError as syntax_error:
        msg = f"The emitted Python module does not parse: {syntax_error}"
        raise CodegenEmissionError(msg) from syntax_error
    refusal = generated_module_shape_refusal(
        module=module,
        module_label="emitted Python module",
        class_attribute_assignments=_CLASS_ATTRIBUTE_ASSIGNMENTS,
    )
    if refusal is not None:
        raise CodegenEmissionError(refusal)


def order_by_base(concepts: list[ResolvedConcept], *, in_module: set[str]) -> list[ResolvedConcept]:
    """Order concepts so an in-module refinement base is defined before its subclass (inheritance is eager)."""
    by_ref = {concept.concept_ref: concept for concept in concepts}
    ordered: list[ResolvedConcept] = []
    seen: set[str] = set()

    def visit(concept: ResolvedConcept) -> None:
        if concept.concept_ref in seen:
            return
        seen.add(concept.concept_ref)
        base_ref = concept.base_ref
        if base_ref is not None and base_ref in in_module and base_ref in by_ref:
            visit(by_ref[base_ref])
        ordered.append(concept)

    for concept in concepts:
        visit(concept)
    return ordered
