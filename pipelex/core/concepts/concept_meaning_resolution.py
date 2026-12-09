"""Resolve the meaning facts of loaded concepts, once their library's concepts are all known.

A concept's own hints and declared unit come from its blueprint, and so do the fields its structure declares. Two of the
facts the run's graph states need other concepts: the unit a concept inherits along `refines`, and the unit a `concept`
field takes from the concept it holds. The structure a refining concept inherits from a structured base is that base's
too. So the facts are resolved here, after a load has built every concept it adds, against every concept the library
can name, and each concept is given them as `Concept.meaning_facts` (`ConceptMeaningFacts`).

Only what a concept states is walked: a concept's own `unit` and `declared_structure`, and its `refines` link. A native
states none of them, and a concept this library cannot name (a dependency's concept the load does not see) contributes
nothing, so its refiners and its fields resolve as if it stated nothing.
"""

from collections.abc import Mapping

from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.concept_meaning_facts import ConceptFieldFacts, ConceptMeaningFacts
from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.qualified_ref import QualifiedRef


class _MeaningResolver:
    """Walks the concepts a library can name, by the key it names them with: `domain.Code`, or `alias->domain.Code`."""

    def __init__(self, *, concepts_by_ref: Mapping[str, Concept]) -> None:
        self._concepts_by_ref = concepts_by_ref

    def _named_concept(self, *, concept_ref: str, from_domain: str) -> Concept | None:
        """The concept a reference written in `from_domain` names, `None` for a native or a concept this library cannot name."""
        if NativeConceptCode.is_native_concept_ref_or_code(concept_ref_or_code=concept_ref):
            return None
        if not QualifiedRef.has_cross_package_prefix(concept_ref) and "." not in concept_ref:
            concept_ref = f"{from_domain}.{concept_ref}"
        return self._concepts_by_ref.get(concept_ref)

    def _base_of(self, *, concept: Concept) -> Concept | None:
        if concept.refines is None:
            return None
        return self._named_concept(concept_ref=concept.refines, from_domain=concept.domain_code)

    def resolved_unit(self, *, concept: Concept) -> str | None:
        """The concept's declared unit, else the nearest one its bases declare along `refines`."""
        seen: set[str] = set()
        current: Concept | None = concept
        while current is not None and current.concept_ref not in seen:
            if current.unit is not None:
                return current.unit
            seen.add(current.concept_ref)
            current = self._base_of(concept=current)
        return None

    def effective_structure(self, *, concept: Concept) -> tuple[Concept, dict[str, ConceptStructureBlueprint]] | None:
        """The structure the concept declares, else the one it inherits from its nearest structured base, with the
        concept that declares it, whose domain its bare references are written in.
        """
        seen: set[str] = set()
        current: Concept | None = concept
        while current is not None and current.concept_ref not in seen:
            if current.declared_structure is not None:
                return current, current.declared_structure
            seen.add(current.concept_ref)
            current = self._base_of(concept=current)
        return None

    def field_facts(self, *, field: ConceptStructureBlueprint, declaring_concept: Concept) -> ConceptFieldFacts | None:
        """A field's facts: its own hints and choices, and its own unit, else the unit of the concept a `concept` field holds."""
        unit = field.unit
        if unit is None and field.is_concept_typed and field.concept_ref is not None:
            held_concept = self._named_concept(concept_ref=field.concept_ref, from_domain=declaring_concept.domain_code)
            unit = self.resolved_unit(concept=held_concept) if held_concept is not None else None
        return ConceptFieldFacts.make(hints=field.hints, unit=unit, choices=field.choices)

    def meaning_facts(self, *, concept: Concept) -> ConceptMeaningFacts | None:
        fields: dict[str, ConceptFieldFacts | None] = {}
        if structure := self.effective_structure(concept=concept):
            declaring_concept, declared_fields = structure
            for field_name, field in declared_fields.items():
                fields[field_name] = self.field_facts(field=field, declaring_concept=declaring_concept)
        return ConceptMeaningFacts.make(hints=concept.hints, unit=self.resolved_unit(concept=concept), fields=fields)


def resolve_meaning_facts(*, concepts: list[Concept], visible_concepts_by_ref: Mapping[str, Concept]) -> list[Concept]:
    """The concepts, each given the meaning facts it states, in the same order; a concept stating none is returned as is.

    Args:
        concepts: The concepts a load built, before it adds them to its library
        visible_concepts_by_ref: Every concept their facts may name, by the key the library names it with; the loaded
            concepts are added by their `concept_ref`, so a caller need not include them

    Returns:
        The concepts, a copy carrying `meaning_facts` for each that states any
    """
    resolver = _MeaningResolver(concepts_by_ref={**visible_concepts_by_ref, **{concept.concept_ref: concept for concept in concepts}})
    resolved: list[Concept] = []
    for concept in concepts:
        meaning_facts = resolver.meaning_facts(concept=concept)
        if meaning_facts == concept.meaning_facts:
            resolved.append(concept)
        else:
            resolved.append(concept.model_copy(update={"meaning_facts": meaning_facts}))
    return resolved
