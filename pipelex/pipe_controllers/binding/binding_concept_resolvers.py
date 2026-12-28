"""The two ways the binding walk reads a concept: from a loaded library, or from a bundle's own blueprints.

Both answer the one question the walk asks, `resolve_walkable_concept`, with the same `WalkableConcept`:

- `LibraryConceptWalkResolver` reads the concepts of a loaded library, which is what a sequence validates and
  runs against. A concept declaring a structure is walked through the fields its blueprint declares, kept on
  the runtime concept as `declared_structure`; a refinement through the structure it inherits; a native
  through its pinned definition; a concept declared with a description alone not at all, however it was
  written. A concept whose structure exists only as a Python class is walked through the class's fields, a
  field typed by a content class mapping to the concept registered for that class when exactly one concept
  is, and to nothing otherwise, which the walk refuses. A dependency package's concepts are held only under
  their aliased keys (`alias->domain.Code`), so the walk reads a dependency's concept, and every concept its
  fields and its `refines` name, under that package's alias: a host concept of the same spelling never
  supplies its structure.
- `BlueprintConceptWalkResolver` reads the concept blueprints of one bundle, before any library is loaded,
  which is what the fix planner needs to decide whether deleting a redundant dotted input is safe. What the
  bundle does not declare, it does not know, and the walk refuses it. The planner asks whether a template's
  read holds, so it walks a single-field native through its pinned field, where a binding stops.
"""

import datetime
import types
from collections.abc import Mapping
from typing import Any, Literal, NamedTuple, Union, cast, get_args, get_origin

from pydantic.fields import FieldInfo
from typing_extensions import override

from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.concept_blueprint import ConceptBlueprint, ConceptStructureBlueprintType
from pipelex.core.concepts.concept_provider_abstract import ConceptProviderAbstract
from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint, ConceptStructureBlueprintFieldType
from pipelex.core.concepts.exceptions import ConceptStructureClassNotFoundError
from pipelex.core.concepts.helpers import normalize_structure_blueprint
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.concepts.native.pinned_blueprints import make_pinned_native_value_blueprint
from pipelex.core.domains.domain import SpecialDomain
from pipelex.core.qualified_ref import QualifiedRef
from pipelex.core.stuffs.non_null_any import class_field_may_hold_nothing
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.libraries.concept.concept_library_abstract import ConceptLibraryAbstract
from pipelex.libraries.concept.exceptions import ConceptLibraryError
from pipelex.pipe_controllers.binding.binding_derivation import (
    BindingValueKind,
    ClassBackedConcepts,
    ClassConceptMatch,
    ClassWalk,
    ConceptShape,
    ConceptWalkResolver,
    WalkableConcept,
    WalkableField,
)

_SINGLE_FIELD_NATIVE_REASON = "holds its value in a single field"
_DESCRIBED_ONLY_REASON = "is declared with neither a structure nor refines"


def qualify_concept_ref(*, concept_ref: str, domain_code: str, package_alias: str | None = None) -> str:
    """A concept ref as a structure field or a `refines` writes it, made domain-qualified in the declaring domain.

    When the declaring concept belongs to a dependency package, `package_alias` is that package's alias, and a ref to
    one of its concepts is keyed under it (`alias->domain.Code`), the only key the library holds a dependency's concept
    under. A native ref, and a ref that already names its package, are left as they are.
    """
    if QualifiedRef.has_cross_package_prefix(concept_ref):
        return concept_ref
    if NativeConceptCode.is_native_concept_ref_or_code(concept_ref_or_code=concept_ref):
        return f"{SpecialDomain.NATIVE}.{concept_ref.rsplit('.', maxsplit=1)[-1]}"
    domain_qualified_ref = concept_ref if "." in concept_ref else f"{domain_code}.{concept_ref}"
    if package_alias is None:
        return domain_qualified_ref
    return f"{package_alias}->{domain_qualified_ref}"


