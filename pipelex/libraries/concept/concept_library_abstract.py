from abc import abstractmethod

from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.concept_provider_abstract import ConceptProviderAbstract


class ConceptLibraryAbstract(ConceptProviderAbstract):
    """A loaded method's concept library: resolution (inherited) plus the management half.

    The resolution methods live on :class:`ConceptProviderAbstract` in `core/`, so a core module can
    depend on resolution alone. Everything below is library management and stays here, in the
    interpreter layer.
    """

    @property
    @abstractmethod
    def state_token(self) -> int:
        """The token of what the library holds now, which every change to it replaces (`library_state`).

        A value derived from the concepts the library resolves records it, and is stale once it differs.
        """

    @abstractmethod
    def get_optional_concept(self, concept_ref: str) -> Concept | None:
        """The concept the library holds under the key `concept_ref`, `None` when it holds none."""

    @abstractmethod
    def add_new_concept(self, concept: Concept) -> None:
        pass

    @abstractmethod
    def add_concepts(self, concepts: list[Concept]) -> None:
        pass

    @abstractmethod
    def add_dependency_concept(self, *, alias: str, concept: Concept) -> None:
        """Add a concept a dependency package contributed, keyed under that dependency's alias.

        Declared here rather than on the concrete library because the aliased key is half of what
        :meth:`ConceptProviderAbstract.resolve_wire_concept_ref` reads back: a bare `<domain>.<Code>`
        off the wire finds a dependency's concept only through this entry, so a caller holding the
        abstraction must be able to create one.
        """

    @abstractmethod
    def remove_concepts_by_concept_refs(self, concept_refs: list[str]) -> None:
        pass

    @abstractmethod
    def list_concepts_by_domain(self, domain_code: str) -> list[Concept]:
        pass

    @abstractmethod
    def list_concepts(self) -> list[Concept]:
        pass

    @abstractmethod
    def list_concept_keys_for_structure_class(self, *, class_name: str) -> list[str]:
        """The key of each concept whose structure is the class named `class_name`, sorted.

        Each concept is listed once, under the key `list_concept_keys_for_ref` gives first for it: its own ref for a host or
        native concept, `<alias>-><domain>.<Code>` for a dependency's.
        """

    @abstractmethod
    def list_own_concepts(self) -> list[Concept]:
        """The concepts the loaded method declares itself: neither a native nor one a dependency package contributed."""

    @abstractmethod
    def setup(self) -> None:
        pass

    @abstractmethod
    def reset(self) -> None:
        pass

    @abstractmethod
    def teardown(self) -> None:
        pass
