"""The static check of a `PipeFunc`'s function: its form, proven from the module's syntax tree without running Python.

The function a `function_name` names must be a top-level `def` or `async def` of its module, bound there once, and
decorated with the `@pipe_func()` marker, directly or through an import alias of it or of its module. Anything the
syntax tree cannot decide is refused rather than guessed at: a re-export (`from .impl import compute_totals`), an
assignment (`compute_totals = build()`), a class, a definition under an `if`, a `try` or a loop, and a name bound twice.
This is the strict form of `wip/extra-files/design.md`'s D10: validation proves it from the source alone, and the
calling convention, which needs the annotations resolved, is checked once the module is imported
(`pipe_func_signature`).
"""

import ast
import hashlib
import sys
from collections.abc import Mapping
from enum import StrEnum
from typing import NamedTuple

from pipelex.pipe_operators.func.function_name import FUNCTION_NAMES_MIGRATION_COMMAND
from pipelex.system.registries.func_registry import PIPE_FUNC_MARKER_MODULE, PIPE_FUNC_MARKER_NAME
from pipelex.tools.misc.byte_budget_cache import ByteBudgetCache

_MARKER_PARENT_MODULE, _, _MARKER_MODULE_LEAF = PIPE_FUNC_MARKER_MODULE.rpartition(".")
_MARKER_SPELLING = f"@{PIPE_FUNC_MARKER_NAME}()"
_COMPOUND_STATEMENTS = (ast.If, ast.Try, ast.TryStar, ast.With, ast.AsyncWith, ast.For, ast.AsyncFor, ast.While, ast.Match)


class MarkerFault(StrEnum):
    """Why a function's decorators are refused."""

    MARKER_ARGUMENTS = "marker_arguments"
    MARKER_NOT_CALLED = "marker_not_called"
    NO_MARKER = "no_marker"


class ModuleIndex(NamedTuple):
    """What a module's top level binds, by name, which answers for any function of the module without reading it again."""

    #: How each name is first bound by a statement other than a function definition, described for a message.
    other_binding_kinds: Mapping[str, str]
    #: The names a single top-level function definition binds, each with why its decorators are refused, None when they are not.
    marker_faults: Mapping[str, MarkerFault | None]
    #: The names several top-level function definitions bind.
    names_defined_twice: frozenset[str]


# About what a name of an index takes beside its characters: its entry in the index's dictionaries.
_INDEXED_NAME_BYTES = 100

# The modules read lately, by a digest of their label and source: the steps calling functions of one module, and every
# validation of a method loaded again, read the same source, which is parsed and walked once, however many steps call its
# functions. An entry weighs its index, and holds nothing of the source.
_MODULE_INDEXES: ByteBudgetCache[bytes, ModuleIndex | str] = ByteBudgetCache(
    budget_bytes=16 * 1024 * 1024, entry_bytes=4 * 1024 * 1024, max_entries=64
)


def _parsed_module(*, source: str, module_label: str) -> ast.Module | str:
    """The module's syntax tree, or the message refusing a source that does not parse."""
    try:
        return ast.parse(source, filename=module_label)
    except SyntaxError as exc:
        return f"The module {module_label} does not parse as Python: {exc.msg} (line {exc.lineno})."
    except ValueError as exc:
        # Python 3.11 refuses a source holding a NUL byte with a ValueError where later versions raise a SyntaxError.
        return f"The module {module_label} does not parse as Python: {exc}."
    except (RecursionError, MemoryError):
        return f"The module {module_label} does not parse as Python: it nests too deeply."


def module_index_of(*, source: str, module_label: str) -> ModuleIndex | str:
    """The index of the module's top level, or the message refusing a source that does not parse."""
    module_key = _module_key(source=source, module_label=module_label)
    module_index = _MODULE_INDEXES.get(key=module_key)
    if module_index is None:
        module_index = _read_module_index(source=source, module_label=module_label)
        _MODULE_INDEXES.keep(key=module_key, value=module_index, weight=_index_weight(module_index=module_index))
    return module_index


