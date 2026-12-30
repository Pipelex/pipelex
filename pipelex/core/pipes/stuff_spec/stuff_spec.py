from collections.abc import Mapping
from typing import Any, Final, cast

from pydantic import (
    BaseModel,
    Field,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    field_serializer,
    field_validator,
    model_serializer,
    model_validator,
)
from pydantic.json_schema import GenerateJsonSchema
from typing_extensions import Self

from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.concept_provider_abstract import ConceptProviderAbstract
from pipelex.core.concepts.concept_representation_generator import ConceptRepresentationFormat
from pipelex.core.concepts.file_format_fields import FileFormatField
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.concepts.published_shape import PublishedJsonSchema
from pipelex.core.pipes.variable_multiplicity import (
    AuthoredPresence,
    VariableMultiplicity,
    format_concept_with_multiplicity,
    is_multiple_multiplicity,
    normalize_variable_multiplicity,
)

STUFF_SPEC_GRAPH_CONTEXT: Final[Mapping[str, Any]] = {"is_for_graph": True}
"""The serialization context of a spec written into the run's graph, which leaves its `file_format_fields` out unwritten."""

# The members of the transport form of a site's file fields: each distinct node once, children before their parents, and the
# site's own fields as indexes into that list.
_FILE_FIELD_NODES: Final[str] = "nodes"
_FILE_FIELD_ROOT: Final[str] = "root"


def _encode_file_format_fields(*, file_format_fields: Mapping[str, FileFormatField]) -> dict[str, Any]:
    """The transport form of a site's file fields, each node written once however many fields share it.

    The tree shares subtrees in memory, a concept held by several fields being one node, so writing it out whole would
    repeat a node at every path reaching it, which a few concepts each holding the next one twice multiply at every level.
    """
    nodes: list[dict[str, Any]] = []
    index_by_node: dict[int, int] = {}

    def encode(*, node: FileFormatField) -> int:
        if (known_index := index_by_node.get(id(node))) is not None:
            return known_index
        entry: dict[str, Any] = {}
        if node.formats is not None:
            entry["formats"] = list(node.formats)
        if node.fields:
            entry["fields"] = {field_name: encode(node=child) for field_name, child in node.fields.items()}
        index_by_node[id(node)] = len(nodes)
        nodes.append(entry)
        return index_by_node[id(node)]

    root = {field_name: encode(node=node) for field_name, node in file_format_fields.items()}
    return {_FILE_FIELD_NODES: nodes, _FILE_FIELD_ROOT: root}


def _is_encoded_file_format_fields(*, value: Any) -> bool:
    """Whether `value` is the transport form: a written-out tree never holds a list under a field's name."""
    if not isinstance(value, dict):
        return False
    members = cast("dict[str, Any]", value)
    return set(members) == {_FILE_FIELD_NODES, _FILE_FIELD_ROOT} and isinstance(members[_FILE_FIELD_NODES], list)


def _decode_file_format_fields(*, encoded: dict[str, Any]) -> dict[str, FileFormatField]:
    """A site's file fields read back from their transport form, each node built once and shared again.

    Raises:
        ValueError: A node names a child that is not written before it, or the form is not one this module writes.
    """
    built: list[FileFormatField] = []
    for entry in encoded[_FILE_FIELD_NODES]:
        try:
            child_indexes: dict[str, Any] = dict(entry.get("fields") or {})
            formats = entry.get("formats")
        except (AttributeError, TypeError, ValueError) as exc:
            msg = "A node of a site's file fields must be an object whose fields name nodes"
            raise ValueError(msg) from exc
        children: dict[str, FileFormatField] = {}
        for field_name, child_index in child_indexes.items():
            if not isinstance(child_index, int) or not 0 <= child_index < len(built):
                msg = f"The node of field '{field_name}' of a site's file fields names a node not written before it"
                raise ValueError(msg)
            children[field_name] = built[child_index]
        built.append(FileFormatField(formats=formats, fields=children or None))
    root: dict[str, FileFormatField] = {}
    for field_name, node_index in dict(encoded[_FILE_FIELD_ROOT]).items():
        if not isinstance(node_index, int) or not 0 <= node_index < len(built):
            msg = f"Field '{field_name}' of a site's file fields names no written node"
            raise ValueError(msg)
        root[str(field_name)] = built[node_index]
    return root


