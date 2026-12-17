"""python-structures emitter: project a crate's concept set as Pipelex `StuffContent` classes.

The runtime idiom, as source: the class `StructureGenerator` builds from data at load, over the shared resolved layers. Each
non-native concept becomes a `StuffContent` subclass; native *references* map to the runtime content
classes (`TextContent`, ...); a concept that still refines a native inherits that content class, and
a structureless one inherits `TextContent` because that is what the runtime promotes it to (see
`_base_class`). Native concepts themselves are not re-emitted — they already exist in the runtime.

Field annotations use `from __future__ import annotations`, so concept references are plain forward
names resolved from the module namespace (no explicit string quoting, no ordering constraint beyond
class inheritance).

Modern typing throughout — builtin generics (`list` / `dict`) and `X | None` — matching the repo's
Python standards. The emitted bytes are lint-clean on
arrival so a consumer's `ruff` run cannot invalidate the codegen stamp; see `render_import_block`.
"""

from typing import Any, cast

from pipelex.codegen.emitters.naming import python_class_name
from pipelex.codegen.emitters.python_common import (
    PY_EXPLODE_WIDTH,
    PythonModuleNames,
    any_annotation,
    field_line,
    format_default_value,
    literal_annotation,
    order_by_base,
    python_header,
    python_module_body,
)
from pipelex.codegen.emitters.target import EmittedFile
from pipelex.codegen.resolved_concepts import ResolvedConcept, ResolvedLibrary
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.concepts.resolved_fields import ResolvedField, ResolvedType, ResolvedTypeKind
from pipelex.core.qualified_ref import QualifiedRef
from pipelex.tools.misc.python_literals import class_docstring

_FILENAME = "structures.py"


def emit_python_structures(library: ResolvedLibrary) -> list[EmittedFile]:
    """Emit the `structures.py` module: one `StuffContent` subclass per non-native concept."""
    by_ref = library.by_ref()
    emitted = [concept for concept in library.concepts if not concept.is_native]
    in_module = {concept.concept_ref for concept in emitted}
    ordered = order_by_base(emitted, in_module=in_module)

    # Every import is demand-driven — registered by the renderer that writes the name it imports.
    # Seeding the set up front would emit an unused import for the crate shapes that use neither
    # (all-opaque, or every concept refining a native), and `ruff check --fix` deletes those.
    # A name any field or class of the module is named like is imported under an alias (`PythonModuleNames`).
    class_names = {
        python_class_name(domain=concept.domain, code=concept.code, needs_qualification=concept.needs_qualification) for concept in ordered
    }
    names = PythonModuleNames.for_module(concepts=ordered, class_names=class_names)
    blocks = [_render_class(concept, by_ref=by_ref, names=names) for concept in ordered]

    body = python_module_body(header=python_header(target="python-structures"), imports=names.statements, blocks=blocks)
    return [EmittedFile(filename=_FILENAME, content=body)]


def _render_class(concept: ResolvedConcept, *, by_ref: dict[str, ResolvedConcept], names: PythonModuleNames) -> str:
    class_name = python_class_name(domain=concept.domain, code=concept.code, needs_qualification=concept.needs_qualification)
    base = _base_class(concept, by_ref=by_ref, names=names)
    caveat = f"Imprecise: {concept.imprecision_reason}." if concept.structureless and concept.imprecision_reason else None
    docstring = class_docstring(concept.description, extra_line=caveat)
    header = f"class {class_name}({base}):"
    if concept.structureless:
        # Opaque carries no declared field, so without this every field would hit pydantic's default
        # extra="ignore" and be silently stripped on model_validate (B1-1). It stays load-bearing on
        # all three structureless bases, `TextContent` included: there it preserves everything
        # *alongside* `text`. What it cannot do is make the promoted arm accept an object payload with
        # no `text` at all — that field is required, so pass-through holds for the fields around it,
        # not for a payload shaped like something else. The runtime's class for the same declaration is
        # a `TextContent` subclass too and refuses the same payload; see the exception noted in
        # docs/under-the-hood/codegen-projections.md.
        config_dict = names.read(module="pydantic", name="ConfigDict")
        return f'{header}\n{docstring}\n\n    model_config = {config_dict}(extra="allow")'
    if not concept.fields:
        return f"{header}\n{docstring}"
    lines = [_render_field(concept_field, by_ref=by_ref, names=names) for concept_field in concept.fields]
    return f"{header}\n{docstring}\n\n" + "\n".join(lines)


