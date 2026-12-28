"""Normalization pass: authored library crate -> normalized library crate.

Given a merged, key-qualified crate (as produced by `LibraryCrateFactory.make_from_blueprints` over a
loaded, validated library), this pass applies the [Library Crate Format] normalization so the result
is closed, canonical, and explicit:

1. merge — already done upstream (keys are `domain.Code` / `domain.code`);
2. fully qualify every *in-body* reference — pipe `inputs` / `output` concept refs, pipe-step / branch
   / outcome / batch pipe refs, concept `refines`, and structure-field `concept_ref` / `item_concept_ref`.
   Delegated to `qualify_crate` (see `crate_qualification`), which owns the reference-resolution rule
   so it is stated once rather than mirrored per consumer;
3. flatten refinement — a refining concept adopts its **in-crate structured** base's effective
   structure (the `refines` link is dropped once the structure is materialized). A concept whose
   refinement chain bottoms out at a **native** keeps its `refines` link: the native is materialized
   into `concepts` by step 4, so the base is resolvable in-crate, and keeping the link preserves the
   native content class on crate round-trip (`refines: native.Text` reloads as a `TextContent`
   subclass rather than a bare `StructuredContent` that lost `TextContent`'s specialized rendering);
4. expand natives — every referenced native is materialized into `concepts` as a `native.<Code>` entry
   (see `native_expansion`), transitively, and the crate is stamped with `mthds_version`;
5. materialize string-described concepts — a `Foo = "text"` shorthand becomes a description-only
   `ConceptBlueprint`; string structure fields become explicit `text` fields.

Deferred normalization steps (the spec's [Library Crate Format] "Normalization Pass" lists these; they
are not yet applied here, mirroring the spec's own "Specification Status" callout):

- materialize defaults and multiplicity (spec step 5): multiplicity markers already present on a ref are
  preserved by the qualification pass, but a bare singular ref is not rewritten to an explicit form,
  and default values are not yet materialized;
- cross-package (`alias->…`) references: the referenced dependency content is not folded into this crate
  yet, so those refs are left intact rather than rewritten to a canonical ref that would dangle. A
  single-package multi-bundle closure normalizes to a fully self-contained crate.

[Library Crate Format]: mthds/docs/spec/library-crate.md
"""

from typing import NamedTuple

from mthds.protocol.problem.registry import CoreCode, MethodCycleKind

from pipelex.codegen.native_expansion import collect_native_refs_from_structure, materialize_native_concept
from pipelex.core.concepts.concept_blueprint import ConceptBlueprint
from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint
from pipelex.core.concepts.helpers import normalize_structure_blueprint
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.pipes.variable_multiplicity import parse_concept_with_multiplicity
from pipelex.core.qualified_ref import QualifiedRef
from pipelex.language.intent_hints import merge_hints
from pipelex.libraries.crate_qualification import qualify_crate
from pipelex.libraries.exceptions import CrateNormalizationError
from pipelex.libraries.library_crate import LibraryCrate
from pipelex.mthds_parsing.pipelex_bundle_blueprint import PipeBlueprintUnion
from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work, is_work_policy_askable
from pipelex.tools.misc.json_size import NO_JSON, JsonSize, json_size_of

_ConceptEntry = ConceptBlueprint | str


class _InheritedCopies:
    """What the pass has copied so far to the concepts of a crate from the concepts they refine, stated to the work policy.

    A refining concept holds its base's whole structure and hints once normalized, so a base's texts are written out once
    for each concept refining it, however short the crate's own text is.
    """

    def __init__(self) -> None:
        self._size = NO_JSON
        # By identity: every concept refining one base shares the base's structure, which the resolutions hold.
        self._structure_sizes: dict[int, JsonSize] = {}

    def before_structure(self, *, structure: dict[str, ConceptStructureBlueprint]) -> None:
        """Say that a concept is about to inherit this structure.

        Raises:
            WorkRefusedError: The work policy refuses what the crate's concepts inherit in all, this structure included.
        """
        if not is_work_policy_askable():
            return
        size = self._structure_sizes.get(id(structure))
        if size is None:
            size = json_size_of(value={name: field.model_dump(mode="json", exclude_none=True) for name, field in structure.items()})
            self._structure_sizes[id(structure)] = size
        self._ask(size=size)

    def before_hints(self, *, hints: dict[str, str]) -> None:
        """Say that a concept is about to inherit these hints.

        Raises:
            WorkRefusedError: The work policy refuses what the crate's concepts inherit in all, these hints included.
        """
        if is_work_policy_askable():
            self._ask(size=json_size_of(value=hints))

    def _ask(self, *, size: JsonSize) -> None:
        self._size = self._size.plus(other=size)
        check_work(
            place=WorkPlace.CRATE_NORMALIZATION,
            amounts={WorkMeasure.ITEMS: self._size.values, WorkMeasure.CHARACTERS: self._size.characters},
        )


