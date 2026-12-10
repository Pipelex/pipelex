"""Resolve the meaning facts of loaded concepts, once their library's concepts are all known.

A concept's own hints and declared unit come from its blueprint, and so do the fields its structure declares. Two of the
facts the run's graph states need other concepts: the unit a concept inherits along `refines`, and the unit a `concept`
field takes from the concept it holds. The fields a refining concept inherits from a structured base are that base's
too. So the facts are resolved here, after a load has built every concept it adds, against every concept the library
can name, and each concept is given them as `Concept.meaning_facts` (`ConceptMeaningFacts`).

A concept the library already holds was resolved by the load that added it, in its own namespace: a dependency's
concept against its own package's concepts, before the library held it under `alias->domain.Code`, and an earlier
batch's against what the library held then. Its facts are read as resolved and never walked again, since its own
`refines` and field references are written in its package's namespace, where the consumer's keys would name another
concept or none. Only the concepts the load built are walked, each by the key the library will hold it under, so a
consumer's `domain.Code` refining a dependency's `alias->domain.Code` is two concepts, not a cycle. A native states
nothing, and a reference the library cannot resolve contributes nothing.
"""

from collections.abc import Mapping
from typing import NamedTuple

from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.concept_meaning_facts import ConceptFieldFacts, ConceptMeaningFacts
from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.qualified_ref import QualifiedRef


class _InheritedFacts(NamedTuple):
    """What a concept passes to the concepts refining it and to the fields holding it: its resolved unit, file formats and fields."""

    unit: str | None
    fields: dict[str, ConceptFieldFacts] | None
    file_formats: list[str] | None = None


_NOTHING_INHERITED = _InheritedFacts(unit=None, fields=None)


def library_key_of_concept_ref(*, concept_ref: str, from_domain: str) -> str | None:
    """The library key a concept reference written in `from_domain` names, `None` for a native, which states no meaning facts."""
    if NativeConceptCode.is_native_concept_ref_or_code(concept_ref_or_code=concept_ref):
        return None
    if not QualifiedRef.has_cross_package_prefix(concept_ref) and "." not in concept_ref:
        return f"{from_domain}.{concept_ref}"
    return concept_ref


class _MeaningResolver:
    """Resolves the concepts a load built against the ones its library already holds, each by the key the library uses."""

    def __init__(self, *, loaded_by_key: Mapping[str, Concept], held_by_key: Mapping[str, Concept]) -> None:
        self._loaded_by_key = loaded_by_key
        self._held_by_key = held_by_key
        self._inherited_by_key: dict[str, _InheritedFacts] = {}
        self._in_progress: set[str] = set()

    @staticmethod
    def _key_of(*, concept_ref: str, from_domain: str) -> str | None:
        return library_key_of_concept_ref(concept_ref=concept_ref, from_domain=from_domain)

    def inherited(self, *, key: str | None) -> _InheritedFacts:
        """The resolved unit and fields of the concept under `key`: read from a held concept, worked out for a loaded one."""
        if key is None:
            return _NOTHING_INHERITED
        if key in self._inherited_by_key:
            return self._inherited_by_key[key]
        loaded_concept = self._loaded_by_key.get(key)
        if loaded_concept is None:
            held_concept = self._held_by_key.get(key)
            held_facts = held_concept.meaning_facts if held_concept is not None else None
            if held_facts is None:
                return _NOTHING_INHERITED
            return _InheritedFacts(unit=held_facts.unit, fields=held_facts.fields, file_formats=held_facts.file_formats)
        if key in self._in_progress:
            # A refinement cycle, which the load refuses on its own; it contributes nothing here.
            return _NOTHING_INHERITED
        self._in_progress.add(key)
        try:
            inherited = self._resolve_loaded(concept=loaded_concept)
        finally:
            self._in_progress.discard(key)
        self._inherited_by_key[key] = inherited
        return inherited

    def _resolve_loaded(self, *, concept: Concept) -> _InheritedFacts:
        base = _NOTHING_INHERITED
        if concept.refines is not None:
            base = self.inherited(key=self._key_of(concept_ref=concept.refines, from_domain=concept.domain_code))
        unit = concept.unit or base.unit
        file_formats = concept.file_formats if concept.file_formats is not None else base.file_formats
        if concept.declared_structure is None:
            return _InheritedFacts(unit=unit, fields=base.fields, file_formats=file_formats)
        fields: dict[str, ConceptFieldFacts] = {}
        for field_name, field in concept.declared_structure.items():
            if field_facts := self._field_facts(field=field, declaring_concept=concept):
                fields[field_name] = field_facts
        return _InheritedFacts(unit=unit, fields=fields or None, file_formats=file_formats)

    def _field_facts(self, *, field: ConceptStructureBlueprint, declaring_concept: Concept) -> ConceptFieldFacts | None:
        """A field's facts: its own hints and choices, and its own unit and file formats, else those of the concept a `concept`
        field holds.
        """
        unit = field.unit
        file_formats = field.file_formats
        if (unit is None or file_formats is None) and field.is_concept_typed and field.concept_ref is not None:
            held = self.inherited(key=self._key_of(concept_ref=field.concept_ref, from_domain=declaring_concept.domain_code))
            unit = unit or held.unit
            if file_formats is None:
                file_formats = held.file_formats
        return ConceptFieldFacts.make(hints=field.hints, unit=unit, choices=field.choices, file_formats=file_formats)

    def meaning_facts(self, *, key: str, concept: Concept) -> ConceptMeaningFacts | None:
        inherited = self.inherited(key=key)
        return ConceptMeaningFacts.make(hints=concept.hints, unit=inherited.unit, fields=inherited.fields, file_formats=inherited.file_formats)


def resolve_meaning_facts(*, concepts: list[Concept], visible_concepts_by_ref: Mapping[str, Concept]) -> list[Concept]:
    """The concepts, each given the meaning facts it states, in the same order; a concept stating none is returned as is.

    Args:
        concepts: The concepts a load built, before it adds them to its library under their `concept_ref`
        visible_concepts_by_ref: The concepts the library already holds, by the key it holds them under, each already
            given its facts by the load that added it

    Returns:
        The concepts, a copy carrying `meaning_facts` for each whose facts differ from those it carries
    """
    loaded_by_key = {concept.concept_ref: concept for concept in concepts}
    resolver = _MeaningResolver(loaded_by_key=loaded_by_key, held_by_key=visible_concepts_by_ref)
    resolved: list[Concept] = []
    for concept in concepts:
        meaning_facts = resolver.meaning_facts(key=concept.concept_ref, concept=concept)
        if meaning_facts == concept.meaning_facts:
            resolved.append(concept)
        else:
            resolved.append(concept.model_copy(update={"meaning_facts": meaning_facts}))
    return resolved
