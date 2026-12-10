"""The meaning facts a concept states, as a GraphSpec's concept registry carries them.

A method already says a good deal about what its values mean, beyond their structure: a concept's intent hints, its
unit and its file formats, and, for each field of its structure, the field's hints, its unit and the words of its choice options. The
GraphSpec's `concept_registry` carries those facts so a renderer reads them rather than reconstructing them from the
method's text (`docs/under-the-hood/execution-graph-tracing.md`, "The Registries' Meaning Facts").

The invariant every model here keeps: a member is absent when the method states nothing for it, never `null`, never an
empty table and never an empty list, so a method that states no hint, no unit and no choice produces exactly the
GraphSpec it produced before these facts were carried. Each model drops its absent members when it serializes, and
`ConceptMeaningFacts.make` returns `None` rather than a model holding nothing.
"""

from collections.abc import Mapping, Sequence
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, SerializerFunctionWrapHandler, model_serializer

from pipelex.core.concepts.choice_options import ChoiceOptionValue
from pipelex.language.contract_facts import Tone


def _without_absent_members(*, dumped: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in dumped.items() if value is not None}


class ChoiceOptionFacts(BaseModel):
    """One option of a field's `choices`, as the registry carries it: its value, and each word the method gives it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    value: str
    label: str | None = None
    description: str | None = None
    tone: Tone | None = Field(default=None, strict=False)

    @classmethod
    def make_from_option(cls, *, option: ChoiceOptionValue) -> Self:
        """The option whichever form wrote it: a string is its value alone, an option table its value and its words."""
        if isinstance(option, str):
            return cls(value=option)
        return cls(value=option.value, label=option.label, description=option.description, tone=option.tone)

    @model_serializer(mode="wrap")
    def serialize_without_absent_words(self, handler: SerializerFunctionWrapHandler):
        """A word the method does not give is an absent member. The return is deliberately unannotated, as on `ConceptBlueprint`."""
        return _without_absent_members(dumped=handler(self))


class ConceptFieldFacts(BaseModel):
    """The meaning facts one field of a concept's structure states."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    hints: dict[str, str] | None = None
    """The field's own hints table, as the method writes it."""
    unit: str | None = None
    """The field's unit as resolved for the field: its own `unit`, else the unit of the concept a `concept` field holds."""
    file_formats: list[str] | None = None
    """The field's effective file formats: its own `file_formats`, else those of the concept a `concept` field holds."""
    choices: list[ChoiceOptionFacts] | None = None
    """The field's options in declared order, present whenever the field declares `choices`."""

    @classmethod
    def make(
        cls,
        *,
        hints: Mapping[str, str] | None,
        unit: str | None,
        choices: Sequence[ChoiceOptionValue] | None,
        file_formats: Sequence[str] | None = None,
    ) -> Self | None:
        """The facts of a field, or `None` when the field states none of them."""
        if not hints and unit is None and choices is None and file_formats is None:
            return None
        return cls(
            hints=dict(hints) if hints else None,
            unit=unit,
            file_formats=list(file_formats) if file_formats is not None else None,
            choices=[ChoiceOptionFacts.make_from_option(option=option) for option in choices] if choices is not None else None,
        )

    @model_serializer(mode="wrap")
    def serialize_without_absent_facts(self, handler: SerializerFunctionWrapHandler):
        """A fact the field does not state is an absent member. The return is deliberately unannotated, as on `ConceptBlueprint`."""
        return _without_absent_members(dumped=handler(self))


class ConceptMeaningFacts(BaseModel):
    """The meaning facts a concept states, the members its `concept_registry` entry gains beside its existing ones."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    hints: dict[str, str] | None = None
    """The concept's own hints table, as the method writes it."""
    unit: str | None = None
    """The concept's unit as the engine resolves it: declared on the concept, or inherited along `refines`, nearer winning."""
    file_formats: list[str] | None = None
    """The concept's effective file formats: declared on the concept, or inherited along `refines`, the nearer list winning
    whole, in declared order."""
    fields: dict[str, ConceptFieldFacts] | None = None
    """By structure field name, in declaration order, an entry for each field that states at least one fact."""

    @classmethod
    def make(
        cls,
        *,
        hints: Mapping[str, str] | None,
        unit: str | None,
        fields: Mapping[str, ConceptFieldFacts | None] | None,
        file_formats: Sequence[str] | None = None,
    ) -> Self | None:
        """The facts of a concept, or `None` when it states none: a field stating nothing is left out of `fields`."""
        stated_fields = {field_name: field_facts for field_name, field_facts in (fields or {}).items() if field_facts is not None}
        if not hints and unit is None and file_formats is None and not stated_fields:
            return None
        return cls(
            hints=dict(hints) if hints else None,
            unit=unit,
            file_formats=list(file_formats) if file_formats is not None else None,
            fields=stated_fields or None,
        )

    @model_serializer(mode="wrap")
    def serialize_without_absent_facts(self, handler: SerializerFunctionWrapHandler):
        """A fact the concept does not state is an absent member. The return is deliberately unannotated, as on `ConceptBlueprint`."""
        return _without_absent_members(dumped=handler(self))

    def registry_members(self) -> dict[str, Any]:
        """The members this concept's `concept_registry` entry gains, as JSON: only those the method states."""
        return self.model_dump(mode="json")