def library_concept_key(*, concept_library: ConceptProviderAbstract, concept: Concept) -> str:
    """The key under which a library holds this very concept: its ref for a host or native concept, `alias->domain.Code` for a dependency's.

    A dependency package's concept reports the plain `domain.Code` its package declares, while the library holds it only
    under its aliased key, beside any host concept spelled the same. The walk must start from that key to read the
    package's own definitions. The concept is matched by identity, since pipes are built with the very concept objects
    the library holds, then by equality; failing both, a spelling held under one key alone is that key, and the
    concept's own ref is the answer otherwise.
    """
    candidate_keys = concept_library.list_concept_keys_for_ref(concept_ref=concept.concept_ref)
    candidate_concepts = {candidate_key: concept_library.get_required_concept(concept_ref=candidate_key) for candidate_key in candidate_keys}
    for candidate_key, candidate_concept in candidate_concepts.items():
        if candidate_concept is concept:
            return candidate_key
    equal_keys = [candidate_key for candidate_key, candidate_concept in candidate_concepts.items() if candidate_concept == concept]
    if len(equal_keys) == 1:
        return equal_keys[0]
    if len(candidate_keys) == 1:
        return candidate_keys[0]
    return concept.concept_ref


def _package_alias_of(*, concept_key: str) -> str | None:
    """The alias of the dependency package a library key holds a concept under, `None` for a host or native concept."""
    if not QualifiedRef.has_cross_package_prefix(concept_key):
        return None
    package_alias, _ = QualifiedRef.split_cross_package_ref(concept_key)
    return package_alias


def walkable_native_concept(*, native_code: NativeConceptCode, walks_single_field: bool = False) -> WalkableConcept:
    """A native concept as the walk sees it, read off its pinned definition, never off its content class.

    A native whose pinned definition is a single field holding the value itself (`Text`, `Number`, `Time`, `JSON`) is a
    leaf to a binding, which refuses to walk into it. A template reads that field all the same (`$note.text`), so a check
    asking whether a template's read holds passes `walks_single_field` to walk it through its pinned field. The fields
    carrying a stored value (`url` and the three describing it) are no part of the value, so the walk never sees them:
    `Text` holds its value in `text` alone, stored or not.
    """
    pinned_blueprint = make_pinned_native_value_blueprint(native_code)
    if not isinstance(pinned_blueprint.structure, dict):
        return WalkableConcept(concept_ref=native_code.concept_ref, shape=ConceptShape.NO_STRUCTURE, shape_reason="is structureless by definition")
    if len(pinned_blueprint.structure) == 1 and not walks_single_field:
        return WalkableConcept(concept_ref=native_code.concept_ref, shape=ConceptShape.VALUE, shape_reason=_SINGLE_FIELD_NATIVE_REASON)
    return WalkableConcept(
        concept_ref=native_code.concept_ref,
        shape=ConceptShape.STRUCTURE,
        fields=walkable_fields_from_structure(structure=pinned_blueprint.structure, domain_code=SpecialDomain.NATIVE),
    )


def _scalar_value_kind(*, field_type: ConceptStructureBlueprintFieldType) -> BindingValueKind | None:
    """The value kind of a plain field type, or `None` for the types that are not plain values (`concept`, `list`)."""
    match field_type:
        case ConceptStructureBlueprintFieldType.TEXT:
            return BindingValueKind.TEXT
        case ConceptStructureBlueprintFieldType.NUMBER | ConceptStructureBlueprintFieldType.INTEGER:
            return BindingValueKind.NUMBER
        case ConceptStructureBlueprintFieldType.BOOLEAN:
            return BindingValueKind.YES_NO
        case ConceptStructureBlueprintFieldType.DATE:
            return BindingValueKind.DATE
        case ConceptStructureBlueprintFieldType.DATETIME:
            return BindingValueKind.DATETIME
        case ConceptStructureBlueprintFieldType.TIME:
            return BindingValueKind.TIME
        case ConceptStructureBlueprintFieldType.DICT:
            return BindingValueKind.JSON
        case ConceptStructureBlueprintFieldType.CONCEPT | ConceptStructureBlueprintFieldType.LIST:
            return None