def _base_class(concept: ResolvedConcept, *, by_ref: dict[str, ResolvedConcept], names: PythonModuleNames) -> str:
    if concept.base_ref is None:
        if concept.structureless and concept.opaque_python_class is None:
            # A concept declaring only a description is promoted by the runtime to a refinement of
            # native Text (`ConceptFactory._handle_basic_blueprint` generates it on a `TextContent`
            # base), so the projection has to land on the same content class. `TextContent` and
            # `StructuredContent` are siblings: emitting the latter makes the interpreter's
            # text-vs-object dispatch answer differently for the same authored concept, and the text
            # path's `model_validate({"text": ...})` succeeds on both, so nothing raises.
            # A Python-class-backed concept is the one structureless shape that keeps the root base:
            # its real shape lives in hand-written Python and is genuinely unknown here (B1-1 floor).
            return _native_class(NativeConceptCode.TEXT.concept_ref, names=names)
        return _structured_content(names=names)
    if NativeConceptCode.is_native_concept_ref_or_code(concept_ref_or_code=concept.base_ref):
        return _native_class(concept.base_ref, names=names)
    base = by_ref.get(concept.base_ref)
    if base is not None:
        return python_class_name(domain=base.domain, code=base.code, needs_qualification=base.needs_qualification)
    # Cross-package / unknown base is not resolvable in-crate: fall back to a structurally valid root.
    return _structured_content(names=names)


def _structured_content(*, names: PythonModuleNames) -> str:
    """The runtime root base, registering its import — a concept whose content class is known uses `_native_class` instead."""
    return names.read(module="pipelex.core.stuffs.structured_content", name="StructuredContent")


def _render_field(concept_field: ResolvedField, *, by_ref: dict[str, ResolvedConcept], names: PythonModuleNames) -> str:
    annotation = _annotation(concept_field.resolved_type, by_ref=by_ref, names=names)
    if concept_field.contract_facts:
        return field_line(
            concept_field,
            annotation=_constrained(annotation=annotation, concept_field=concept_field, names=names),
            names=names,
        )
    # Only a field that may hold nothing is nullable: a defaulted field is never `None`, as in the runtime class.
    if concept_field.may_hold_nothing:
        annotation = f"{annotation} | None"
    return field_line(concept_field, annotation=annotation, names=names)


def _constrained(*, annotation: str, concept_field: ResolvedField, names: PythonModuleNames) -> str:
    """The annotation carrying the field's contract facts, which the runtime class enforces and states alike (`ContractFacts`),
    `| None` included when the field may hold nothing.

    A field typed by a concept is marked `carried`, since its facts constrain the value its concept carries. The facts are
    authored values, rendered as literals (`format_default_value`). Flat when the field's head fits `PY_EXPLODE_WIDTH`, as
    `field_line` leaves a flat annotation; otherwise in the exploded form `ruff format` writes, a magic trailing comma
    closing every bracket, so no consumer's line length rewraps it.
    """
    annotated = names.read(module="typing", name="Annotated")
    contract_facts = names.read(module="pipelex.core.concepts.contract_fact_projection", name="ContractFacts")
    facts = {
        format_default_value(key, names=names): format_default_value(value, names=names)
        for key, value in sorted(concept_field.contract_facts.items())
    }
    carried = concept_field.resolved_type.kind.is_concept
    may_hold_nothing = concept_field.may_hold_nothing
    flat_entries = ", ".join(f"{key}: {value}" for key, value in facts.items())
    flat = f"{annotated}[{annotation}, {contract_facts}({{{flat_entries}}}{', carried=True' if carried else ''})]"
    if may_hold_nothing:
        flat = f"{flat} | None"
    if len(flat) <= PY_EXPLODE_WIDTH - len(f"    {concept_field.name}: ") - len(f" = {names.read(module='pydantic', name='Field')}("):
        return flat
    depth = 2 if may_hold_nothing else 1
    lines = [
        f"{annotated}[",
        f"{_indent(depth=depth + 1)}{annotation},",
        f"{_indent(depth=depth + 1)}{contract_facts}(",
        f"{_indent(depth=depth + 2)}{{",
    ]
    for key, value in sorted(concept_field.contract_facts.items()):
        lines.extend(_exploded_entry(key=format_default_value(key, names=names), value=value, depth=depth + 3, names=names))
    lines.append(f"{_indent(depth=depth + 2)}}},")
    if carried:
        lines.append(f"{_indent(depth=depth + 2)}carried=True,")
    lines.extend((f"{_indent(depth=depth + 1)}),", f"{_indent(depth=depth)}]"))
    exploded = "\n".join(lines)
    if not may_hold_nothing:
        return exploded
    return f"(\n{_indent(depth=2)}{exploded}\n{_indent(depth=2)}| None\n{_indent(depth=1)})"


