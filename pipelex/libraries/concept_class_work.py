"""What building the structure classes of a batch of concepts spends, counted before the first is built.

A generated class costs memory and time for each field it holds, inherited ones included, because pydantic compiles a
class's whole schema, and time for each class it derives from. So a concept refining a wide one costs as much as the wide
one, however short its own declaration is. Its hints are merged the same way over those of the concepts it refines
(`resolve_meaning_facts`). So the total is counted along the `refines` chains rather than read off the declarations.
"""

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, NamedTuple

from pydantic import BaseModel

from pipelex.core.concepts.helpers import make_qualified_structure_class_name
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.qualified_ref import QualifiedRef
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.system.registries.class_registry_access import get_class_registry

if TYPE_CHECKING:
    from pipelex.core.concepts.concept_blueprint import ConceptBlueprint


class _ClassSize(NamedTuple):
    fields: int
    hints: int
    refined_concepts: int

    @property
    def items(self) -> int:
        """The concept itself, with all it holds."""
        return 1 + self.fields + self.hints + self.refined_concepts


class ConceptToBuild(NamedTuple):
    """A concept about to be built, its base resolved.

    Attributes:
        blueprint: What the bundle declares: a blueprint, or a description alone.
        refined_ref: The qualified ref of the concept it refines, or None when it refines none.
        cross_package_base_class_name: The structure class of the refined concept when it is another package's.
    """

    blueprint: "ConceptBlueprint | str"
    refined_ref: str | None
    cross_package_base_class_name: str | None


def count_concept_class_items(*, concepts: Iterable[tuple[str, ConceptToBuild]]) -> int:
    """How many items building these concepts' classes counts: each concept, the fields and hints it holds and the concepts it refines.

    Args:
        concepts: The concepts by ref, each after the one it refines when that one is among them.
    """
    sizes: dict[str, _ClassSize] = {}
    total = 0
    for concept_ref, concept in concepts:
        size = _size_of(concept=concept, sizes=sizes)
        sizes[concept_ref] = size
        total += size.items
    return total


def _size_of(*, concept: ConceptToBuild, sizes: Mapping[str, _ClassSize]) -> _ClassSize:
    blueprint = concept.blueprint
    if isinstance(blueprint, str):
        return _described_class_size()
    own_hints = len(blueprint.hints or {})
    if isinstance(blueprint.structure, dict):
        return _ClassSize(fields=len(blueprint.structure), hints=own_hints, refined_concepts=0)
    if isinstance(blueprint.structure, str):
        # The class exists already, so none is built for the concept, but a concept refining it inherits its fields.
        return _registered_class_size(class_name=blueprint.structure)._replace(hints=own_hints)
    if concept.refined_ref is None:
        return _described_class_size()._replace(hints=own_hints)
    base_size = sizes.get(concept.refined_ref) or _registered_class_size(
        class_name=concept.cross_package_base_class_name or _structure_class_name_of(concept_ref=concept.refined_ref)
    )
    # A hint the concept declares again is counted twice: the two declarations are merged, whatever the merge keeps.
    return _ClassSize(fields=base_size.fields, hints=base_size.hints + own_hints, refined_concepts=base_size.refined_concepts + 1)


def _described_class_size() -> _ClassSize:
    """The size of the class of a concept that is only described: it derives from the text content, as one refining `Text` does."""
    text_size = _registered_class_size(class_name=TextContent.__name__)
    return text_size._replace(refined_concepts=text_size.refined_concepts + 1)


def _structure_class_name_of(*, concept_ref: str) -> str | None:
    """The name a concept outside the batch has its class registered under, or None for another package's concept no load resolved."""
    if QualifiedRef.has_cross_package_prefix(concept_ref):
        return None
    if NativeConceptCode.is_native_concept_ref_or_code(concept_ref_or_code=concept_ref):
        return f"{QualifiedRef.parse(concept_ref).local_code}Content"
    parsed_ref = QualifiedRef.parse(concept_ref)
    return make_qualified_structure_class_name(domain_code=parsed_ref.domain_path or "", concept_code=parsed_ref.local_code)


def _registered_class_size(*, class_name: str | None) -> _ClassSize:
    """The size of a class the registry holds, whose bases other than the generic content classes are the concepts it refines."""
    registered_class = get_class_registry().get_class(class_name) if class_name is not None else None
    if registered_class is None or not issubclass(registered_class, BaseModel):
        return _ClassSize(fields=0, hints=0, refined_concepts=0)
    refined_concepts = [
        base_class
        for base_class in registered_class.__mro__[1:]
        if issubclass(base_class, StuffContent) and base_class not in {StuffContent, StructuredContent}
    ]
    return _ClassSize(fields=len(registered_class.model_fields), hints=0, refined_concepts=len(refined_concepts))