class _RefinementResolution(NamedTuple):
    is_native_backed: bool
    effective_structure: dict[str, ConceptStructureBlueprint] | None
    effective_unit: str | None = None
    """The resolved ref's OWN effective unit — its authored `unit`, else the nearest base's (spec: library-crate.md step 3).
    Position-specific like `effective_hints`."""
    effective_file_formats: list[str] | None = None
    """The resolved ref's OWN effective file formats — its authored list, else the nearest base's, whole (spec:
    library-crate.md step 3). Position-specific like `effective_hints`."""
    effective_hints: dict[str, str] | None = None
    """The resolved ref's OWN effective hints — its authored hints merged over its bases', nearer
    winning (spec: intent-hints.md, Precedence and Inheritance). Position-specific: a cached
    mid-chain resolution carries the hints of ITS position, unlike `effective_structure`, which
    every ref above the structure-carrying base legitimately shares."""


def normalize_crate(crate: LibraryCrate, *, mthds_version: str) -> LibraryCrate:
    """Produce a normalized library crate from a merged, key-qualified crate.

    The input crate must already be assembled and key-qualified (e.g. from
    `LibraryCrateFactory.make_from_blueprints` over a validated library, per D6). The output carries
    the normalized `fingerprint` (D2 scope) and the `mthds_version` stamp; `qualify_crate` returns
    content only, so the envelope is assembled here.

    Qualification runs as one complete phase up front, over concepts *and* pipes, rather than
    interleaved with the steps below. So a crate carrying two independent defects — say a refinement
    cycle *and* an unqualified crate key — reports the key first, where the interleaved version could
    report the cycle. Both are `CrateNormalizationError` and the crate is invalid either way; which
    defect is named first is not a contract.

    The pass qualifies but does not resolve, so a normalized crate is closed over its pipe refs only
    because the library it came from validated first. Feed this an unvalidated crate whose pipe
    references a sibling domain by bare code and you get a crate naming a pipe that does not exist —
    which is the point: that ref was never resolvable by the rule, and validation is where it is
    reported.

    Raises:
        CrateNormalizationError: A crate key is not qualified, or concepts refine one another in a cycle.
        WorkRefusedError: The work policy refuses what the concepts inherit in all.
    """
    qualified = qualify_crate(crate)

    concepts: dict[str, _ConceptEntry] = {
        concept_ref: _normalize_concept(value, source=crate.source_map.get(concept_ref)) for concept_ref, value in qualified.concepts.items()
    }
    _flatten_refinement(concepts)

    pipes = qualified.pipes

    _expand_natives(concepts=concepts, pipes=pipes)

    fingerprint = LibraryCrate.compute_normalized_fingerprint(concepts=concepts, pipes=pipes, domains=crate.domains)
    return LibraryCrate(
        mthds_version=mthds_version,
        concepts=concepts,
        pipes=pipes,
        domains=crate.domains,
        source_map=crate.source_map,
        elaboration_metadata=crate.elaboration_metadata,
        fingerprint=fingerprint,
    )


# --------------------------------------------------------------------------------------------------
# Concepts
# --------------------------------------------------------------------------------------------------


def _normalize_concept(value: _ConceptEntry, *, source: str | None) -> _ConceptEntry:
    """Materialize the authoring shorthands. In-body refs are already qualified by `qualify_crate`."""
    # String-described concept -> explicit description-only ConceptBlueprint (structureless).
    if isinstance(value, str):
        return ConceptBlueprint(source=source, description=value)

    if not isinstance(value.structure, dict):
        return value
    # String structure fields -> explicit `text` fields.
    return value.model_copy(update={"structure": normalize_structure_blueprint(value.structure)})