def _module_key(*, source: str, module_label: str) -> bytes:
    digest = hashlib.sha256()
    for text in (module_label, source):
        encoded_text = text.encode("utf-8", "surrogatepass")
        digest.update(len(encoded_text).to_bytes(8, "big"))
        digest.update(encoded_text)
    return digest.digest()


def _index_weight(*, module_index: ModuleIndex | str) -> int:
    """About how many bytes an index takes in memory."""
    if isinstance(module_index, str):
        return sys.getsizeof(module_index)
    return sum(sys.getsizeof(name) + _INDEXED_NAME_BYTES for names in module_index for name in names)


def _read_module_index(*, source: str, module_label: str) -> ModuleIndex | str:
    module = _parsed_module(source=source, module_label=module_label)
    if isinstance(module, str):
        return module
    other_binding_kinds: dict[str, str] = {}
    definitions: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    names_defined_twice: set[str] = set()
    for statement in module.body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if statement.name in definitions:
                names_defined_twice.add(statement.name)
            definitions[statement.name] = statement
            continue
        binding_kind = _other_binding_kind(statement=statement)
        for bound_name in _names_bound_by(node=statement):
            other_binding_kinds.setdefault(bound_name, binding_kind)
    marker_refs = marker_references(module=module)
    return ModuleIndex(
        other_binding_kinds=other_binding_kinds,
        marker_faults={
            name: _marker_fault(definition=definition, marker_refs=marker_refs)
            for name, definition in definitions.items()
            if name not in names_defined_twice
        },
        names_defined_twice=frozenset(names_defined_twice),
    )


def pipe_func_definition_violation(*, source: str, function: str, module_label: str) -> str | None:
    """Why the module's source does not define `function` as a `PipeFunc` may call it, or None when it does.

    Args:
        source: The module's source text.
        function: The name of the function in the module, the last segment of the `function_name`.
        module_label: How the messages name the module, such as its tree path.

    Returns:
        None when the form is proven, else a refusal message naming the module and the function.
    """
    return function_violation(module_index=module_index_of(source=source, module_label=module_label), function=function, module_label=module_label)


def function_violation(*, module_index: ModuleIndex | str, function: str, module_label: str) -> str | None:
    """Why the module of an index does not define `function` as a `PipeFunc` may call it, or None when it does.

    Args:
        module_index: What `module_index_of` made of the module's source, the message refusing it included.
        function: The name of the function in the module, the last segment of the `function_name`.
        module_label: How the messages name the module, as the index was made with.
    """
    if isinstance(module_index, str):
        return module_index

    other_binding = module_index.other_binding_kinds.get(function)
    if other_binding is not None:
        return (
            f"The module {module_label} binds '{function}' through {other_binding}, which validation cannot prove to be a function "
            f"carrying {_MARKER_SPELLING}: define it as a top-level def or async def of {module_label} itself."
        )
    if function in module_index.names_defined_twice:
        return f"The module {module_label} defines '{function}' more than once at top level, so which one runs depends on the order: keep one."
    if function not in module_index.marker_faults:
        return (
            f"The module {module_label} defines no top-level function '{function}': the function must be a def or async def at the top of the module."
        )
    marker_fault = module_index.marker_faults[function]
    if marker_fault is None:
        return None
    match marker_fault:
        case MarkerFault.MARKER_ARGUMENTS:
            return (
                f"The function '{function}' of {module_label} passes arguments to {_MARKER_SPELLING}, which takes none: the import path "
                "in function_name is the function's only name, so the registration name the marker once took is gone. "
                f"Run `{FUNCTION_NAMES_MIGRATION_COMMAND} <method folder>` to rewrite the method."
            )
        case MarkerFault.MARKER_NOT_CALLED:
            return f"The function '{function}' of {module_label} is decorated with the marker without parentheses: write {_MARKER_SPELLING}."
        case MarkerFault.NO_MARKER:
            return (
                f"The function '{function}' of {module_label} is not decorated with {_MARKER_SPELLING}, imported from {PIPE_FUNC_MARKER_MODULE}: "
                "only a function carrying the marker can be called from a PipeFunc step."
            )