def _walkable_field_from_blueprint(
    *, name: str, field_blueprint: ConceptStructureBlueprint, domain_code: str, package_alias: str | None
) -> WalkableField:
    # The standard's rule: a declared field may hold nothing when it is not `required` and has no `default_value`. The
    # structure generator follows the same rule, so a required or defaulted field is generated as a value that cannot
    # be `None`.
    may_hold_nothing = field_blueprint.may_hold_nothing
    if field_blueprint.type is None:
        # A field declared by its `choices` alone holds one of them, a text.
        return WalkableField(name=name, value_kind=BindingValueKind.TEXT, may_hold_nothing=may_hold_nothing)
    match field_blueprint.type:
        case ConceptStructureBlueprintFieldType.CONCEPT:
            concept_ref = (
                qualify_concept_ref(concept_ref=field_blueprint.concept_ref, domain_code=domain_code, package_alias=package_alias)
                if field_blueprint.concept_ref
                else None
            )
            return WalkableField(name=name, value_kind=BindingValueKind.CONCEPT, concept_ref=concept_ref, may_hold_nothing=may_hold_nothing)
        case ConceptStructureBlueprintFieldType.LIST:
            return _walkable_list_field(
                name=name, field_blueprint=field_blueprint, domain_code=domain_code, package_alias=package_alias, may_hold_nothing=may_hold_nothing
            )
        case (
            ConceptStructureBlueprintFieldType.TEXT
            | ConceptStructureBlueprintFieldType.NUMBER
            | ConceptStructureBlueprintFieldType.INTEGER
            | ConceptStructureBlueprintFieldType.BOOLEAN
            | ConceptStructureBlueprintFieldType.DATE
            | ConceptStructureBlueprintFieldType.DATETIME
            | ConceptStructureBlueprintFieldType.TIME
            | ConceptStructureBlueprintFieldType.DICT
        ):
            value_kind = _scalar_value_kind(field_type=field_blueprint.type) or BindingValueKind.UNDERIVABLE
            return WalkableField(name=name, value_kind=value_kind, may_hold_nothing=may_hold_nothing)


def _walkable_list_field(
    *, name: str, field_blueprint: ConceptStructureBlueprint, domain_code: str, package_alias: str | None, may_hold_nothing: bool
) -> WalkableField:
    item_type = field_blueprint.item_type
    if item_type is None:
        return WalkableField(
            name=name,
            value_kind=BindingValueKind.UNDERIVABLE,
            is_list=True,
            may_hold_nothing=may_hold_nothing,
            underivable_reason="the list declares no item_type",
        )
    if item_type == ConceptStructureBlueprintFieldType.CONCEPT:
        item_concept_ref = (
            qualify_concept_ref(concept_ref=field_blueprint.item_concept_ref, domain_code=domain_code, package_alias=package_alias)
            if field_blueprint.item_concept_ref
            else None
        )
        return WalkableField(
            name=name, value_kind=BindingValueKind.CONCEPT, concept_ref=item_concept_ref, is_list=True, may_hold_nothing=may_hold_nothing
        )
    item_field_type: ConceptStructureBlueprintFieldType | None
    try:
        item_field_type = ConceptStructureBlueprintFieldType(item_type)
    except ValueError:
        item_field_type = None
    item_value_kind = _scalar_value_kind(field_type=item_field_type) if item_field_type is not None else None
    if item_value_kind is None:
        return WalkableField(
            name=name,
            value_kind=BindingValueKind.UNDERIVABLE,
            is_list=True,
            may_hold_nothing=may_hold_nothing,
            underivable_reason=f"the list's item_type '{item_type}' derives no concept",
        )
    return WalkableField(name=name, value_kind=item_value_kind, is_list=True, may_hold_nothing=may_hold_nothing)


def walkable_fields_from_structure(
    *, structure: Mapping[str, ConceptStructureBlueprintType], domain_code: str, package_alias: str | None = None
) -> tuple[WalkableField, ...]:
    """The fields of a declared structure, in declaration order, their concept refs qualified in `domain_code`.

    A dependency package's structure passes the package's alias, under which its own concept refs are keyed.
    """
    normalized_structure = normalize_structure_blueprint(dict(structure))
    return tuple(
        _walkable_field_from_blueprint(name=field_name, field_blueprint=field_blueprint, domain_code=domain_code, package_alias=package_alias)
        for field_name, field_blueprint in normalized_structure.items()
    )