def _flatten_refinement(concepts: dict[str, _ConceptEntry]) -> None:
    """Materialize each refining concept's effective structure in place, dropping the `refines` link
    once a non-empty structure is materialized. Two kinds of base keep their `refines` link untouched:

    - a **native-backed** base (the refinement chain bottoms out at a native): the native is
      materialized into `concepts` by native expansion, so the base is resolvable in-crate; keeping
      the link is what preserves the native content class on round-trip (B1-2) — flattening would drop
      `refines: native.Text` and reload the concept as a bare `StructuredContent`, silently losing
      `TextContent`'s specialized rendering;
    - a structureless or cross-package base (nothing to materialize / not resolvable in-crate).
    """
    resolution_cache: dict[str, _RefinementResolution] = {}
    copies = _InheritedCopies()
    for concept_ref, value in list(concepts.items()):
        if not isinstance(value, ConceptBlueprint) or not value.refines or isinstance(value.structure, dict):
            continue
        # The concept's own resolution, so its hints, unit and file formats are what it declares over what it inherits.
        resolution = _resolve_refinement(concept_ref, concepts=concepts, cache=resolution_cache, copies=copies)
        updates: dict[str, object] = {}
        # Effective hints are assembled here, where the chain is walked and nowhere later — on the
        # flattened and the refines-keeping arm alike, so a consumer reads a concept's hints without
        # walking anything (spec: library-crate.md step 3). An empty merge leaves no member.
        if resolution.effective_hints != value.hints:
            updates["hints"] = resolution.effective_hints
        # The effective unit is assembled in the same walk, the nearest declaration winning.
        if resolution.effective_unit != value.unit:
            updates["unit"] = resolution.effective_unit
        # And the effective file formats, the nearest declared list winning whole.
        if resolution.effective_file_formats != value.file_formats:
            updates["file_formats"] = resolution.effective_file_formats
        if not resolution.is_native_backed and resolution.effective_structure:
            copies.before_structure(structure=resolution.effective_structure)
            updates["refines"] = None
            updates["structure"] = dict(resolution.effective_structure)
        if updates:
            concepts[concept_ref] = value.model_copy(update=updates)


def _resolve_refinement(
    concept_ref: str,
    *,
    concepts: dict[str, _ConceptEntry],
    cache: dict[str, _RefinementResolution],
    copies: _InheritedCopies,
) -> _RefinementResolution:
    """Resolve native ancestry and effective structure iteratively, caching each visited ref once."""
    if concept_ref in cache:
        return cache[concept_ref]

    path: list[str] = []
    path_index_by_ref: dict[str, int] = {}
    current_ref = concept_ref
    resolution: _RefinementResolution
    while current_ref not in cache:
        if current_ref in path_index_by_ref:
            cycle = path[path_index_by_ref[current_ref] :]
            first_ref = min(cycle)
            first_index = cycle.index(first_ref)
            ordered_cycle = cycle[first_index:] + cycle[:first_index] + [first_ref]
            msg = f"Refinement cycle detected: {' -> '.join(ordered_cycle)}"
            raise CrateNormalizationError(msg).with_error_code(CoreCode.METHOD_CYCLE).with_params(kind=MethodCycleKind.REFINES, cycle=ordered_cycle)

        path_index_by_ref[current_ref] = len(path)
        path.append(current_ref)

        if NativeConceptCode.is_native_concept_ref_or_code(concept_ref_or_code=current_ref):
            native_ref = NativeConceptCode.get_validated_native_concept_ref(concept_ref_or_code=current_ref)
            resolution = _RefinementResolution(is_native_backed=True, effective_structure=_native_effective_structure(native_ref))
            break

        value = concepts.get(current_ref)
        if not isinstance(value, ConceptBlueprint):
            # Cross-package or unknown base: not resolvable in-crate.
            resolution = _RefinementResolution(is_native_backed=False, effective_structure=None)
            break
        if isinstance(value.structure, dict):
            effective_structure = {field_name: field for field_name, field in value.structure.items() if isinstance(field, ConceptStructureBlueprint)}
            resolution = _RefinementResolution(is_native_backed=False, effective_structure=effective_structure)
            break
        if value.refines:
            current_ref = value.refines
            continue
        resolution = _RefinementResolution(is_native_backed=False, effective_structure=None)
        break
    else:
        resolution = cache[current_ref]

    # Write back one entry per visited ref. `effective_structure` is genuinely shared (every ref
    # above the structure-carrying base has that same effective structure), but hints accumulate:
    # each position's entry merges its own authored hints over everything below it, nearer winning.
    accumulated_hints = resolution.effective_hints
    accumulated_unit = resolution.effective_unit
    accumulated_file_formats = resolution.effective_file_formats
    for visited_ref in reversed(path):
        visited_value = concepts.get(visited_ref)
        own_hints = visited_value.hints if isinstance(visited_value, ConceptBlueprint) else None
        own_unit = visited_value.unit if isinstance(visited_value, ConceptBlueprint) else None
        if accumulated_hints:
            copies.before_hints(hints=accumulated_hints)
        accumulated_hints = merge_hints([accumulated_hints, own_hints])
        accumulated_unit = own_unit or accumulated_unit
        own_file_formats = visited_value.file_formats if isinstance(visited_value, ConceptBlueprint) else None
        if own_file_formats is not None:
            accumulated_file_formats = own_file_formats
        cache[visited_ref] = resolution._replace(
            effective_hints=accumulated_hints, effective_unit=accumulated_unit, effective_file_formats=accumulated_file_formats
        )
    return cache[concept_ref]


