from typing import Any, Callable

from mthds.protocol.concept import ConceptAbstract
from mthds.protocol.problem.registry import CoreCode
from pydantic import Field, field_validator
from pydantic.json_schema import GenerateJsonSchema

from pipelex.core.concepts.concept_meaning_facts import ConceptMeaningFacts
from pipelex.core.concepts.concept_representation_generator import (
    ConceptRepresentationFormat,
    ConceptRepresentationGenerator,
)
from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint
from pipelex.core.concepts.exceptions import ConceptCodeError, ConceptValueError
from pipelex.core.concepts.file_format_fields import FileFormatField
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.concepts.published_shape import PublishedJsonSchema
from pipelex.core.concepts.validation import is_concept_ref_or_code_valid, validate_concept_code
from pipelex.core.domains.domain import SpecialDomain
from pipelex.core.domains.exceptions import DomainCodeError
from pipelex.core.domains.validation import validate_domain_code
from pipelex.core.pipes.variable_multiplicity import VariableMultiplicity, fixed_item_count, is_multiple_multiplicity
from pipelex.core.qualified_ref import QualifiedRef
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.tools.misc.string_utils import pascal_case_to_sentence
from pipelex.tools.typing.json_schema_cache import json_schema_of


class Concept(ConceptAbstract):
    """A concept as the runtime holds it in memory: its name and its definition.

    The protocol model, `ConceptAbstract`, is a name and nothing more — `code`, `domain_code`
    and the `concept_ref` they form — because the standard keeps a concept's definition in the
    library a method loads, never beside a stuff. The runtime needs the definition in memory to
    resolve a structure class, check compatibility and render a representation, so it declares
    those fields here, on its own subclass.

    The fields declared here never travel beside a stuff: `StuffAbstract` serializes `concept`
    as the ref string, so every dump of a `Stuff`, of a `WorkingMemory` and of a `PipeOutput`
    carries `{"concept": "<domain>.<Code>", "content": …}`. A reader of such a dump resolves the
    ref through the concept library the method loads, the way the input side does.
    """

    description: str
    structure_class_name: str
    refines: str | None = None
    declared_structure: dict[str, ConceptStructureBlueprint] | None = Field(default=None, exclude=True)
    """The structure the concept's blueprint declares, field by field, normalized; `None` when it declares none.

    A concept that refines another, one whose structure is a Python class, a native (whose definition is
    pinned, see `pinned_blueprints`) and one declared with a description alone carry `None`. The walk that
    derives a binding step's concept reads the declared fields here, because a structure class cannot say
    which concept a field holds when several concepts share one class. Excluded from serialization, like
    every definition field the concept's ref stands for on the wire.
    """
    is_described_only: bool = Field(default=False, exclude=True)
    """Whether the concept is declared with a description alone, neither a `structure` nor `refines`.

    That is `Note = "A note"`, or a `[concept.Note]` table holding only a description. The runtime gives such a
    concept a text placeholder for a structure class, and the table spelling refines `native.Text` besides, but the
    standard gives it no structure to walk, so the walk deriving a binding step's concept refuses to enter it
    whichever way it was written. A description-only concept whose code names a registered Python class takes that
    class as its structure, and is not described only. Excluded from serialization, like `declared_structure`.
    """
    hints: dict[str, str] | None = Field(default=None, exclude=True)
    """The concept's own intent hints, as its blueprint writes them; `None` when it writes none. Non-normative: nothing on
    the execution path reads them. Excluded from serialization, like `declared_structure`."""
    unit: str | None = Field(default=None, exclude=True)
    """The unit the concept's blueprint declares, `None` when it declares none; the unit it inherits along `refines` is
    resolved into `meaning_facts`. Excluded from serialization, like `declared_structure`."""
    file_formats: list[str] | None = Field(default=None, exclude=True)
    """The file formats the concept's blueprint declares, `None` when it declares none; the list it inherits along
    `refines` is resolved into `meaning_facts`. Excluded from serialization, like `declared_structure`."""
    meaning_facts: ConceptMeaningFacts | None = Field(default=None, exclude=True)
    """The meaning facts the run's graph states for this concept in its concept registry (`ConceptMeaningFacts`): its own
    hints, its resolved unit and its fields' facts; `None` when it states none. Resolved once its library's concepts are
    all loaded (`resolve_meaning_facts`), since a unit inherited along `refines` or held by a `concept` field needs
    the concepts it names. Excluded from serialization, like `declared_structure`."""
    file_format_fields: dict[str, FileFormatField] | None = Field(default=None, exclude=True)
    """The fields of the concept's structure, its inherited ones included, that lead to a file with file formats, each
    resolved in the namespace of the concept declaring it (`pipelex.core.concepts.file_format_fields`); `None` when none
    does. Resolved with `meaning_facts`, and carried from then on by the `StuffSpec` of each site the concept types.
    Excluded from serialization, like `declared_structure`."""

    @field_validator("code")
    @classmethod
    def validate_code(cls, code: str) -> str:
        try:
            validate_concept_code(concept_code=code)
        except ConceptCodeError as exc:
            msg = f"Concept code '{code}' is not a valid concept code"
            raise ConceptValueError(msg) from exc
        return code

    @field_validator("domain_code")
    @classmethod
    def validate_domain(cls, domain_code: str) -> str:
        try:
            validate_domain_code(code=domain_code)
        except DomainCodeError as exc:
            msg = f"Domain code '{domain_code}' is not a valid domain code for a concept"
            raise ConceptValueError(msg) from exc
        return domain_code

    @field_validator("refines", mode="before")
    @classmethod
    def validate_refines(cls, refines: str | None) -> str | None:
        """Validate the refines field.

        Refines can be either:
        - A native concept ref (e.g., "native.Text", "Text")
        - A non-native concept ref (e.g., "myapp.BaseEntity") for concept-to-concept inheritance

        Non-native concept refs are allowed since dependencies are loaded in topological order,
        ensuring the refined concept exists before the refining concept is constructed.
        """
        if refines is None:
            return None

        # Check if it's a valid concept ref or code (domain.ConceptCode or ConceptCode in PascalCase)
        if is_concept_ref_or_code_valid(concept_ref_or_code=refines):
            return refines

        # Invalid refines value
        msg = f"Refines '{refines}' must be a valid concept ref (domain.ConceptCode) or concept code (PascalCase)"
        raise ConceptValueError(msg)

    @property
    def simple_concept_ref(self) -> str:
        if SpecialDomain.is_native(domain_code=self.domain_code):
            return self.code
        else:
            return self.concept_ref

    @classmethod
    def sentence_from_concept(cls, concept: "Concept") -> str:
        return pascal_case_to_sentence(name=concept.code)

    @classmethod
    def is_native_concept(cls, concept: "Concept") -> bool:
        return NativeConceptCode.is_native_concept_ref_or_code(concept_ref_or_code=concept.concept_ref)

    @property
    def declares_a_structure_class(self) -> bool:
        """Whether `structure_class_name` names a class that can be resolved at all.

        True for every concept but `native.Anything`, whose content class deliberately does not
        exist — so the name derived mechanically from its code never resolves, and asking a provider
        for it is a category error rather than a missing registration.
        """
        if not SpecialDomain.is_native(domain_code=self.domain_code):
            return True
        return not NativeConceptCode.is_structureless_concept(self.code)

    @classmethod
    def are_compatible_by_declaration(
        cls,
        *,
        concept_1: "Concept",
        concept_2: "Concept",
        concept_resolver: Callable[[str], "Concept | None"] | None = None,
    ) -> bool:
        """Whether the two concepts' *declarations* establish that `concept_1` satisfies `concept_2`.

        This is the string tier of compatibility: dynamic short-circuits, the structureless top of
        the lattice (every concept satisfies `native.Anything`, which declares no structure class,
        while `Anything` satisfies nothing narrower), ref equality, declared structure-class-name
        equality, and `refines` chains — the last resolved through `concept_resolver` when a
        refinement crosses a package boundary (`dep->domain.Code`).

        The two verdicts are asymmetric, deliberately. `True` means "established by the
        declarations". `False` means "*not established at this tier*" — NOT "incompatible": two
        concepts whose declarations say nothing about each other may still be compatible through
        their structure classes. Composing the two tiers is `ConceptLibrary.is_compatible`'s job,
        because resolving a `structure_class_name` into a class is a library's business, not a
        wire model's.

        Pure over the model's own fields (plus the injected resolver): no registry, no ambient state.
        """
        if NativeConceptCode.is_dynamic_concept(concept_code=concept_1.code):
            return True
        if NativeConceptCode.is_dynamic_concept(concept_code=concept_2.code):
            return True
        if not concept_2.declares_a_structure_class:
            # `native.Anything` promises no structure, so any value satisfies it; the reverse is
            # never established here, since an `Anything` value is not known to be anything narrower.
            return True
        if concept_1.concept_ref == concept_2.concept_ref:
            return True
        if concept_1.structure_class_name == concept_2.structure_class_name:
            return True

        # If concept_1 refines concept_2 by string, they are strictly compatible
        if concept_1.refines is not None:
            if concept_1.refines == concept_2.concept_ref:
                return True
            # Cross-package refines: resolve the aliased ref and compare concept_refs
            if QualifiedRef.has_cross_package_prefix(concept_1.refines) and concept_resolver is not None:
                resolved = concept_resolver(concept_1.refines)
                if resolved is not None and resolved.concept_ref == concept_2.concept_ref:
                    return True

        # If both concepts refine the same concept, they are compatible — unless the wanted one is a native.
        # A native is reached only through its own lineage: a concept beside `native.Markdown`, refining
        # `native.Text` as it does, is a text but not a Markdown.
        if concept_1.refines is not None and concept_2.refines is not None and not cls.is_native_concept(concept=concept_2):
            refines_1 = concept_1.refines
            refines_2 = concept_2.refines
            # Resolve cross-package refines through the resolver
            if concept_resolver is not None:
                if QualifiedRef.has_cross_package_prefix(refines_1):
                    resolved_1 = concept_resolver(refines_1)
                    if resolved_1 is not None:
                        refines_1 = resolved_1.concept_ref
                if QualifiedRef.has_cross_package_prefix(refines_2):
                    resolved_2 = concept_resolver(refines_2)
                    if resolved_2 is not None:
                        refines_2 = resolved_2.concept_ref
            if refines_1 == refines_2:
                return True

        return False

    def render_concept_representation(
        self,
        *,
        structure_class: type[StuffContent],
        output_format: ConceptRepresentationFormat,
        multiplicity: VariableMultiplicity | None = None,
        max_fields: int | None = None,
        schema_generator: type[GenerateJsonSchema] = PublishedJsonSchema,
    ) -> tuple[dict[str, Any], set[str]]:
        """Render a representation for this concept.

        Args:
            structure_class: This concept's already-resolved structure class. Passed in rather than
                looked up: turning `structure_class_name` into a type is a registry read, and the
                caller's provider is the only thing that knows *which* registry to read.
            output_format: The format to generate (JSON, PYTHON, or SCHEMA)
            multiplicity: The declared multiplicity: None for a single item, True for a
                variable-length list, an int for a fixed count. A list-shaped multiplicity wraps
                the content in a list/array, and a fixed count reaches the SCHEMA render as
                `minItems`/`maxItems` bounds.
            max_fields: For the JSON and PYTHON formats, the most fields the example renders before a nested class
                is named rather than expanded (`ConceptRepresentationGenerator`); `None` expands every nested class.
                The SCHEMA render ignores it.
            schema_generator: For the SCHEMA format, the JSON Schema generator: the default states the content
                class as the runtime holds it, less its fields marked `exclude=True`, and `CallerInputJsonSchema` states what a caller sends.
                The JSON and PYTHON formats ignore it.

        Returns:
            Tuple of (representation dict, imports_needed set)
            - For JSON: content is a dict (or list of dicts when multiple)
            - For Python: content is a class instantiation string (wrapping handled by caller)
            - For SCHEMA: content is a JSON Schema dict (or array schema when multiple)
        """
        match output_format:
            case ConceptRepresentationFormat.SCHEMA:
                return self._render_schema_representation(
                    structure_class=structure_class, multiplicity=multiplicity, schema_generator=schema_generator
                )
            case ConceptRepresentationFormat.JSON | ConceptRepresentationFormat.PYTHON:
                generator = ConceptRepresentationGenerator(output_format, max_fields=max_fields)
                # For inputs, we only want required fields (not optional ones)
                result = generator.generate_representation(self.concept_ref, structure_class=structure_class, include_optional=False)

                # If multiple and JSON format, wrap content in a list
                # For Python format, the caller handles wrapping since content is a string
                if is_multiple_multiplicity(multiplicity=multiplicity) and output_format == ConceptRepresentationFormat.JSON:
                    result["content"] = [result["content"]]

                return result, generator.imports_needed

    def render_structureless_representation(
        self,
        *,
        output_format: ConceptRepresentationFormat,
        multiplicity: VariableMultiplicity | None = None,
    ) -> tuple[dict[str, Any], set[str]]:
        """Render a representation for a concept that declares no structure class (`native.Anything`).

        The SCHEMA arm publishes the concept's identity annotations (`title` = concept ref,
        `description` = authored description) and one constraint: the value is not an array and
        not null. An untyped vehicle takes any other JSON value, but a list is the multiplicity's
        to express (`Anything[]`), never a single value's, and null is never an input. The
        multiplicity wraps exactly as for class-backed concepts, so every item of `Anything[]`
        carries the same exclusion. The JSON arm renders the empty mapping `{}` — the escape
        hatch's only honest example value. PYTHON is refused: there is no class to instantiate.

        Returns:
            Tuple of (representation dict with "concept" and "content" keys, empty imports set)

        Raises:
            ConceptValueError: When `output_format` is PYTHON.
        """
        match output_format:
            case ConceptRepresentationFormat.SCHEMA:
                json_schema: dict[str, Any] = {
                    "title": self.concept_ref,
                    "description": self.description,
                    "not": {"type": ["array", "null"]},
                }
                content = self._wrap_schema_for_multiplicity(json_schema=json_schema, multiplicity=multiplicity)
                return {"concept": self.concept_ref, "content": content}, set()
            case ConceptRepresentationFormat.JSON:
                json_content: dict[str, Any] | list[dict[str, Any]] = [{}] if is_multiple_multiplicity(multiplicity=multiplicity) else {}
                return {"concept": self.concept_ref, "content": json_content}, set()
            case ConceptRepresentationFormat.PYTHON:
                msg = f"Concept '{self.concept_ref}' declares no structure class, so it has no Python representation"
                raise ConceptValueError(msg).with_error_code(CoreCode.REQUEST_UNSUPPORTED)

    def _render_schema_representation(
        self,
        *,
        structure_class: type[StuffContent],
        multiplicity: VariableMultiplicity | None,
        schema_generator: type[GenerateJsonSchema],
    ) -> tuple[dict[str, Any], set[str]]:
        """Render JSON Schema for this concept.

        Args:
            structure_class: This concept's already-resolved structure class.
            multiplicity: None for a single item, True for a variable-length list, an int for a
                fixed count. A list-shaped multiplicity wraps the schema in an array type, and a
                fixed count adds `minItems`/`maxItems` bounds on the array.
            schema_generator: Pydantic's JSON Schema generator, which says which position the
                content class is read at (see `render_concept_representation`).

        Returns:
            Tuple of (representation dict with JSON Schema content, empty set)
            The dict has "concept" and "content" keys where content is the JSON Schema.
        """
        json_schema = json_schema_of(model_class=structure_class, schema_generator=schema_generator)
        # The concept's identity and authored description are facts of the concept, not of its
        # (possibly shared) structure class, so they are injected on the object schema at the
        # render: `title` is the concept ref, `description` the concept's authored description.
        json_schema["title"] = self.concept_ref
        json_schema["description"] = self.description
        content = self._wrap_schema_for_multiplicity(json_schema=json_schema, multiplicity=multiplicity)
        return {"concept": self.concept_ref, "content": content}, set()

    @classmethod
    def _wrap_schema_for_multiplicity(
        cls,
        *,
        json_schema: dict[str, Any],
        multiplicity: VariableMultiplicity | None,
    ) -> dict[str, Any]:
        """Wrap a rendered item schema per the declared multiplicity.

        A list-shaped multiplicity wraps the schema in an array type (the concept identity stays
        on `items`), and a fixed count adds `minItems`/`maxItems` bounds on the array.
        """
        if not is_multiple_multiplicity(multiplicity=multiplicity):
            return json_schema
        array_schema: dict[str, Any] = {
            "type": "array",
            "items": json_schema,
        }
        item_count = fixed_item_count(multiplicity=multiplicity)
        if item_count is not None:
            array_schema["minItems"] = item_count
            array_schema["maxItems"] = item_count
        return array_schema