def _inherited_walkable_concept(*, concept_ref: str, refined: WalkableConcept) -> WalkableConcept:
    """A refining concept as the walk sees it: the structure it inherits, or the leaf or the void it refines."""
    match refined.shape:
        case ConceptShape.STRUCTURE:
            # The copy shares the fields, so many concepts refining a large one cost no more than their number.
            return refined.model_copy(update={"concept_ref": concept_ref})
        case ConceptShape.VALUE:
            return WalkableConcept(
                concept_ref=concept_ref,
                shape=ConceptShape.VALUE,
                shape_reason=f"refines '{refined.concept_ref}', which {refined.shape_reason}",
            )
        case ConceptShape.NO_STRUCTURE:
            return WalkableConcept(
                concept_ref=concept_ref,
                shape=ConceptShape.NO_STRUCTURE,
                shape_reason=f"refines '{refined.concept_ref}', which {refined.shape_reason}",
            )


class LibraryConceptWalkResolver(ConceptWalkResolver):
    """The walk's view of the concepts of a loaded library.

    A concept ref the walk hands it is a key of the library: a host or native concept's ref, or a dependency's
    `alias->domain.Code`. The concepts a dependency's concept names, through its fields or its `refines`, are keyed under
    the same alias, so a walk that starts in a package stays in it.

    `declared_structures` holds, by key, the concepts already read whose fields their bundle declares, with those refining
    them. A caller making many walks hands the same dictionary to the resolver of each, so the fields of a concept are read
    once, and must hand another one as soon as the library changes (`LibraryWalks`). `class_backed_concepts` holds in the same
    way the concepts already read whose structure is a Python class, each read again once its class is another one, since the
    class registry can change without the library.
    """

    def __init__(
        self,
        *,
        concept_library: ConceptLibraryAbstract,
        declared_structures: dict[str, WalkableConcept] | None = None,
        class_backed_concepts: ClassBackedConcepts | None = None,
    ):
        self._concept_library = concept_library
        self._declared_structures = declared_structures if declared_structures is not None else {}
        self._class_backed_concepts = class_backed_concepts if class_backed_concepts is not None else ClassBackedConcepts()

    @override
    def resolve_walkable_concept(self, *, concept_ref: str) -> WalkableConcept:
        return self._resolve(concept_ref=concept_ref, visited=frozenset())

    def _resolve(self, *, concept_ref: str, visited: frozenset[str]) -> WalkableConcept:
        known_structure = self._declared_structures.get(concept_ref)
        if known_structure is not None:
            return known_structure
        if concept_ref in visited:
            return WalkableConcept(concept_ref=concept_ref, shape=ConceptShape.NO_STRUCTURE, shape_reason="refines itself through a cycle")
        try:
            concept = self._concept_library.get_required_concept(concept_ref=concept_ref)
        except ConceptLibraryError:
            return WalkableConcept(concept_ref=concept_ref, shape=ConceptShape.NO_STRUCTURE, shape_reason="is not a concept of the library")
        if SpecialDomain.is_native(domain_code=concept.domain_code) and concept.code in NativeConceptCode.values_list():
            # Every native, a native refining another included (Markdown refines Text), is read off its own pinned definition.
            return walkable_native_concept(native_code=NativeConceptCode(concept.code))
        if concept.is_described_only:
            # Whether written `Note = "A note"` or as a table holding a description alone, which the runtime makes refine
            # `native.Text`: the standard gives such a concept no structure, so a path never enters it.
            return WalkableConcept(concept_ref=concept_ref, shape=ConceptShape.NO_STRUCTURE, shape_reason=_DESCRIBED_ONLY_REASON)
        package_alias = _package_alias_of(concept_key=concept_ref)
        if concept.declared_structure is not None:
            declared = WalkableConcept(
                concept_ref=concept_ref,
                shape=ConceptShape.STRUCTURE,
                fields=walkable_fields_from_structure(
                    structure=concept.declared_structure, domain_code=concept.domain_code, package_alias=package_alias
                ),
            )
            self._declared_structures[concept_ref] = declared
            return declared
        if concept.refines is not None:
            refined_ref = qualify_concept_ref(concept_ref=concept.refines, domain_code=concept.domain_code, package_alias=package_alias)
            refined = self._resolve(concept_ref=refined_ref, visited=visited | {concept_ref})
            inherited = _inherited_walkable_concept(concept_ref=concept_ref, refined=refined)
            if refined_ref in self._declared_structures:
                self._declared_structures[concept_ref] = inherited
            return inherited
        return self._walkable_from_structure_class(concept=concept, concept_key=concept_ref, package_alias=package_alias)

    def _walkable_from_structure_class(self, *, concept: Concept, concept_key: str, package_alias: str | None) -> WalkableConcept:
        """A concept whose structure exists only as a Python class, walked through the class's own fields."""
        try:
            structure_class = self._concept_library.get_structure_class(concept=concept)
        except ConceptStructureClassNotFoundError:
            return WalkableConcept(
                concept_ref=concept_key, shape=ConceptShape.NO_STRUCTURE, shape_reason="has a structure class that cannot be resolved"
            )
        kept_walk = self._class_backed_concepts.walks.get(concept_key)
        if kept_walk is not None and kept_walk.structure_class is structure_class:
            return kept_walk.walkable_concept
        walkable_fields = tuple(
            self._walkable_field_from_class_field(name=field_name, field_info=field_info, package_alias=package_alias)
            for field_name, field_info in structure_class.model_fields.items()
            if not field_name.startswith("_")
        )
        walkable_concept = WalkableConcept(concept_ref=concept_key, shape=ConceptShape.STRUCTURE, fields=walkable_fields)
        # A class naming a type Python has not defined yet reads otherwise once Pydantic completes it, still the same class.
        if structure_class.__pydantic_complete__:
            self._class_backed_concepts.walks[concept_key] = ClassWalk(structure_class=structure_class, walkable_concept=walkable_concept)
        return walkable_concept

    def _walkable_field_from_class_field(self, *, name: str, field_info: FieldInfo, package_alias: str | None) -> WalkableField:
        may_hold_nothing = class_field_may_hold_nothing(field_info=field_info)
        annotation, _ = _strip_optional(annotation=field_info.annotation)
        is_list = get_origin(annotation) is list
        if is_list:
            list_args = get_args(annotation)
            if not list_args:
                return WalkableField(
                    name=name,
                    value_kind=BindingValueKind.UNDERIVABLE,
                    is_list=True,
                    may_hold_nothing=may_hold_nothing,
                    underivable_reason="the list declares no item type",
                )
            annotation, _ = _strip_optional(annotation=list_args[0])
        value_kind = _python_value_kind(annotation=annotation)
        if value_kind is not None:
            return WalkableField(name=name, value_kind=value_kind, is_list=is_list, may_hold_nothing=may_hold_nothing)
        if isinstance(annotation, type) and issubclass(annotation, StuffContent):
            concept_match = self._concept_match_for_class(class_name=annotation.__name__, package_alias=package_alias)
            return WalkableField(
                name=name,
                value_kind=BindingValueKind.CONCEPT if concept_match.concept_ref is not None else BindingValueKind.UNDERIVABLE,
                concept_ref=concept_match.concept_ref,
                is_list=is_list,
                may_hold_nothing=may_hold_nothing,
                underivable_reason=concept_match.underivable_reason,
            )
        return WalkableField(
            name=name,
            value_kind=BindingValueKind.UNDERIVABLE,
            is_list=is_list,
            may_hold_nothing=may_hold_nothing,
            underivable_reason=f"its Python type '{annotation}' maps to no concept",
        )

    def _concept_match_for_class(self, *, class_name: str, package_alias: str | None) -> ClassConceptMatch:
        """The one concept a field typed by the class named `class_name` holds, or why there is none, found once for each class."""
        match_key = (class_name, package_alias)
        known_match = self._class_backed_concepts.concept_matches.get(match_key)
        if known_match is not None:
            return known_match
        concept_keys = self._concept_keys_for_class(class_name=class_name, package_alias=package_alias)
        concept_match: ClassConceptMatch
        if len(concept_keys) == 1:
            concept_match = ClassConceptMatch(concept_ref=concept_keys[0], underivable_reason=None)
        elif concept_keys:
            reason = f"its class '{class_name}' is the structure of several concepts ({', '.join(concept_keys)})"
            concept_match = ClassConceptMatch(concept_ref=None, underivable_reason=reason)
        else:
            concept_match = ClassConceptMatch(concept_ref=None, underivable_reason=f"its class '{class_name}' is the structure of no concept")
        self._class_backed_concepts.concept_matches[match_key] = concept_match
        return concept_match

    def _concept_keys_for_class(self, *, class_name: str, package_alias: str | None) -> list[str]:
        """The keys of the concepts whose structure is the class named `class_name`, those of the walking package first.

        When several concepts share the class, the ones the walking concept's package can name, natives included, are
        kept, so a dependency's class-backed concept maps to the package's own concept rather than to a host one.
        """
        concept_keys = self._concept_library.list_concept_keys_for_structure_class(class_name=class_name)
        if len(concept_keys) <= 1:
            return concept_keys
        return [concept_key for concept_key in concept_keys if _package_alias_of(concept_key=concept_key) == package_alias] or concept_keys


