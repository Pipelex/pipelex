from typing import Any

from pydantic import BaseModel, Field, SerializerFunctionWrapHandler, model_serializer

from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.concept_provider_abstract import ConceptProviderAbstract
from pipelex.core.concepts.concept_representation_generator import ConceptRepresentationFormat
from pipelex.core.concepts.file_format_fields import FileFormatField
from pipelex.core.pipes.variable_multiplicity import (
    PresenceMarker,
    VariableMultiplicity,
    format_concept_with_multiplicity,
    is_multiple_multiplicity,
)


class StuffSpec(BaseModel):
    concept: Concept
    multiplicity: VariableMultiplicity | None = None
    presence: PresenceMarker = PresenceMarker.PLAIN
    contract_facts: dict[str, Any] = Field(default_factory=dict)
    """The contract facts an expanded input slot authors, empty elsewhere: its constraints are enforced on the caller's
    value at the run's input gate, and every fact is stated in the slot's input JSON Schema."""
    choice_values: list[str] | None = None
    """The option values of an input slot's `choices`, which its value must be one of, `None` when it declares none."""
    hints: dict[str, str] | None = None
    """The intent hints an expanded input slot authors, `None` elsewhere. Non-normative: nothing on the execution path reads
    them. They ride the runtime spec only so the run's graph states them, in its pipe registry (D12)."""
    file_formats: list[str] | None = None
    """The effective file formats of a file-valued site, `None` when it has none: an input slot's own `file_formats`, else its
    concept's, resolved along `refines`; an output's, its concept's. Normative: the input gate checks a caller's file against
    an input's, and an operator checks the file it produces against its output's (spec: mthds-format.md, "File Formats")."""
    file_format_fields: dict[str, FileFormatField] | None = None
    """The fields of the site's structured concept that lead to a file with file formats, `None` when none does, each resolved
    in the namespace of the concept declaring it when the library loaded (`pipelex.core.concepts.file_format_fields`).
    Normative, as `file_formats` is, and carried here so a check in another process reads it without the concept's
    structure, which never travels. Never stated in the run's graph, whose concept registry states each field's formats."""

    @model_serializer(mode="wrap")
    def serialize_without_absent_hints(self, handler: SerializerFunctionWrapHandler):
        """Absent hints and file formats are absent members, never `null`, so a slot that states neither serializes as it did
        before they were carried. The return is deliberately unannotated, as on `ConceptBlueprint`.
        """
        dumped: dict[str, Any] = handler(self)
        for key in ("hints", "file_formats", "file_format_fields"):
            if dumped.get(key) is None:
                dumped.pop(key, None)
        return dumped

    def is_multiple(self) -> bool:
        return is_multiple_multiplicity(multiplicity=self.multiplicity)

    def to_bundle_representation(self, *, relative_to_domain: str | None = None) -> str:
        """Render this spec as a bundle ref string (concept + multiplicity + presence marker).

        When ``relative_to_domain`` is given, the concept renders the way an author in that
        domain would write it: bare code when the concept is native or lives in that domain,
        qualified ``domain.Code`` otherwise. Without it, the concept ref is always qualified.
        """
        if relative_to_domain is None:
            concept_ref = self.concept.concept_ref
        elif self.concept.domain_code == relative_to_domain:
            concept_ref = self.concept.code
        else:
            concept_ref = self.concept.simple_concept_ref
        return format_concept_with_multiplicity(
            concept_ref,
            multiplicity=self.multiplicity,
            presence=self.presence,
        )

    def render_stuff_spec(
        self, *, concept_provider: ConceptProviderAbstract, output_format: ConceptRepresentationFormat, max_fields: int | None
    ) -> dict[str, Any]:
        """Render a representation of this stuff spec.

        The JSON and PYTHON formats write an example of the shape, which every caller bounds with `max_fields`, read
        from `[interpreter.method_limits] max_expected_shape_fields` (`expected_shape_field_budget`): past it, a nested
        class is named, `ClassName(...)`, rather than expanded, so a concept whose fields each hold several fields of the
        next one never makes an inputs template, an output rendering or a refused input's message write an example of
        every combination. The SCHEMA format refers to each class once, by its definition, and ignores the bound. The
        bound is a required argument rather than read here because this module sits below the configuration's imports.

        Args:
            concept_provider: Resolves this spec's concept into its structure class, so a caller
                states which library it means instead of every renderer reaching for one. Unused
                on the structureless arm below, which resolves nothing.
            output_format: The format to generate (JSON, PYTHON, or SCHEMA)
            max_fields: For the JSON and PYTHON formats, the most fields the example renders before a nested class is
                named rather than expanded; `None` expands every nested class, which only a SCHEMA render may pass.

        Returns:
            Dictionary with concept and content structure,
            wrapped in a list if multiplicity indicates multiple items.
        """
        if not self.concept.declares_a_structure_class:
            # `native.Anything` deliberately has no structure class: asking the provider for one
            # is a category error, not a missing registration — render structureless instead.
            json_value, _ = self.concept.render_structureless_representation(
                output_format=output_format,
                multiplicity=self.multiplicity,
            )
            return json_value
        json_value, _ = self.concept.render_concept_representation(
            structure_class=concept_provider.get_structure_class(concept=self.concept),
            output_format=output_format,
            multiplicity=self.multiplicity,
            max_fields=max_fields,
        )
        return json_value