def _other_binding_kind(*, statement: ast.stmt) -> str:
    """How a top-level statement other than a function definition binds its names, described for a message."""
    if isinstance(statement, ast.ClassDef):
        return "a class definition"
    if isinstance(statement, (ast.Import, ast.ImportFrom)):
        return "an import, which re-exports a function defined elsewhere"
    if isinstance(statement, _COMPOUND_STATEMENTS):
        return "a definition under a condition, a loop or a context manager"
    return "an assignment"


def _names_bound_by(*, node: ast.AST) -> set[str]:
    """The names `node` binds in the module's scope, at any depth short of a nested function or class body."""
    bound_names: set[str] = set()
    pending: list[ast.AST] = [node]
    while pending:
        current = pending.pop()
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound_names.add(current.name)
            continue
        if isinstance(current, ast.Lambda):
            continue
        if isinstance(current, ast.Name) and isinstance(current.ctx, (ast.Store, ast.Del)):
            bound_names.add(current.id)
        elif isinstance(current, (ast.Import, ast.ImportFrom)):
            bound_names.update(alias.asname or alias.name.partition(".")[0] for alias in current.names)
        elif isinstance(current, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and current.name is not None:
            bound_names.add(current.name)
        pending.extend(ast.iter_child_nodes(current))
    return bound_names


def marker_references(*, module: ast.Module) -> frozenset[str]:
    """The dotted spellings under which the module's top-level imports make the marker reachable."""
    references: set[str] = set()
    for statement in module.body:
        if isinstance(statement, ast.ImportFrom) and statement.level == 0:
            for alias in statement.names:
                if statement.module == PIPE_FUNC_MARKER_MODULE and alias.name == PIPE_FUNC_MARKER_NAME:
                    references.add(alias.asname or alias.name)
                elif statement.module == _MARKER_PARENT_MODULE and alias.name == _MARKER_MODULE_LEAF:
                    references.add(f"{alias.asname or alias.name}.{PIPE_FUNC_MARKER_NAME}")
        elif isinstance(statement, ast.Import):
            for alias in statement.names:
                if alias.name != PIPE_FUNC_MARKER_MODULE:
                    continue
                spelled_module = alias.asname or PIPE_FUNC_MARKER_MODULE
                references.add(f"{spelled_module}.{PIPE_FUNC_MARKER_NAME}")
    return frozenset(references)


def _dotted_name(*, expression: ast.expr) -> str | None:
    """The dotted spelling of a name or attribute chain, such as `registries.func_registry.pipe_func`, else None."""
    attributes: list[str] = []
    while isinstance(expression, ast.Attribute):
        attributes.append(expression.attr)
        expression = expression.value
    if not isinstance(expression, ast.Name):
        return None
    return ".".join([expression.id, *reversed(attributes)])


def marker_call(*, definition: ast.FunctionDef | ast.AsyncFunctionDef, marker_refs: frozenset[str]) -> ast.Call | None:
    """The decorator of a function that calls the marker, such as `@pipe_func()` or `@pipe_func(name="x")`, else None."""
    for decorator in definition.decorator_list:
        if isinstance(decorator, ast.Call) and _dotted_name(expression=decorator.func) in marker_refs:
            return decorator
    return None


def _marker_fault(*, definition: ast.FunctionDef | ast.AsyncFunctionDef, marker_refs: frozenset[str]) -> MarkerFault | None:
    """Why the function's decorators do not include the marker as `@pipe_func()`, or None when they do."""
    for decorator in definition.decorator_list:
        if isinstance(decorator, ast.Call) and _dotted_name(expression=decorator.func) in marker_refs:
            return MarkerFault.MARKER_ARGUMENTS if decorator.args or decorator.keywords else None
        if _dotted_name(expression=decorator) in marker_refs:
            return MarkerFault.MARKER_NOT_CALLED
    return MarkerFault.NO_MARKER