def _strip_optional(*, annotation: Any) -> tuple[Any, bool]:
    """An annotation without its `None` arm, and whether it had one."""
    origin = get_origin(annotation)
    if origin is Union or origin is types.UnionType:
        arms = [arm for arm in get_args(annotation) if arm is not type(None)]
        if len(arms) == 1:
            return arms[0], True
    return annotation, False


def _python_value_kind(*, annotation: Any) -> BindingValueKind | None:
    """The value kind of a plain Python type on a structure class, or `None` when it is not a plain value."""
    if get_origin(annotation) is Literal:
        return BindingValueKind.TEXT
    if get_origin(annotation) is dict or annotation is dict:
        return BindingValueKind.JSON
    if not isinstance(annotation, type):
        return None
    # `bool` before `int`, which it subclasses, and `datetime` before `date`, likewise.
    if issubclass(annotation, bool):
        return BindingValueKind.YES_NO
    if issubclass(annotation, (int, float)):
        return BindingValueKind.NUMBER
    if issubclass(annotation, str):
        return BindingValueKind.TEXT
    if issubclass(annotation, datetime.datetime):
        return BindingValueKind.DATETIME
    if issubclass(annotation, datetime.date):
        return BindingValueKind.DATE
    if issubclass(annotation, datetime.time):
        return BindingValueKind.TIME
    return None