class StuffSpec(BaseModel):
    concept: Concept
    multiplicity: VariableMultiplicity | None = None
    presence: AuthoredPresence = AuthoredPresence.PLAIN
    optional_items: bool = False
    """Whether the slot is written `X?[]`, an open list that may hold gaps in place of missing items. A slot declared `X[]`
    holds none: its reader is handed the items that exist (spec: mthds-format.md, "Lists With Gaps").

    On the spec validation derives for a stored value, as a batch's result, it says that the list may hold failed items, whose
    gaps are never left out in silence, so that the list has to be declared `X?[]` where it leaves a pipe. A list that may only
    have ordinary gaps is typed `X[]`, as which it may be given."""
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

    @field_validator("file_format_fields", mode="before")
    @classmethod
    def read_file_format_fields(cls, value: Any) -> Any:
        """Read the transport form back into the tree, its shared nodes shared again; anything else is left to the type."""
        if _is_encoded_file_format_fields(value=value):
            return _decode_file_format_fields(encoded=value)
        return value

    @field_serializer("file_format_fields", mode="plain")
    def write_file_format_fields(self, file_format_fields: dict[str, FileFormatField] | None, info: SerializationInfo):
        """Write the file fields in their transport form, each shared node once, and leave them out of the run's graph
        (`STUFF_SPEC_GRAPH_CONTEXT`) before anything is written. The return is deliberately unannotated, as on
        `ConceptBlueprint`.
        """
        if file_format_fields is None:
            return None
        context: Any = info.context
        if isinstance(context, Mapping) and cast("Mapping[str, Any]", context).get("is_for_graph"):
            return None
        return _encode_file_format_fields(file_format_fields=file_format_fields)

    @model_serializer(mode="wrap")
    def serialize_without_absent_hints(self, handler: SerializerFunctionWrapHandler):
        """Absent hints and file formats are absent members, never `null`, and `optional_items` is one unless it is true, so a
        slot that states none of them serializes as it did before they were carried. The return is deliberately unannotated, as on `ConceptBlueprint`.
        """
        dumped: dict[str, Any] = handler(self)
        for key in ("hints", "file_formats", "file_format_fields"):
            if dumped.get(key) is None:
                dumped.pop(key, None)
        if not dumped.get("optional_items"):
            dumped.pop("optional_items", None)
        return dumped

    @model_validator(mode="after")
    def check_optional_items_on_an_open_list(self) -> Self:
        """Only an open list with no marker of its own has optional items, the one form the reference grammar reads."""
        if self.optional_items and (self.multiplicity is not True or not self.presence.is_plain):
            msg = f"Only an open list may have optional items, got the multiplicity '{self.multiplicity}' and the presence '{self.presence}'"
            raise ValueError(msg)
        return self

    def is_multiple(self) -> bool:
        return is_multiple_multiplicity(multiplicity=self.multiplicity)

    def fulfils_as_one_item(self, *, list_spec: "StuffSpec") -> bool:
        """Whether one value of this spec fulfils the open list a controller declares as its output, by becoming its one item.

        This is the one question the output of a `PipeCondition` and of a `PipeSequence` asks beside `is_multiplicity_compatible`,
        whose answer stays strict and which every read keeps to itself. The load accepts what it says yes to, and the run wraps
        the same (`pipelex.pipe_controllers.one_item_list`), so neither can move without the other. It compares no concept.

        A fixed count is never fulfilled by one value. One `Anything` or `Dynamic` may be a list, which nothing knows before the run,
        so wrapping it could build a list of lists. A value that may be absent is not one item: an absence is not an empty list.

        Args:
            list_spec: The output the controller declares.
        """
        return (
            normalize_variable_multiplicity(multiplicity=list_spec.multiplicity) is True
            and not self.is_multiple()
            and not self.presence.is_optional
            and self.concept.code not in {NativeConceptCode.DYNAMIC, NativeConceptCode.ANYTHING}
        )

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
            optional_items=self.optional_items,
        )

    def render_stuff_spec(
        self,
        *,
        concept_provider: ConceptProviderAbstract,
        output_format: ConceptRepresentationFormat,
        max_fields: int | None,
        schema_generator: type[GenerateJsonSchema] = PublishedJsonSchema,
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
            schema_generator: For the SCHEMA format, the JSON Schema generator: the default states the content class as
                the runtime holds it, less its fields marked `exclude=True`, `CallerInputJsonSchema` what a caller sends. The other formats ignore it.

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
            schema_generator=schema_generator,
        )
        return json_value