def _native_effective_structure(native_ref: str) -> dict[str, ConceptStructureBlueprint] | None:
    native_code = NativeConceptCode(QualifiedRef.parse(native_ref).local_code)
    materialized = materialize_native_concept(native_code)
    if not isinstance(materialized.structure, dict):
        return None
    return {field_name: field for field_name, field in materialized.structure.items() if isinstance(field, ConceptStructureBlueprint)}


# --------------------------------------------------------------------------------------------------
# Native expansion
# --------------------------------------------------------------------------------------------------


def _expand_natives(*, concepts: dict[str, _ConceptEntry], pipes: dict[str, PipeBlueprintUnion]) -> None:
    referenced = _collect_referenced_natives(concepts=concepts, pipes=pipes)
    materialized: dict[str, ConceptBlueprint] = {}
    worklist = list(referenced)
    while worklist:
        native_ref = worklist.pop()
        if native_ref in materialized:
            continue
        native_code = NativeConceptCode(QualifiedRef.parse(native_ref).local_code)
        blueprint = materialize_native_concept(native_code)
        materialized[native_ref] = blueprint
        if isinstance(blueprint.structure, dict):
            structure = {field_name: field for field_name, field in blueprint.structure.items() if isinstance(field, ConceptStructureBlueprint)}
            worklist.extend(ref for ref in collect_native_refs_from_structure(structure) if ref not in materialized)
    concepts.update(materialized)


def _collect_referenced_natives(*, concepts: dict[str, _ConceptEntry], pipes: dict[str, PipeBlueprintUnion]) -> set[str]:
    referenced: set[str] = set()
    for value in concepts.values():
        if not isinstance(value, ConceptBlueprint):
            continue
        if value.refines:
            _add_native_ref(referenced=referenced, concept_ref_or_code=value.refines)
        if isinstance(value.structure, dict):
            for field in value.structure.values():
                if isinstance(field, ConceptStructureBlueprint):
                    _add_native_ref(referenced=referenced, concept_ref_or_code=field.concept_ref)
                    _add_native_ref(referenced=referenced, concept_ref_or_code=field.item_concept_ref)
    for blueprint in pipes.values():
        for io_ref in [*(blueprint.inputs_concept_specs or {}).values(), blueprint.output]:
            _add_native_ref(referenced=referenced, concept_ref_or_code=_io_ref_concept(io_ref))
    return referenced


def _io_ref_concept(io_ref: str) -> str | None:
    if not io_ref or QualifiedRef.has_cross_package_prefix(io_ref):
        return None
    return parse_concept_with_multiplicity(io_ref).concept_ref_or_code


def _add_native_ref(*, referenced: set[str], concept_ref_or_code: str | None) -> None:
    if concept_ref_or_code and NativeConceptCode.is_native_concept_ref_or_code(concept_ref_or_code=concept_ref_or_code):
        referenced.add(NativeConceptCode.get_validated_native_concept_ref(concept_ref_or_code=concept_ref_or_code))
