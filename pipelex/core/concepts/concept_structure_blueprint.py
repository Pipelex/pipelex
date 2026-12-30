import keyword
from datetime import date, datetime, time
from enum import StrEnum
from typing import Annotated, Any, Self

from pydantic import (
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    ValidationInfo,
    WithJsonSchema,
    field_validator,
    model_serializer,
    model_validator,
)

from pipelex.core.concepts.choice_options import ChoiceOptionValue, choice_values, parse_choices
from pipelex.core.concepts.contract_fact_blueprint import ContractFactsBlueprint, drop_absent_members, raise_first_finding
from pipelex.core.concepts.validation import is_concept_ref_or_code_valid
from pipelex.language.contract_facts import (
    CONTRACT_FACT_KEY_NAMES,
    NUMERIC_BOUND_KEYS,
    ContractFactFinding,
    ContractFactReason,
    FactSiteType,
    applicability_findings,
    contradiction_findings,
    value_findings,
)
from pipelex.language.file_formats import FILE_FORMATS_KEY, not_a_file_site_message
from pipelex.system.pipe_run_param_key import PipeRunParamKey
from pipelex.tools.jinja2.jinja2_parsing import are_authored_templates_trusted

# Reserved field names that cannot be used in concept structures
# These are either Pydantic BaseModel reserved attributes or internal metadata fields
RESERVED_FIELD_NAMES = frozenset(
    [
        # Pipe run parameter keys (from PipeRunParamKey enum)
        *PipeRunParamKey.value_list(),
        # Pydantic BaseModel reserved attributes
        "model_config",
        "model_fields",
        "model_computed_fields",
        "model_dump",
        "model_dump_json",
        "model_validate",
        "model_validate_json",
        "model_copy",
        "model_fields_set",
        "model_extra",
        # Internal metadata fields (with underscore prefix)
        "_stuff_name",
        "_content_class",
        "_concept_code",
        "_stuff_code",
        "_content",
    ]
)


class ConceptStructureBlueprintFieldType(StrEnum):
    TEXT = "text"
    LIST = "list"
    DICT = "dict"
    INTEGER = "integer"
    BOOLEAN = "boolean"
    NUMBER = "number"
    DATE = "date"
    DATETIME = "datetime"
    TIME = "time"
    CONCEPT = "concept"


# The sentinel a nested type name (a list's `item_type`, a dict's `value_type`) carries for a value whose type is
# genuinely unspecified. Native expansion writes it where a dict's values are untyped, since a dict requires a value type.
ANY_NESTED_FIELD_TYPE = "Any"

# Every name a nested type position admits: a field type, or the `Any` sentinel. Anything else is refused at load, because
# these names are authored text that a type projection quotes, and a free string there is how a line break reached the
# comment of an emitted Python module and turned the rest of the name into a statement of it.
NESTED_FIELD_TYPE_NAMES: tuple[str, ...] = (*(field_type.value for field_type in ConceptStructureBlueprintFieldType), ANY_NESTED_FIELD_TYPE)

# A nested type name as the JSON schema publishes it, so an editor flags the names the load refuses.
NestedFieldTypeName = Annotated[str, WithJsonSchema({"type": "string", "enum": list(NESTED_FIELD_TYPE_NAMES)})]


class FieldNameRefusal(StrEnum):
    """Why a concept structure refuses a name for a field, by the first rule it breaks."""

    # Not a Python identifier, or a Python keyword.
    NOT_AN_IDENTIFIER = "not_an_identifier"
    # One of `RESERVED_FIELD_NAMES`, an underscore-led pipe run parameter key included.
    RESERVED = "reserved"
    # Starts with an underscore, which is reserved for internal use.
    UNDERSCORE = "underscore"


def structure_field_name_refusal(*, field_name: str) -> FieldNameRefusal | None:
    """Why a concept structure refuses this name for a field, or `None` when it admits it.

    The one rule for a field name, which `ConceptBlueprint` applies to its `structure` keys: a Python
    identifier that is not a Python keyword, is none of `RESERVED_FIELD_NAMES` and does not start with
    an underscore. The rules are checked in that order, so a reserved name that starts with an
    underscore is refused as reserved. A name that elsewhere stands for a field, such as the key of a
    PipeJudge's `questions`, is held to the same rule.
    """
    if not field_name.isidentifier() or keyword.iskeyword(field_name):
        return FieldNameRefusal.NOT_AN_IDENTIFIER
    if field_name in RESERVED_FIELD_NAMES:
        return FieldNameRefusal.RESERVED
    if field_name.startswith("_"):
        return FieldNameRefusal.UNDERSCORE
    return None