# How many refined concepts a refusal names one after the other. A longer chain is named by its first concept and its last.
_REFINED_CONCEPTS_NAMED = 10


class _RefinementEnd(NamedTuple):
    """The concept a chain of `refines` ends on, and how many `refines` lead to it."""

    concept: WalkableConcept
    nb_refines: int


class BlueprintConceptWalkResolver(ConceptWalkResolver):
    """The walk's view of one bundle's concept blueprints, keyed by domain-qualified ref, and of the natives.

    With `walks_single_field_natives`, a single-field native is walked through its pinned field, as a template reads it,
    rather than refused as a binding's leaf: the fix planner asks whether a template's read of a dotted path holds.

    A concept is read once, and a chain of `refines` followed once, however many paths the resolver walks.
    """

    def __init__(self, *, concept_blueprints: Mapping[str, ConceptBlueprint | str], walks_single_field_natives: bool = False):
        self._concept_blueprints = concept_blueprints
        self._walks_single_field_natives = walks_single_field_natives
        # By concept ref: the concept itself, or the ref of the one it refines.
        self._read_concepts: dict[str, WalkableConcept | str] = {}
        # By concept ref, for the concepts that refine another.
        self._refinement_ends: dict[str, _RefinementEnd] = {}

    @override
    def resolve_walkable_concept(self, *, concept_ref: str) -> WalkableConcept:
        read_concept = self._read_once(concept_ref=concept_ref)
        if isinstance(read_concept, WalkableConcept):
            return read_concept
        refinement_end = self._find_refinement_end(concept_ref=concept_ref)
        match refinement_end.concept.shape:
            case ConceptShape.STRUCTURE:
                # The copy shares the fields, so many concepts refining a large one cost no more than their number.
                return refinement_end.concept.model_copy(update={"concept_ref": concept_ref})
            case ConceptShape.VALUE | ConceptShape.NO_STRUCTURE:
                return WalkableConcept(
                    concept_ref=concept_ref,
                    shape=refinement_end.concept.shape,
                    shape_reason=self._refinement_reason(first_refined_ref=read_concept, refinement_end=refinement_end),
                )

    def _refinement_reason(self, *, first_refined_ref: str, refinement_end: _RefinementEnd) -> str:
        """Why a concept refining another has nothing to walk, naming what it refines down to the concept that says why."""
        end_concept, nb_refines = refinement_end
        if nb_refines > _REFINED_CONCEPTS_NAMED:
            return (
                f"refines '{first_refined_ref}', which, {nb_refines - 2} concepts further, refines '{end_concept.concept_ref}', "
                f"which {end_concept.shape_reason}"
            )
        refined_ref = first_refined_ref
        reason = f"refines '{refined_ref}', which "
        for _ in range(nb_refines - 1):
            # Every concept on the way to the end refines another.
            refined_ref = cast("str", self._read_concepts[refined_ref])
            reason += f"refines '{refined_ref}', which "
        return f"{reason}{end_concept.shape_reason}"

    def _find_refinement_end(self, *, concept_ref: str) -> _RefinementEnd:
        """The concept a refining one ends on, kept for every concept on the way to it."""
        followed_refs: list[str] = []
        followed_positions: dict[str, int] = {}
        current_ref = concept_ref
        while True:
            refinement_end = self._refinement_ends.get(current_ref)
            if refinement_end is not None:
                break
            read_concept = self._read_once(concept_ref=current_ref)
            if isinstance(read_concept, WalkableConcept):
                refinement_end = _RefinementEnd(concept=read_concept, nb_refines=0)
                break
            if current_ref in followed_positions:
                # Every concept of a cycle comes back to itself, and the others end on the one by which they enter it.
                cycle_start = followed_positions[current_ref]
                cycle_refs = followed_refs[cycle_start:]
                del followed_refs[cycle_start:]
                for cycle_ref in cycle_refs:
                    self._refinement_ends[cycle_ref] = _RefinementEnd(
                        concept=WalkableConcept(
                            concept_ref=cycle_ref, shape=ConceptShape.NO_STRUCTURE, shape_reason="refines itself through a cycle"
                        ),
                        nb_refines=len(cycle_refs),
                    )
                continue
            followed_positions[current_ref] = len(followed_refs)
            followed_refs.append(current_ref)
            current_ref = read_concept
        for nb_further_refines, followed_ref in enumerate(reversed(followed_refs), start=1):
            self._refinement_ends[followed_ref] = _RefinementEnd(
                concept=refinement_end.concept, nb_refines=refinement_end.nb_refines + nb_further_refines
            )
        return self._refinement_ends[concept_ref]

    def _read_once(self, *, concept_ref: str) -> WalkableConcept | str:
        read_concept = self._read_concepts.get(concept_ref)
        if read_concept is None:
            read_concept = self._read(concept_ref=concept_ref)
            self._read_concepts[concept_ref] = read_concept
        return read_concept

    def _read(self, *, concept_ref: str) -> WalkableConcept | str:
        """The concept itself, or the ref of the one it refines when its fields are that one's."""
        if NativeConceptCode.is_native_concept_ref_or_code(concept_ref_or_code=concept_ref):
            return walkable_native_concept(
                native_code=NativeConceptCode(concept_ref.rsplit(".", maxsplit=1)[-1]),
                walks_single_field=self._walks_single_field_natives,
            )
        concept_blueprint = self._concept_blueprints.get(concept_ref)
        if concept_blueprint is None:
            return WalkableConcept(concept_ref=concept_ref, shape=ConceptShape.NO_STRUCTURE, shape_reason="is not declared in this bundle")
        if isinstance(concept_blueprint, str):
            return WalkableConcept(concept_ref=concept_ref, shape=ConceptShape.NO_STRUCTURE, shape_reason=_DESCRIBED_ONLY_REASON)
        domain_code = concept_ref.rsplit(".", maxsplit=1)[0]
        if isinstance(concept_blueprint.structure, dict):
            return WalkableConcept(
                concept_ref=concept_ref,
                shape=ConceptShape.STRUCTURE,
                fields=walkable_fields_from_structure(structure=concept_blueprint.structure, domain_code=domain_code),
            )
        if isinstance(concept_blueprint.structure, str):
            return WalkableConcept(
                concept_ref=concept_ref,
                shape=ConceptShape.NO_STRUCTURE,
                shape_reason="has a Python class for a structure, which a bundle does not show",
            )
        if concept_blueprint.refines is not None:
            return qualify_concept_ref(concept_ref=concept_blueprint.refines, domain_code=domain_code)
        return WalkableConcept(concept_ref=concept_ref, shape=ConceptShape.NO_STRUCTURE, shape_reason=_DESCRIBED_ONLY_REASON)