def _indent(*, depth: int) -> str:
    return "    " * depth


def _exploded_entry(*, key: str, value: Any, depth: int, names: PythonModuleNames) -> list[str]:
    """One entry of an exploded facts table: flat, but a list exploded with a magic trailing comma, as `examples` may run long."""
    if isinstance(value, list):
        items = [f"{_indent(depth=depth + 1)}{format_default_value(item, names=names)}," for item in cast("list[Any]", value)]
        return [f"{_indent(depth=depth)}{key}: [", *items, f"{_indent(depth=depth)}],"]
    return [f"{_indent(depth=depth)}{key}: {format_default_value(value, names=names)},"]


def _annotation(resolved_type: ResolvedType, *, by_ref: dict[str, ResolvedConcept], names: PythonModuleNames) -> str:
    match resolved_type.kind:
        case ResolvedTypeKind.TEXT:
            return names.read(module="builtins", name="str")
        case ResolvedTypeKind.NUMBER:
            return names.read(module="builtins", name="float")
        case ResolvedTypeKind.INTEGER:
            return names.read(module="builtins", name="int")
        case ResolvedTypeKind.BOOLEAN:
            return names.read(module="builtins", name="bool")
        case ResolvedTypeKind.DATE:
            return names.read(module="datetime", name="date")
        case ResolvedTypeKind.DATETIME:
            return names.read(module="datetime", name="datetime")
        case ResolvedTypeKind.TIME:
            return names.read(module="datetime", name="time")
        case ResolvedTypeKind.LITERAL:
            return literal_annotation(choices=resolved_type.choices, names=names)
        case ResolvedTypeKind.CONCEPT:
            return _concept_annotation(resolved_type, by_ref=by_ref, names=names)
        case ResolvedTypeKind.LIST:
            item = _annotation(resolved_type.item, by_ref=by_ref, names=names) if resolved_type.item else any_annotation(names=names)
            return f"{names.read(module='builtins', name='list')}[{item}]"
        case ResolvedTypeKind.DICT:
            value = _annotation(resolved_type.value, by_ref=by_ref, names=names) if resolved_type.value else any_annotation(names=names)
            return f"{names.read(module='builtins', name='dict')}[{names.read(module='builtins', name='str')}, {value}]"
        case ResolvedTypeKind.ANY:
            return any_annotation(names=names)


def _concept_annotation(resolved_type: ResolvedType, *, by_ref: dict[str, ResolvedConcept], names: PythonModuleNames) -> str:
    concept_ref = resolved_type.concept_ref
    if concept_ref is None:
        return any_annotation(names=names)
    if resolved_type.is_native:
        return _native_class(concept_ref, names=names)
    concept = by_ref.get(concept_ref)
    if concept is not None:
        return python_class_name(domain=concept.domain, code=concept.code, needs_qualification=concept.needs_qualification)
    return any_annotation(names=names)


def _native_class(concept_ref: str, *, names: PythonModuleNames) -> str:
    native_code = NativeConceptCode(QualifiedRef.parse(concept_ref).local_code)
    structure_class = native_code.structure_class
    if structure_class is None:
        # `Anything` alone has no content class of its own, so it falls back to the runtime root — via
        # the renderer that registers the import, never a bare name the module would not import.
        return _structured_content(names=names)
    return names.read(module=structure_class.__module__, name=structure_class.__name__)