def is_admitted_structure_field_name(*, field_name: str) -> bool:
    """Whether a concept structure admits this name for a field, by `structure_field_name_refusal`'s rule."""
    return structure_field_name_refusal(field_name=field_name) is None


def field_may_hold_nothing(*, required: bool, default_value: Any) -> bool:
    """Whether a structure field's value may hold nothing: by the standard's rule, only when it is neither `required` nor defaulted."""
    return not required and default_value is None


class ConceptStructureBlueprint(ContractFactsBlueprint):
    """One field of a concept's structure table. Unknown keys are rejected — the field table's
    keys are strict, exactly like an input slot table's; hint *content* stays lenient (unknown
    hint keys warn and are preserved, per intent-hints.md).

    A field may state contract facts about its value (`ContractFactsBlueprint`). A field typed by a field type is judged
    here, where its value class is known; a `concept` field's value class depends on the concept it names, which a field
    cannot resolve alone, so whether its facts apply is judged once the library's concepts are known
    (`pipelex.libraries.contract_fact_sites`), and only what holds whatever its class is judged here.
    """

    model_config = ConfigDict(extra="forbid")

    description: str
    type: ConceptStructureBlueprintFieldType | None = None
    # type=dict
    key_type: str | None = None
    value_type: NestedFieldTypeName | None = None
    # type=list
    item_type: NestedFieldTypeName | None = None
    # type=concept
    concept_ref: str | None = None
    item_concept_ref: str | None = None

    choices: list[ChoiceOptionValue] | None = Field(default=None)
    """The options of an enumeration field, each a string or an option table carrying words for people. An option table
    carrying `value` alone is read as its value's string (`parse_choices`)."""
    default_value: Any | None = None
    required: bool = Field(default=False)
    hints: dict[str, str] | None = None
    """MTHDS intent hints (spec: intent-hints.md) — non-normative presentation intent for this
    field as a site. Carried as authored through the crate; the site-over-concept merge is the
    consumer's. An empty table is equivalent to no hints and normalizes to absence."""

    @property
    def may_hold_nothing(self) -> bool:
        """Whether a value of this field may hold nothing, by `field_may_hold_nothing`."""
        return field_may_hold_nothing(required=self.required, default_value=self.default_value)

    @property
    def choice_values(self) -> list[str] | None:
        """The values the field's options declare, in declared order, or `None` for a field with no `choices`."""
        return choice_values(options=self.choices) if self.choices is not None else None

    @property
    def fact_site_type(self) -> FactSiteType | None:
        """The type a field typed by a field type holds, for its contract facts; `None` for a field of no value class
        (an enumeration, a `boolean`, a `list` or a `dict`) and for a `concept` field, whose class its concept decides.
        """
        if self.choices:
            return None
        match self.type:
            case ConceptStructureBlueprintFieldType.TEXT:
                return FactSiteType.TEXT
            case ConceptStructureBlueprintFieldType.INTEGER:
                return FactSiteType.INTEGER
            case ConceptStructureBlueprintFieldType.NUMBER:
                return FactSiteType.NUMBER
            case ConceptStructureBlueprintFieldType.DATE:
                return FactSiteType.DATE
            case ConceptStructureBlueprintFieldType.DATETIME:
                return FactSiteType.DATETIME
            case ConceptStructureBlueprintFieldType.TIME:
                return FactSiteType.TIME
            case (
                ConceptStructureBlueprintFieldType.LIST
                | ConceptStructureBlueprintFieldType.DICT
                | ConceptStructureBlueprintFieldType.BOOLEAN
                | ConceptStructureBlueprintFieldType.CONCEPT
                | None
            ):
                return None

    @property
    def is_concept_typed(self) -> bool:
        """Whether the field's value class is its concept's, decided once the library's concepts are known."""
        match self.type:
            case ConceptStructureBlueprintFieldType.CONCEPT:
                return not self.choices
            case (
                ConceptStructureBlueprintFieldType.TEXT
                | ConceptStructureBlueprintFieldType.LIST
                | ConceptStructureBlueprintFieldType.DICT
                | ConceptStructureBlueprintFieldType.INTEGER
                | ConceptStructureBlueprintFieldType.BOOLEAN
                | ConceptStructureBlueprintFieldType.NUMBER
                | ConceptStructureBlueprintFieldType.DATE
                | ConceptStructureBlueprintFieldType.DATETIME
                | ConceptStructureBlueprintFieldType.TIME
                | None
            ):
                return False

    @field_validator("choices", mode="before")
    @classmethod
    def read_choice_options(cls, choices: Any) -> Any:
        """Read the options into normal form, refusing a malformed option table (`parse_choices`)."""
        return parse_choices(raw=choices)

    @field_validator("hints", mode="after")
    @classmethod
    def normalize_empty_hints(cls, hints: dict[str, str] | None) -> dict[str, str] | None:
        # Sorted here so every serialization is canonical (spec: hints entries emitted sorted by
        # key); hint key order is not semantic, unlike structure-field order.
        return dict(sorted(hints.items())) if hints else None

    @model_serializer(mode="wrap")
    def serialize_without_absent_hints(self, handler: SerializerFunctionWrapHandler):
        """Absent hints are an absent member — never `null` (spec rule; keeps hint-free crate
        fingerprints byte-identical to before hints existed).

        The return is deliberately unannotated — see `ConceptBlueprint.serialize_without_absent_hints`:
        an annotation here becomes the model's serialization JSON Schema and erases its shape.
        """
        dumped: dict[str, Any] = handler(self)
        if dumped.get("hints") is None:
            dumped.pop("hints", None)
        # A contract fact the field does not author is an absent member too, so a library authoring none keeps its fingerprint.
        return drop_absent_members(dumped=dumped, keys=(*CONTRACT_FACT_KEY_NAMES, FILE_FORMATS_KEY))

    @field_validator("item_type", "value_type", mode="after")
    @classmethod
    def validate_nested_type_name(cls, nested_type_name: str | None, info: ValidationInfo) -> str | None:
        """Refuse a nested type name that is neither a field type nor the `Any` sentinel.

        A concept is never named here: a list of concepts is `item_type = "concept"` with its `item_concept_ref`. The
        name is quoted with `repr`, so a line break or a control character in it reads as its escape.
        """
        if nested_type_name is None or nested_type_name in NESTED_FIELD_TYPE_NAMES:
            return nested_type_name
        admitted = ", ".join(f"'{name}'" for name in NESTED_FIELD_TYPE_NAMES)
        msg = f"{info.field_name} {nested_type_name!r} is not a field type: use one of {admitted}"
        if info.field_name == "item_type":
            msg += ", and for a list of concepts item_type = 'concept' with its item_concept_ref"
        raise ValueError(msg)

    @field_validator("concept_ref", mode="before")
    @classmethod
    def validate_concept_ref(cls, concept_ref: str | None) -> str | None:
        if concept_ref is not None:
            if not is_concept_ref_or_code_valid(concept_ref_or_code=concept_ref):
                msg = f"Concept ref '{concept_ref}' must be a valid concept ref (domain.ConceptCode) or simply a concept code (PascalCase)"
                raise ValueError(msg)
        return concept_ref

    @field_validator("item_concept_ref", mode="before")
    @classmethod
    def validate_item_concept_ref(cls, item_concept_ref: str | None) -> str | None:
        if item_concept_ref is not None:
            if not is_concept_ref_or_code_valid(concept_ref_or_code=item_concept_ref):
                msg = f"Item concept ref '{item_concept_ref}' must be a valid concept ref (domain.ConceptCode) or simply a concept code (PascalCase)"
                raise ValueError(msg)
        return item_concept_ref

    @model_validator(mode="after")
    def validate_structure_blueprint(self) -> Self:
        """Validate the structure blueprint according to type rules."""
        # required + default_value contradict each other: a default's meaning is "applied when the
        # caller omits the field", which makes absence legal — the opposite of required (E3).
        if self.required and self.default_value is not None:
            msg = (
                f"A field cannot declare both required = true and a default_value: a default is applied when "
                f"the caller omits the field, which contradicts requiring it. Got default_value: {self.default_value!r}. "
                f"Drop `required` to keep the default, or drop `default_value` to keep the field required."
            )
            raise ValueError(msg)

        # If type is None (array), choices must not be None
        if self.type is None and not self.choices:
            msg = f"When type is None (array), choices must not be empty. Actual type: {self.type}, choices: {self.choices}"
            raise ValueError(msg)

        # If type is "dict", key_type and value_type must not be empty
        match self.type:
            case ConceptStructureBlueprintFieldType.DICT:
                if not self.key_type:
                    msg = f"When type is 'dict', key_type must not be empty. Actual key_type: {self.key_type}"
                    raise ValueError(msg)
                if self.key_type not in {"text", "str"}:
                    msg = f"When type is 'dict', key_type must be 'text'. Actual key_type: {self.key_type}"
                    raise ValueError(msg)
                if not self.value_type:
                    msg = f"When type is 'dict', value_type must not be empty. Actual value_type: {self.value_type}"
                    raise ValueError(msg)

            case ConceptStructureBlueprintFieldType.CONCEPT:
                # Validate concept type requires concept_ref
                if not self.concept_ref:
                    msg = "When type is 'concept', concept_ref must be set."
                    raise ValueError(msg)
                # Concept fields cannot have default values
                if self.default_value is not None:
                    msg = "default_value cannot be set for concept type (complex objects cannot have defaults)."
                    raise ValueError(msg)

            case ConceptStructureBlueprintFieldType.LIST:
                # Validate list of concepts requires item_concept_ref
                if self.item_type == "concept" and not self.item_concept_ref:
                    msg = "When item_type is 'concept', item_concept_ref must be set."
                    raise ValueError(msg)
                # item_concept_ref can only be set when item_type is 'concept'
                if self.item_concept_ref and self.item_type != "concept":
                    msg = f"item_concept_ref can only be set when item_type is 'concept'. Actual item_type: {self.item_type}"
                    raise ValueError(msg)

            case (
                ConceptStructureBlueprintFieldType.TEXT
                | ConceptStructureBlueprintFieldType.INTEGER
                | ConceptStructureBlueprintFieldType.BOOLEAN
                | ConceptStructureBlueprintFieldType.NUMBER
                | ConceptStructureBlueprintFieldType.DATE
                | ConceptStructureBlueprintFieldType.DATETIME
                | ConceptStructureBlueprintFieldType.TIME
                | None
            ):
                pass

        # Validate concept_ref can only be set when type is 'concept'
        if self.concept_ref and self.type != ConceptStructureBlueprintFieldType.CONCEPT:
            msg = f"'concept_ref' can only be set when type is 'concept'. Actual type: {self.type}"
            raise ValueError(msg)

        # Check when default_value is not None, type is not None (except for choice fields)
        if self.default_value is not None and self.type is None and not self.choices:
            msg = (
                f"When default_value is not None, type must be specified (unless choices are provided). Actual type: {self.type},"
                f"default_value: {self.default_value}, choices: {self.choices}"
            )
            raise ValueError(msg)

        # Check default_value type is the same as type
        if self.default_value is not None and self.type is not None:
            self._validate_default_value_type()

        # Check default_value is valid for choice fields
        if self.default_value is not None and self.type is None and self.choices:
            if self.default_value not in choice_values(options=self.choices):
                valid_choices = choice_values(options=self.choices)
                msg = f"default_value must be one of the valid choices. Got '{self.default_value}', valid choices: {valid_choices}"
                raise ValueError(msg)

        raise_first_finding(findings=self._file_formats_findings())
        raise_first_finding(findings=self._contract_fact_findings())
        return self

    def _file_formats_findings(self) -> list[ContractFactFinding]:
        """The fault of a `file_formats` on a field that cannot hold a file: any field but a `concept` field, a `list` field of
        files included, which states its formats on its item's concept. A `concept` field is judged once the library's
        concepts are known, since its concept decides whether it holds a file (`pipelex.libraries.contract_fact_sites`).
        """
        if self.file_formats is None or self.is_concept_typed:
            return []
        return [ContractFactFinding(FILE_FORMATS_KEY, ContractFactReason.INAPPLICABLE, not_a_file_site_message(site="a field"))]

    def _contract_fact_findings(self) -> list[ContractFactFinding]:
        """The faults of the field's contract facts that its blueprint alone can judge, in the order they are reported.

        A field typed by a field type is judged in full: which facts apply to its value class, whether a bound on an
        `integer` field is an integer, whether its facts contradict each other, and whether its examples and its default
        are valid values of it. A `concept` field is judged on what holds whatever its concept's class: two lower or two
        upper bounds, an empty range, and lengths that cross. A concept holds any number, never only integers.

        The examples and the default are judged where the method is loaded and validated: a build from a crate already
        validated (`trusting_authored_templates`) skips that judgment, which searches each of them for the field's `pattern`.
        """
        facts = self.contract_facts
        if not facts:
            return []
        if self.is_concept_typed:
            return contradiction_findings(facts=facts, is_integer=False)
        site_type = self.fact_site_type
        findings = applicability_findings(facts=facts, value_class=site_type.value_class if site_type else None, is_slot=False, has_choices=False)
        if findings or site_type is None:
            return findings
        if site_type.is_integer:
            for key in NUMERIC_BOUND_KEYS:
                bound = facts.get(key)
                if bound is not None and not isinstance(bound, int):
                    findings.append(
                        ContractFactFinding(key, ContractFactReason.MALFORMED, f"'{key}' on an integer field must be an integer, got {bound!r}")
                    )
            if findings:
                return findings
        findings = contradiction_findings(facts=facts, is_integer=site_type.is_integer)
        if findings or are_authored_templates_trusted():
            return findings
        return value_findings(facts=facts, site_type=site_type, default_value=self.default_value)

    def _validate_default_value_type(self) -> None:
        if self.type is None or self.default_value is None:
            return

        match self.type:
            case ConceptStructureBlueprintFieldType.TEXT:
                if not isinstance(self.default_value, str):
                    self._raise_type_mismatch_error(expected_type_name="str", actual_type_name=type(self.default_value).__name__)
            case ConceptStructureBlueprintFieldType.INTEGER:
                if not isinstance(self.default_value, int):
                    self._raise_type_mismatch_error(expected_type_name="int", actual_type_name=type(self.default_value).__name__)
            case ConceptStructureBlueprintFieldType.BOOLEAN:
                if not isinstance(self.default_value, bool):
                    self._raise_type_mismatch_error(expected_type_name="bool", actual_type_name=type(self.default_value).__name__)
            case ConceptStructureBlueprintFieldType.NUMBER:
                if not isinstance(self.default_value, (int, float)):
                    self._raise_type_mismatch_error(expected_type_name="number (int or float)", actual_type_name=type(self.default_value).__name__)
            case ConceptStructureBlueprintFieldType.LIST:
                if not isinstance(self.default_value, list):
                    self._raise_type_mismatch_error(expected_type_name="list", actual_type_name=type(self.default_value).__name__)
            case ConceptStructureBlueprintFieldType.DICT:
                if not isinstance(self.default_value, dict):
                    self._raise_type_mismatch_error(expected_type_name="dict", actual_type_name=type(self.default_value).__name__)
            case ConceptStructureBlueprintFieldType.DATE:
                # A calendar date, not a datetime: datetime is a subclass of date, so reject it explicitly
                # (a datetime default would carry a time the `date` field silently drops).
                if not isinstance(self.default_value, date) or isinstance(self.default_value, datetime):
                    self._raise_type_mismatch_error(expected_type_name="date", actual_type_name=type(self.default_value).__name__)
            case ConceptStructureBlueprintFieldType.DATETIME:
                if not isinstance(self.default_value, datetime):
                    self._raise_type_mismatch_error(expected_type_name="datetime", actual_type_name=type(self.default_value).__name__)
            case ConceptStructureBlueprintFieldType.TIME:
                if not isinstance(self.default_value, time):
                    self._raise_type_mismatch_error(expected_type_name="time", actual_type_name=type(self.default_value).__name__)
            case ConceptStructureBlueprintFieldType.CONCEPT:
                # CONCEPT type cannot have default values, this is already validated in validate_structure_blueprint
                # This case is here for exhaustiveness
                pass

    def _raise_type_mismatch_error(self, *, expected_type_name: str, actual_type_name: str) -> None:
        msg = f"default_value type mismatch: expected {expected_type_name} for type '{self.type}', but got {actual_type_name}"
        raise ValueError(msg)
