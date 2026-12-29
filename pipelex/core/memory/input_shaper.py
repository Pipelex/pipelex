"""Signature-driven input shaping (Smart Inputs).

The ``InputShaper`` interprets each provided input *top-down against the pipe's declared
signature* instead of bottom-up from the value's shape alone. A bare string becomes the declared
concept (a ``legal.Question``, not ``native.Text``); a bare number satisfies a ``Number``-refining
input; a bare dict validates against a structured concept; a bare object is the value of a ``JSON``
input; any JSON value fills a ``native.Anything`` input, held as the natural content for its JSON
type; a JSON list shapes element-wise into
``ListContent[declared]``; the ``{"concept", "content"}`` envelope stays as a compat-checked escape
hatch.

This module is the top-down *dispatch*: the actual content building reuses the existing primitives
(``StuffContentFactory`` / ``ConceptLibrary.is_compatible`` / the bottom-up ``StuffFactory``). The
new code decides which arm each value takes; it does not invent new content builders.

The D-numbered decisions cited below (D1-D11) are the Smart Inputs design's (L-260930-8fcfbe); the rules they produced
are documented for callers in ``docs/building-methods/pipes/provide-inputs.md``. The ``Anything`` and
``JSON`` arms follow the rulings R1-R11 of L-260902-10eb56.
"""

import datetime
import json
import math
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from mthds.protocol.absence import AbsenceDocument, is_absence_document
from mthds.protocol.pipeline_inputs import PipelineInputs, StuffContentOrData
from pydantic import ValidationError

from pipelex.base_exceptions import PipelexUnexpectedError
from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.concept_provider_abstract import ConceptProviderAbstract
from pipelex.core.concepts.concept_representation_generator import ConceptRepresentationFormat
from pipelex.core.concepts.exceptions import ConceptLibraryConceptNotFoundError
from pipelex.core.concepts.expected_shape_budget import expected_shape_field_budget
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.concepts.refused_search import refused_search_items_of
from pipelex.core.memory.absence import AbsenceKind, AbsenceRecord
from pipelex.core.memory.exceptions import (
    ExplicitConceptIncompatibleError,
    ListWhereSingularError,
    MissingItemRefusedError,
    MultiplicityCountMismatchError,
    NullInputError,
    StructureValidationError,
    UnknownInputNameError,
    WrongScalarKindError,
)
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.pipes.variable_multiplicity import VariableMultiplicity, fixed_item_count, is_multiple_multiplicity
from pipelex.core.stuffs.composite_content import CompositeContent
from pipelex.core.stuffs.exceptions import StuffContentFactoryError, StuffFactoryError
from pipelex.core.stuffs.gap_content import GapContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.stuff import DictStuff, Stuff
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.stuff_content_factory import StuffContentFactory
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.language.contract_facts import PatternSearchBudget, charging_pattern_searches_to
from pipelex.tools.typing.pydantic_utils import describe_exception_without_input, iter_located_validation_errors
from pipelex.tools.uri.uri_resolver import resolve_local_path_reference

if TYPE_CHECKING:
    from mthds.protocol.problem.models import ProblemItem

# The transcript natives, which the input form states as a plain `object` over their pinned fields (`input_form.py`),
# so a caller sends them bare: the shaper reads them top-down like a structured concept, and still takes the envelope.
_TOP_DOWN_OBJECT_NATIVES: tuple[NativeConceptCode, ...] = (
    NativeConceptCode.TRANSCRIPT,
    NativeConceptCode.TRANSCRIPT_SEGMENT,
)


class InputKind(StrEnum):
    """Which interpretation arm a declared input concept takes (D5).

    Resolved once per input from the *declared concept's* nature. ``ANYTHING`` is the structureless
    ``native.Anything``: it takes any JSON value but an array or a null, held as the natural content
    for the value's JSON type while the stuff keeps the declared concept (R1). ``JSON`` takes a JSON
    object as it is (R7). ``DYNAMIC`` is the bottom-up fallback used for ``Dynamic`` and the natives
    no arm reads top-down (Html, Page, TextAndImages, SearchResult, Composite, Choice, Rating): the shape-driven
    ``StuffFactory`` path reads the whole value there. Transcript and TranscriptSegment, which the input form states as a
    plain object, take the ``STRUCTURED`` arm, which reads that bare object top-down. Only a ``Dynamic`` input keeps
    whatever it builds; any other is compatibility-checked, and a value with no reading, or one read
    as a concept the input does not accept, is refused naming the input (R8).
    """

    TEXT = "text"
    NUMBER = "number"
    YES_NO = "yes_no"
    DATE = "date"
    TIME = "time"
    IMAGE = "image"
    DOCUMENT = "document"
    AUDIO = "audio"
    STRUCTURED = "structured"
    JSON = "json"
    ANYTHING = "anything"
    DYNAMIC = "dynamic"

    @property
    def is_structured(self) -> bool:
        """Whether this kind dispatches values top-down against a structured concept, a transcript native included."""
        match self:
            case InputKind.STRUCTURED:
                return True
            case (
                InputKind.TEXT
                | InputKind.NUMBER
                | InputKind.YES_NO
                | InputKind.DATE
                | InputKind.TIME
                | InputKind.IMAGE
                | InputKind.DOCUMENT
                | InputKind.AUDIO
                | InputKind.JSON
                | InputKind.ANYTHING
                | InputKind.DYNAMIC
            ):
                return False

    @property
    def reads_objects_literally(self) -> bool:
        """Whether a bare object is itself the value, rather than the fields of a declared structure.

        Such a kind cannot tell an item shaped like a ``{"concept", "content"}`` envelope from raw
        data, so an item of that shape in a bare list is refused rather than read either way (R10).
        """
        match self:
            case InputKind.JSON | InputKind.ANYTHING:
                return True
            case (
                InputKind.TEXT
                | InputKind.NUMBER
                | InputKind.YES_NO
                | InputKind.DATE
                | InputKind.TIME
                | InputKind.IMAGE
                | InputKind.DOCUMENT
                | InputKind.AUDIO
                | InputKind.STRUCTURED
                | InputKind.DYNAMIC
            ):
                return False


def _first_refused_field(*, validation_error: ValidationError, structure_class: type[StuffContent]) -> str | None:
    """The dotted path, inside the value, of the first field a structure's validation refused; ``None`` when it names none.

    The path names what the structure's schema names, a key of the value's own written as the placeholder, since such a
    key is the caller's data (see ``iter_located_validation_errors``).
    """
    located_errors = iter_located_validation_errors(validation_error=validation_error, validated_type=structure_class)
    first_error = next(located_errors, None)
    return first_error.location if first_error is not None else None


class InputShaper:
    """Turn a caller's provided inputs into a ``WorkingMemory``, interpreted against the signature."""

    @classmethod
    def shape(
        cls,
        pipeline_inputs: PipelineInputs,
        *,
        concept_provider: ConceptProviderAbstract,
        input_specs: InputStuffSpecs,
        search_scope: str | None = None,
        read_scope: str | None,
        inputs_base_dir: Path | None = None,
    ) -> WorkingMemory:
        """Shape every provided input against its declared ``StuffSpec`` and return a WorkingMemory.

        Args:
            pipeline_inputs: The caller-provided inputs (name -> value/envelope/object).
            concept_provider: Resolves concepts and answers compatibility questions. Injected rather
                than looked up so this module stays out of the method interpreter's import closure
                (see hub-layering); the caller holds the loaded method's library.
            input_specs: The entry pipe's declared inputs (name -> StuffSpec).
            search_scope: The entry pipe's own scope (its domain, `alias->domain` for a dependency
                entry pipe), preferred when resolving a bare envelope/object concept code.
            inputs_base_dir: Directory that bare *relative local* file paths resolve against (D3) —
                the inputs file's parent when the inputs were loaded from a file (threaded from the
                CLI). ``None`` (in-process / inline-JSON callers) leaves relative paths untouched
                (the CWD contract). Only bare strings in the file-ish and CSV arms are resolved; the
                ``{"url": ...}`` dict form is owned by the CLI's url-key walk.
            read_scope: The run's read scope, which a table read while shaping must satisfy: on a
                scoped run a CSV input, which is always a local file, is refused. ``None`` for an
                unscoped run. See :mod:`pipelex.tools.uri.uri_read_scope`.

        Raises:
            UnknownInputNameError: a provided name is not declared (D8).
            InputShapingError subclasses: a provided value cannot be shaped (D4).
        """
        cls._check_input_names(pipeline_inputs, input_specs=input_specs)
        working_memory = WorkingMemory(root={})
        for variable_name, value in pipeline_inputs.items():
            stuff_spec = input_specs.get_required_stuff_spec(variable_name=variable_name)
            # The pattern searches of one input's structured items share one budget, as the values of a slot do at the
            # input gate, besides the budget of the run's inputs the caller may have opened around the shaping.
            with charging_pattern_searches_to(budget=PatternSearchBudget.for_input()):
                stuff = cls._shape_with_gaps(
                    value=value,
                    concept_provider=concept_provider,
                    stuff_spec=stuff_spec,
                    variable_name=variable_name,
                    search_scope=search_scope,
                    read_scope=read_scope,
                    inputs_base_dir=inputs_base_dir,
                )
            working_memory.add_new_stuff(name=variable_name, stuff=stuff)
        return working_memory

    @classmethod
    def _check_input_names(cls, pipeline_inputs: PipelineInputs, *, input_specs: InputStuffSpecs) -> None:
        """Reject any provided name absent from the signature, up front (D8)."""
        declared_names = input_specs.declared_names
        declared_set = set(declared_names)
        for variable_name in pipeline_inputs:
            if variable_name not in declared_set:
                raise UnknownInputNameError.make(variable_name=variable_name, declared_names=declared_names)

    @classmethod
    def _shape_with_gaps(
        cls,
        *,
        value: Any,
        concept_provider: ConceptProviderAbstract,
        stuff_spec: StuffSpec,
        variable_name: str,
        search_scope: str | None,
        read_scope: str | None,
        inputs_base_dir: Path | None,
    ) -> Stuff:
        """Shape a value, reading the absence documents a list declared `X?[]` may carry in the slots of its missing items.

        Whatever form the list takes, a bare array, an envelope or a prebuilt `ListContent`, its gaps are taken out, the
        items that exist are shaped as if they were the whole list, and each gap goes back to its place. Every other list
        refuses a gap, and so does any input given an absence document in place of its list.

        Raises:
            MissingItemRefusedError: An absence document stands where the declaration takes none, or cannot be read.
        """

        def expected_shape() -> str:
            return cls._render_expected_shape(concept_provider=concept_provider, stuff_spec=stuff_spec)

        declared_concept_ref = stuff_spec.concept.concept_ref
        content = cls._content_of_explicit_form(value=value)
        if cls._is_gap(value=content) and stuff_spec.is_multiple():
            raise MissingItemRefusedError.make_for_whole_list(
                variable_name=variable_name, declared_concept_ref=declared_concept_ref, expected_shape=expected_shape()
            )
        item_values = cls._items_of_provided_list(content=content)
        gap_values = {idx: item for idx, item in enumerate(item_values) if cls._is_gap(value=item)} if item_values is not None else {}
        if item_values is None or not gap_values:
            return cls._shape_one(
                value,
                concept_provider=concept_provider,
                stuff_spec=stuff_spec,
                variable_name=variable_name,
                search_scope=search_scope,
                read_scope=read_scope,
                inputs_base_dir=inputs_base_dir,
            )
        gaps_by_index: dict[int, GapContent] = {}
        for idx, gap_value in gap_values.items():
            if not stuff_spec.optional_items:
                raise MissingItemRefusedError.make_for_item(
                    variable_name=variable_name, declared_concept_ref=declared_concept_ref, item_number=idx + 1, expected_shape=expected_shape()
                )
            try:
                reason = cls._reason_of_gap(value=gap_value)
            except ValidationError as exc:
                raise MissingItemRefusedError.make_for_unreadable_document(
                    variable_name=variable_name,
                    declared_concept_ref=declared_concept_ref,
                    item_number=idx + 1,
                    reason=describe_exception_without_input(exc=exc, validated_type=AbsenceDocument),
                    expected_shape=expected_shape(),
                ) from exc
            # To this run the caller left the item out, whatever an earlier run recorded, so the reason alone is kept.
            gaps_by_index[idx] = GapContent(record=AbsenceRecord(variable_name=variable_name, kind=AbsenceKind.NOT_PROVIDED, reason=reason))

        existing_values = [item for idx, item in enumerate(item_values) if idx not in gaps_by_index]
        names_a_concept = isinstance(value, DictStuff) or cls._is_envelope_dict(value)
        if not existing_values and not names_a_concept:
            return StuffFactory.make_stuff(
                concept=stuff_spec.concept, content=ListContent[StuffContent](items=list(gaps_by_index.values())), name=variable_name
            )
        shaped_stuff = cls._shape_one(
            cls._with_other_items(value=value, items=existing_values),
            concept_provider=concept_provider,
            stuff_spec=stuff_spec,
            variable_name=variable_name,
            search_scope=search_scope,
            read_scope=read_scope,
            inputs_base_dir=inputs_base_dir,
        )
        shaped_items = iter(cast("ListContent[StuffContent]", shaped_stuff.content).items)
        items: list[StuffContent] = [gaps_by_index[idx] if idx in gaps_by_index else next(shaped_items) for idx in range(len(item_values))]
        return shaped_stuff.model_copy(update={"content": ListContent[StuffContent](items=items)})

    @classmethod
    def _content_of_explicit_form(cls, *, value: Any) -> Any:
        """What an envelope or a `DictStuff` holds, or the value itself when it is neither."""
        if isinstance(value, DictStuff):
            return value.content
        if cls._is_envelope_dict(value):
            return cast("dict[str, Any]", value)["content"]
        return value

    @classmethod
    def _with_other_items(cls, *, value: Any, items: list[Any]) -> Any:
        """The provided list holding these items instead of its own, in the form it was provided in."""

        def in_the_form_of(*, content: Any) -> Any:
            # A prebuilt list says what it holds by its items alone, so one left with none is given as an empty array.
            return ListContent[StuffContent](items=items) if isinstance(content, ListContent) and items else items

        if isinstance(value, DictStuff):
            return value.model_copy(update={"content": in_the_form_of(content=value.content)})
        if cls._is_envelope_dict(value):
            envelope = cast("dict[str, Any]", value)
            return {"concept": envelope["concept"], "content": in_the_form_of(content=envelope["content"])}
        return in_the_form_of(content=value)

    @classmethod
    def _items_of_provided_list(cls, *, content: Any) -> list[Any] | None:
        """The items of a provided list, prebuilt or raw, or `None` for any other value."""
        if isinstance(content, ListContent):
            return list(cast("ListContent[StuffContent]", content).items)
        return cast("list[Any]", content) if isinstance(content, list) else None

    @classmethod
    def _is_gap(cls, *, value: Any) -> bool:
        """Whether a provided value marks a missing item: an absence document, or the gap of an earlier run's output."""
        return isinstance(value, GapContent) or is_absence_document(value)

    @classmethod
    def _reason_of_gap(cls, *, value: Any) -> str:
        """Why the item is missing: the reason of the first absence of the chain the caller sent.

        Raises:
            ValidationError: The document breaks a rule of the standard's absence document.
        """
        return value.reason if isinstance(value, GapContent) else AbsenceDocument.model_validate(value).origin.reason

    @classmethod
    def _shape_one(
        cls,
        value: Any,
        *,
        concept_provider: ConceptProviderAbstract,
        stuff_spec: StuffSpec,
        variable_name: str,
        search_scope: str | None,
        read_scope: str | None,
        inputs_base_dir: Path | None,
    ) -> Stuff:
        declared_concept = stuff_spec.concept

        # (D6) Explicit forms — a {"concept", "content"} envelope, a DictStuff, or a directly-provided
        # StuffContent/ListContent object — build bottom-up as today, then get compat-checked.
        if cls._is_explicit(value):
            return cls._shape_explicit(
                value,
                concept_provider=concept_provider,
                declared_concept=declared_concept,
                stuff_spec=stuff_spec,
                variable_name=variable_name,
                search_scope=search_scope,
                read_scope=read_scope,
            )

        # (D9) A top-level null is never a value — absence is expressed by omitting the key.
        if value is None:
            raise NullInputError.make(
                variable_name=variable_name,
                declared_concept_ref=declared_concept.concept_ref,
                expected_shape=cls._render_expected_shape(concept_provider=concept_provider, stuff_spec=stuff_spec),
            )

        # (D5) Bare value: dispatch on the declared concept's nature.
        input_kind = cls.resolve_input_kind(declared_concept, concept_provider=concept_provider)
        match input_kind:
            case InputKind.DYNAMIC:
                # The signature genuinely does not know how to shape this — hand the whole raw value
                # to the bottom-up factory (today's behavior, including its own list handling).
                try:
                    stuff = StuffFactory.make_stuff_from_stuff_content_or_data(
                        stuff_content_or_data=value,
                        concept_provider=concept_provider,
                        name=variable_name,
                        search_scope=search_scope,
                        read_scope=read_scope,
                    )
                except StuffFactoryError as exc:
                    # (R8) The factory's refusal names neither the input nor its declared concept, so it
                    # is re-raised naming both, with the factory's own message as the cause.
                    expected_shape = cls._render_expected_shape(concept_provider=concept_provider, stuff_spec=stuff_spec)
                    suggested_declaration = cls._declaration_suggested_for(value=value)
                    if suggested_declaration is None:
                        # Not a value without a reading: an empty list, or prebuilt contents the
                        # factory could not type. Its reason is the one the caller can act on.
                        raise StructureValidationError.make(
                            variable_name=variable_name,
                            declared_concept_ref=declared_concept.concept_ref,
                            reason=str(exc),
                            expected_shape=expected_shape,
                        ) from exc
                    if cls._is_content_of_declared_concept(
                        value=value, declared_concept=declared_concept, stuff_spec=stuff_spec, concept_provider=concept_provider
                    ):
                        raise StructureValidationError.make_for_content_without_its_envelope(
                            variable_name=variable_name,
                            declared_concept_ref=declared_concept.concept_ref,
                            provided_description=cls._describe_value(value),
                            expected_shape=expected_shape,
                        ) from exc
                    if cls._is_scalar_at_a_verdict_input(value=value, declared_concept=declared_concept, concept_provider=concept_provider):
                        raise StructureValidationError.make_for_scalar_at_a_verdict_input(
                            variable_name=variable_name,
                            declared_concept_ref=declared_concept.concept_ref,
                            provided_description=cls._describe_value(value),
                            expected_shape=expected_shape,
                        ) from exc
                    raise StructureValidationError.make_for_unreadable_bare_value(
                        variable_name=variable_name,
                        declared_concept_ref=declared_concept.concept_ref,
                        provided_description=cls._describe_value(value),
                        suggested_declaration=suggested_declaration,
                        expected_shape=expected_shape,
                    ) from exc
                if not NativeConceptCode.is_dynamic_concept(concept_code=declared_concept.code) and not concept_provider.is_compatible(
                    tested_concept=stuff.concept, wanted_concept=declared_concept
                ):
                    # The factory reads a bare value by its own shape alone, so a string at an input of a
                    # native read bottom-up builds a `Text`. Only a `Dynamic` input takes whatever it builds.
                    raise StructureValidationError.make_for_bare_value_of_another_concept(
                        variable_name=variable_name,
                        declared_concept_ref=declared_concept.concept_ref,
                        provided_description=cls._describe_value(value),
                        built_concept_ref=stuff.concept.concept_ref,
                        expected_shape=cls._render_expected_shape(concept_provider=concept_provider, stuff_spec=stuff_spec),
                    )
                return stuff
            case (
                InputKind.TEXT
                | InputKind.NUMBER
                | InputKind.YES_NO
                | InputKind.DATE
                | InputKind.TIME
                | InputKind.IMAGE
                | InputKind.DOCUMENT
                | InputKind.AUDIO
                | InputKind.STRUCTURED
                | InputKind.JSON
                | InputKind.ANYTHING
            ):
                content = cls._shape_with_multiplicity(
                    value,
                    concept_provider=concept_provider,
                    stuff_spec=stuff_spec,
                    input_kind=input_kind,
                    variable_name=variable_name,
                    search_scope=search_scope,
                    read_scope=read_scope,
                    inputs_base_dir=inputs_base_dir,
                    is_raw_data=False,
                )
                return StuffFactory.make_stuff(concept=declared_concept, content=content, name=variable_name)

    @classmethod
    def resolve_input_kind(cls, concept: Concept, *, concept_provider: ConceptProviderAbstract) -> InputKind:
        """Map a declared concept to its interpretation arm via ordered strict-compatibility checks (D5).

        ``strict=True`` means refinement / structural-equivalence only — a concept refining ``Number``
        matches ``NUMBER`` but an unrelated concept that merely shares a field does not.
        """
        if NativeConceptCode.is_dynamic_concept(concept_code=concept.code):
            return InputKind.DYNAMIC
        if not concept.declares_a_structure_class:
            # `native.Anything`: decided from the concept alone, since it has no class to resolve.
            return InputKind.ANYTHING

        ordered_natives: list[tuple[NativeConceptCode, InputKind]] = [
            (NativeConceptCode.YES_NO, InputKind.YES_NO),
            (NativeConceptCode.DATE, InputKind.DATE),
            (NativeConceptCode.TIME, InputKind.TIME),
            (NativeConceptCode.NUMBER, InputKind.NUMBER),
            (NativeConceptCode.IMAGE, InputKind.IMAGE),
            (NativeConceptCode.DOCUMENT, InputKind.DOCUMENT),
            (NativeConceptCode.AUDIO, InputKind.AUDIO),
            (NativeConceptCode.TEXT, InputKind.TEXT),
            (NativeConceptCode.JSON, InputKind.JSON),
        ]
        for native_code, input_kind in ordered_natives:
            wanted_concept = concept_provider.get_native_concept(native_concept=native_code)
            if concept_provider.is_compatible(tested_concept=concept, wanted_concept=wanted_concept, strict=True):
                return input_kind

        # A transcript, which the input form states as a plain object over its pinned fields, takes that bare object
        # top-down, as a structured concept does, so a caller following the form is not refused for lacking an envelope.
        for native_code in _TOP_DOWN_OBJECT_NATIVES:
            wanted_concept = concept_provider.get_native_concept(native_concept=native_code)
            if concept_provider.is_compatible(tested_concept=concept, wanted_concept=wanted_concept, strict=True):
                return InputKind.STRUCTURED

        # A user (non-native) concept whose structure is StructuredContent dispatches its dict
        # top-down. Everything else — the natives no arm reads top-down (Html/Page/TextAndImages/
        # SearchResult/Composite/Choice/Rating) — falls back to bottom-up building.
        if not Concept.is_native_concept(concept=concept):
            if issubclass(concept_provider.get_structure_class(concept=concept), StructuredContent):
                return InputKind.STRUCTURED
        return InputKind.DYNAMIC

    @classmethod
    def _peel_multiplicity(cls, multiplicity: VariableMultiplicity | None) -> tuple[bool, int | None]:
        """Peel a declared multiplicity into ``(is_list, fixed_count)`` (D2).

        Both halves are the shared projection, not a local re-derivation: ``[]`` is a variable list,
        ``[N]`` for ``N >= 2`` a fixed-count list carrying its count, and ``None`` — like ``[1]``, which
        is the single form with its count written out — is singular. Deriving it here again is exactly
        how this function once came to frame a ``[1]`` slot as a one-item list while the contract, the
        schema and the descriptor beside it all ruled it single.
        """
        return is_multiple_multiplicity(multiplicity=multiplicity), fixed_item_count(multiplicity=multiplicity)

    @classmethod
    def _shape_with_multiplicity(
        cls,
        value: Any,
        *,
        concept_provider: ConceptProviderAbstract,
        stuff_spec: StuffSpec,
        input_kind: InputKind,
        variable_name: str,
        search_scope: str | None,
        read_scope: str | None,
        inputs_base_dir: Path | None,
        is_raw_data: bool,
    ) -> StuffContent:
        """Peel the declared multiplicity (D2), then build the item content(s).

        ``is_raw_data`` is set when the value arrived as the content of an ``Anything`` envelope,
        which is raw data at every depth, so an envelope-shaped list item is read as an object
        there instead of being refused (R10's escape).
        """
        is_list, fixed_count = cls._peel_multiplicity(stuff_spec.multiplicity)

        # (D11) A declared structured LIST input accepts a table reference — a bare tabular path
        # string or the exact {"url": <tabular path>} wrapper — read row-wise into the declared
        # concept, tried BEFORE element-wise shaping so the bare string is not misread as one item.
        if is_list and input_kind.is_structured:
            csv_list_content = cls._try_shape_csv(
                value,
                concept_provider=concept_provider,
                stuff_spec=stuff_spec,
                variable_name=variable_name,
                inputs_base_dir=inputs_base_dir,
                read_scope=read_scope,
            )
            if csv_list_content is not None:
                if fixed_count is not None and len(csv_list_content.items) != fixed_count:
                    raise MultiplicityCountMismatchError.make(
                        variable_name=variable_name,
                        declared_concept_ref=stuff_spec.concept.concept_ref,
                        expected_count=fixed_count,
                        provided_count=len(csv_list_content.items),
                        expected_shape=cls._render_expected_shape(concept_provider=concept_provider, stuff_spec=stuff_spec),
                    )
                return csv_list_content

        if is_list:
            return cls._shape_list(
                value,
                concept_provider=concept_provider,
                stuff_spec=stuff_spec,
                input_kind=input_kind,
                variable_name=variable_name,
                fixed_count=fixed_count,
                search_scope=search_scope,
                read_scope=read_scope,
                inputs_base_dir=inputs_base_dir,
                is_raw_data=is_raw_data,
            )

        # Singular (no multiplicity, or a count of one). A list here is ambiguous — hard error (D2).
        if isinstance(value, list):
            raise ListWhereSingularError.make(
                variable_name=variable_name,
                declared_concept_ref=stuff_spec.concept.concept_ref,
                provided_description=cls._describe_value(value),
                provided_count=len(cast("list[Any]", value)),
                expected_shape=cls._render_expected_shape(concept_provider=concept_provider, stuff_spec=stuff_spec),
            )
        return cls._build_item_content(
            value,
            concept_provider=concept_provider,
            input_kind=input_kind,
            stuff_spec=stuff_spec,
            variable_name=variable_name,
            search_scope=search_scope,
            read_scope=read_scope,
            inputs_base_dir=inputs_base_dir,
        )

    @classmethod
    def _try_shape_csv(
        cls,
        value: Any,
        *,
        concept_provider: ConceptProviderAbstract,
        stuff_spec: StuffSpec,
        variable_name: str,
        inputs_base_dir: Path | None,
        read_scope: str | None,
    ) -> ListContent[StuffContent] | None:
        """Detect and read a table reference for a declared structured list input (D11).

        Only a bare string or the exact single-key ``{"url": <str>}`` wrapper is a candidate; the
        tabular-suffix / local-only gates live in ``StuffFactory.try_make_csv_list_content``, which
        returns ``None`` for a non-tabular reference so the caller falls through to normal
        element-wise shaping (a record dict with sibling keys stays a record). A bare relative
        path resolves against ``inputs_base_dir`` first, like the file-ish arm (D3).
        """
        url: str
        if isinstance(value, str):
            url = value
        elif isinstance(value, dict):
            value_dict = cast("dict[Any, Any]", value)
            url_candidate = value_dict.get("url")
            if set(value_dict.keys()) != {"url"} or not isinstance(url_candidate, str):
                return None
            url = url_candidate
        else:
            return None
        url = cls._resolve_local_path(url, inputs_base_dir=inputs_base_dir)
        return StuffFactory.try_make_csv_list_content(
            stuff_spec.concept, concept_provider=concept_provider, content={"url": url}, name=variable_name, read_scope=read_scope
        )

    @classmethod
    def _resolve_local_path(cls, url: str, *, inputs_base_dir: Path | None) -> str:
        """Resolve a bare local path against the inputs file's directory (D3).

        A leading ``~`` expands to the user's home first (so ``~/photo.jpg`` is an absolute home
        path, never joined onto ``inputs_base_dir``); a still-relative path then resolves against the
        base dir. Shared with the CLI's url-key walk via ``resolve_local_path_reference``.
        """
        return resolve_local_path_reference(url, base_dir=inputs_base_dir)

    @classmethod
    def _shape_list(
        cls,
        value: Any,
        *,
        concept_provider: ConceptProviderAbstract,
        stuff_spec: StuffSpec,
        input_kind: InputKind,
        variable_name: str,
        fixed_count: int | None,
        search_scope: str | None,
        read_scope: str | None,
        inputs_base_dir: Path | None,
        is_raw_data: bool,
    ) -> ListContent[StuffContent]:
        """Shape a declared-multiple input element-wise into a ListContent (D2)."""
        # A single bare value auto-wraps into a one-item list; an empty list stays empty (legal).
        item_values: list[Any] = cast("list[Any]", value) if isinstance(value, list) else [value]
        if fixed_count is not None and len(item_values) != fixed_count:
            raise MultiplicityCountMismatchError.make(
                variable_name=variable_name,
                declared_concept_ref=stuff_spec.concept.concept_ref,
                expected_count=fixed_count,
                provided_count=len(item_values),
                expected_shape=cls._render_expected_shape(concept_provider=concept_provider, stuff_spec=stuff_spec),
            )
        if input_kind.reads_objects_literally and not is_raw_data:
            # (R10) The envelope collision rule of D6 applies at the top of a slot only, so an item
            # shaped like an envelope would otherwise be taken as a raw object here, one spelling
            # meaning two things depending on where it sits.
            for item_value in item_values:
                if cls._is_envelope_dict(item_value):
                    raise cls._wrong_kind(
                        concept_provider=concept_provider,
                        stuff_spec=stuff_spec,
                        variable_name=variable_name,
                        expected_kind=(
                            'a plain value for each list item, not an item shaped like a {"concept", "content"} envelope '
                            "(to type a list, wrap the whole list in one envelope instead)"
                        ),
                        value=item_value,
                    )
        items = [
            cls._build_item_content(
                item_value,
                concept_provider=concept_provider,
                input_kind=input_kind,
                stuff_spec=stuff_spec,
                variable_name=variable_name,
                search_scope=search_scope,
                read_scope=read_scope,
                inputs_base_dir=inputs_base_dir,
            )
            for item_value in item_values
        ]
        return ListContent(items=items)

    @classmethod
    def _build_item_content(
        cls,
        value: Any,
        *,
        concept_provider: ConceptProviderAbstract,
        input_kind: InputKind,
        stuff_spec: StuffSpec,
        variable_name: str,
        search_scope: str | None,
        read_scope: str | None,
        inputs_base_dir: Path | None,
    ) -> StuffContent:
        """Build one item's ``StuffContent`` from a value, dispatched on the declared kind (D5).

        A list item that is itself an already-built ``StuffContent`` keeps today's behavior — it is
        built bottom-up (its concept inferred from its class) and D6-compat-checked against the
        declared item concept — so a ``list[StuffContent]`` (e.g. ``[Question(...), Question(...)]``)
        shapes just like the wrapped ``ListContent`` object form. Every other item is a bare value:
        each arm converts it into the canonical shape the declared concept's structure class expects,
        then delegates to ``StuffContentFactory`` so a refining subclass is honored.
        """
        concept = stuff_spec.concept
        if isinstance(value, ListContent):
            # A list is the multiplicity's to express (D2), so a list where one value belongs is
            # refused, as a bare array is: an item of a plural slot, or the content of a single one.
            raise cls._wrong_kind(
                concept_provider=concept_provider,
                stuff_spec=stuff_spec,
                variable_name=variable_name,
                expected_kind="a single value, not a list",
                value=value,
            )
        if isinstance(value, StuffContent):
            built = StuffFactory.make_stuff_from_stuff_content_or_data(
                stuff_content_or_data=value,
                concept_provider=concept_provider,
                name=variable_name,
                search_scope=search_scope,
                read_scope=read_scope,
            )
            if not concept_provider.is_compatible(tested_concept=built.concept, wanted_concept=concept):
                raise ExplicitConceptIncompatibleError.make(
                    variable_name=variable_name,
                    declared_concept_ref=concept.concept_ref,
                    provided_concept_ref=built.concept.concept_ref,
                    expected_shape=cls._render_expected_shape(concept_provider=concept_provider, stuff_spec=stuff_spec),
                )
            return built.content
        match input_kind:
            case InputKind.TEXT:
                if not isinstance(value, str):
                    raise cls._wrong_kind(
                        concept_provider=concept_provider,
                        stuff_spec=stuff_spec,
                        variable_name=variable_name,
                        expected_kind="a string (text)",
                        value=value,
                    )
                return cls._make_content(
                    concept, concept_provider=concept_provider, value={"text": value}, stuff_spec=stuff_spec, variable_name=variable_name
                )
            case InputKind.NUMBER:
                if not cls._is_json_number(value=value):
                    raise cls._wrong_kind(
                        concept_provider=concept_provider, stuff_spec=stuff_spec, variable_name=variable_name, expected_kind="a number", value=value
                    )
                return cls._make_content(
                    concept, concept_provider=concept_provider, value={"number": value}, stuff_spec=stuff_spec, variable_name=variable_name
                )
            case InputKind.YES_NO:
                if not isinstance(value, bool):
                    raise cls._wrong_kind(
                        concept_provider=concept_provider,
                        stuff_spec=stuff_spec,
                        variable_name=variable_name,
                        expected_kind="a boolean (true/false)",
                        value=value,
                    )
                return cls._make_content(concept, concept_provider=concept_provider, value=value, stuff_spec=stuff_spec, variable_name=variable_name)
            case InputKind.DATE:
                if not isinstance(value, (datetime.date, str)):
                    raise cls._wrong_kind(
                        concept_provider=concept_provider,
                        stuff_spec=stuff_spec,
                        variable_name=variable_name,
                        expected_kind="an ISO date/datetime string or a date object",
                        value=value,
                    )
                return cls._make_content(concept, concept_provider=concept_provider, value=value, stuff_spec=stuff_spec, variable_name=variable_name)
            case InputKind.TIME:
                if not isinstance(value, (datetime.time, str)):
                    raise cls._wrong_kind(
                        concept_provider=concept_provider,
                        stuff_spec=stuff_spec,
                        variable_name=variable_name,
                        expected_kind="an ISO time-of-day string or a time object",
                        value=value,
                    )
                return cls._make_content(concept, concept_provider=concept_provider, value=value, stuff_spec=stuff_spec, variable_name=variable_name)
            case InputKind.IMAGE | InputKind.DOCUMENT | InputKind.AUDIO:
                canonical: dict[str, Any]
                if isinstance(value, str):
                    # (D3) A bare relative local path resolves against the inputs file's directory;
                    # the {"url": ...} dict form is left to the CLI's signature-blind url-key walk.
                    canonical = {"url": cls._resolve_local_path(value, inputs_base_dir=inputs_base_dir)}
                elif isinstance(value, dict):
                    canonical = cast("dict[str, Any]", value)
                else:
                    raise cls._wrong_kind(
                        concept_provider=concept_provider,
                        stuff_spec=stuff_spec,
                        variable_name=variable_name,
                        expected_kind='a URL/path string or a {"url": ...} object',
                        value=value,
                    )
                return cls._make_content(
                    concept, concept_provider=concept_provider, value=canonical, stuff_spec=stuff_spec, variable_name=variable_name
                )
            case InputKind.STRUCTURED:
                if not isinstance(value, dict):
                    raise cls._wrong_kind(
                        concept_provider=concept_provider,
                        stuff_spec=stuff_spec,
                        variable_name=variable_name,
                        expected_kind="an object (structured value)",
                        value=value,
                    )
                return cls._make_content(
                    concept,
                    concept_provider=concept_provider,
                    value=cast("dict[str, Any]", value),
                    stuff_spec=stuff_spec,
                    variable_name=variable_name,
                )
            case InputKind.JSON:
                if not isinstance(value, dict):
                    raise cls._wrong_kind(
                        concept_provider=concept_provider,
                        stuff_spec=stuff_spec,
                        variable_name=variable_name,
                        expected_kind="a JSON object",
                        value=value,
                    )
                # Built with the declared concept, so a concept refining JSON gets its own class.
                return cls._build_json_object_content(
                    cast("dict[str, Any]", value),
                    concept=concept,
                    concept_provider=concept_provider,
                    stuff_spec=stuff_spec,
                    variable_name=variable_name,
                )
            case InputKind.ANYTHING:
                return cls._build_anything_content(value, concept_provider=concept_provider, stuff_spec=stuff_spec, variable_name=variable_name)
            case InputKind.DYNAMIC:
                # Unreachable: DYNAMIC short-circuits in `_shape_one` before multiplicity peeling.
                # Kept so the match over InputKind stays exhaustive.
                msg = f"Input '{variable_name}': DYNAMIC kind must be handled by the bottom-up fallback, not per-item shaping."
                raise PipelexUnexpectedError(msg)

    @classmethod
    def _build_anything_content(
        cls, value: Any, *, concept_provider: ConceptProviderAbstract, stuff_spec: StuffSpec, variable_name: str
    ) -> StuffContent:
        """Build the natural content for one value at an ``Anything`` slot, keyed on its JSON type (R1).

        Nothing is inferred beyond the JSON type: a string that looks like a URL or a date is text.
        Each content is built through the matching native concept from the injected provider. An
        array (an item of a list) and a null (an item) have no content to become, and neither has
        a Python object that is not a JSON value.
        """
        native_code: NativeConceptCode
        canonical: dict[str, Any] | str | bool | datetime.date | datetime.time
        # bool before number: bool is a subclass of int, and a boolean is never a number.
        if isinstance(value, bool):
            native_code, canonical = NativeConceptCode.YES_NO, value
        elif cls._is_json_number(value=value):
            native_code, canonical = NativeConceptCode.NUMBER, {"number": value}
        elif isinstance(value, datetime.time):
            native_code, canonical = NativeConceptCode.TIME, value
        elif isinstance(value, datetime.date):
            # Covers datetime, a subclass of date: DateContent keeps its time of day.
            native_code, canonical = NativeConceptCode.DATE, value
        elif isinstance(value, str):
            native_code, canonical = NativeConceptCode.TEXT, {"text": value}
        elif isinstance(value, dict):
            return cls._build_json_object_content(
                cast("dict[str, Any]", value),
                concept=concept_provider.get_native_concept(native_concept=NativeConceptCode.JSON),
                concept_provider=concept_provider,
                stuff_spec=stuff_spec,
                variable_name=variable_name,
            )
        else:
            raise cls._wrong_kind(
                concept_provider=concept_provider,
                stuff_spec=stuff_spec,
                variable_name=variable_name,
                expected_kind="a string, a number, a boolean or an object (a list only as a whole plural input, never null)",
                value=value,
            )
        return cls._make_content(
            concept_provider.get_native_concept(native_concept=native_code),
            concept_provider=concept_provider,
            value=canonical,
            stuff_spec=stuff_spec,
            variable_name=variable_name,
        )

    @classmethod
    def _build_json_object_content(
        cls,
        json_object: dict[str, Any],
        *,
        concept: Concept,
        concept_provider: ConceptProviderAbstract,
        stuff_spec: StuffSpec,
        variable_name: str,
    ) -> StuffContent:
        """Build a ``JSONContent`` (or the class of a concept refining ``JSON``) holding an object as it is.

        The object is taken literally, ``{"json_obj": ...}`` included: ``json_obj`` is the content
        form's field, which travels inside an envelope, never a key a bare object is read through.
        """
        return cls._make_content(
            concept, concept_provider=concept_provider, value={"json_obj": json_object}, stuff_spec=stuff_spec, variable_name=variable_name
        )

    @classmethod
    def _make_content(
        cls,
        concept: Concept,
        *,
        concept_provider: ConceptProviderAbstract,
        value: dict[str, Any] | str | bool | datetime.date | datetime.time,
        stuff_spec: StuffSpec,
        variable_name: str,
    ) -> StuffContent:
        """Delegate to ``StuffContentFactory``, wrapping a build failure as a D4 structure error.

        ``concept`` names the structure class that builds the value: the declared concept, except at
        an ``Anything`` slot, where it is the native concept matching the value's JSON type. A
        failure is reported against the declared concept either way, since that is what the caller
        sees in the signature.

        The structure class is resolved through the **injected provider**, then handed down as a
        resolved type — the shape ``hub-layering.md`` prescribes for exactly this ("rendering takes
        the resolved class, not the name"), and the one ``StuffSpec.render_stuff_spec`` already
        follows. The registry-resolving overload
        (``make_stuff_content_from_concept_required``) stays for the bottom-up callers that hold no
        provider; a caller that *has* one must not reach past it into ambient state, which is what
        the provider parameter exists to avoid.

        Two things follow, and neither is incidental. A shaper that resolved names from the process
        registry could not run without a loaded library at all — the registry is empty outside a
        booted process, so `shape_inputs` was un-callable by any programmatic caller that built its
        own provider, despite taking one explicitly for that purpose. And a name that should have
        resolved and did not now raises ``ConceptStructureClassNotFoundError`` (uncaught here,
        deliberately) rather than arriving as a ``StructureValidationError``: an unresolvable
        declared class is not a malformed *value*, and reporting it as one pointed the author at
        their input instead of at the concept.
        """
        structure_class = concept_provider.get_structure_class(concept=concept)
        try:
            return StuffContentFactory.make_content_from_value(stuff_content_subclass=structure_class, value=value)
        except (ValidationError, StuffContentFactoryError) as exc:
            # A ValidationError's own text quotes the value it refused, the run's input: the reason names its fields and
            # reasons alone, and the fields only as far as the structure's schema names them. A field the work policy
            # refused to search adds the policy's words, which the caller reads, as the problem's one item.
            field: str | None = None
            refused_search_items: list[ProblemItem] = []
            if isinstance(exc, ValidationError):
                field = _first_refused_field(validation_error=exc, structure_class=structure_class)
                refused_search_items = refused_search_items_of(validation_error=exc, validated_type=structure_class, input_name=variable_name)
            raise StructureValidationError.make(
                variable_name=variable_name,
                declared_concept_ref=stuff_spec.concept.concept_ref,
                reason=describe_exception_without_input(exc=exc, validated_type=structure_class),
                expected_shape=cls._render_expected_shape(concept_provider=concept_provider, stuff_spec=stuff_spec),
                field=field,
            ).with_items(items=refused_search_items) from exc

    @classmethod
    def _shape_explicit(
        cls,
        value: Any,
        *,
        concept_provider: ConceptProviderAbstract,
        declared_concept: Concept,
        stuff_spec: StuffSpec,
        variable_name: str,
        search_scope: str | None,
        read_scope: str | None,
    ) -> Stuff:
        """Build an explicit form bottom-up, then compat-check the built concept against declared (D6).

        The envelope ``{"concept": C, "content": ...}``, a ``DictStuff``, and a directly-provided
        ``StuffContent``/``ListContent`` all name (or infer) their own concept. ``StuffFactory`` builds
        them exactly as today — so the explicit, possibly more-specific concept is preserved — and the
        one new rule is: that concept must be compatible with the declared one, else a D4 error.

        An envelope naming a structureless concept (``native.Anything``) is the one exception (R5):
        the factory has no class to build it with, so its content is shaped here as the bare value
        it is, by the ``Anything`` arm and against the declared multiplicity.
        """
        structureless_envelope_stuff = cls._try_shape_structureless_envelope(
            value,
            concept_provider=concept_provider,
            declared_concept=declared_concept,
            stuff_spec=stuff_spec,
            variable_name=variable_name,
            search_scope=search_scope,
            read_scope=read_scope,
        )
        if structureless_envelope_stuff is not None:
            return structureless_envelope_stuff

        if isinstance(value, ListContent) and not declared_concept.declares_a_structure_class:
            prebuilt_items = cast("ListContent[StuffContent]", value).items
            if len({type(item) for item in prebuilt_items}) > 1:
                # A prebuilt list mixing kinds infers no single concept, so at an `Anything` slot it is
                # the bare list of its items, exactly as it is inside an `Anything` envelope.
                return cls._shape_one(
                    list(prebuilt_items),
                    concept_provider=concept_provider,
                    stuff_spec=stuff_spec,
                    variable_name=variable_name,
                    search_scope=search_scope,
                    read_scope=read_scope,
                    inputs_base_dir=None,
                )

        stuff = StuffFactory.make_stuff_from_stuff_content_or_data(
            stuff_content_or_data=cast("StuffContentOrData", value),
            concept_provider=concept_provider,
            name=variable_name,
            search_scope=search_scope,
            read_scope=read_scope,
        )
        if not concept_provider.is_compatible(tested_concept=stuff.concept, wanted_concept=declared_concept):
            raise ExplicitConceptIncompatibleError.make(
                variable_name=variable_name,
                declared_concept_ref=declared_concept.concept_ref,
                provided_concept_ref=stuff.concept.concept_ref,
                expected_shape=cls._render_expected_shape(concept_provider=concept_provider, stuff_spec=stuff_spec),
            )
        if NativeConceptCode.is_dynamic_concept(concept_code=declared_concept.code):
            # Match the bare-value Dynamic path: the signature cannot guide list-vs-single shape here.
            return stuff
        cls._reconcile_explicit_multiplicity(stuff, concept_provider=concept_provider, stuff_spec=stuff_spec, variable_name=variable_name)
        return stuff

    @classmethod
    def _try_shape_structureless_envelope(
        cls,
        value: Any,
        *,
        concept_provider: ConceptProviderAbstract,
        declared_concept: Concept,
        stuff_spec: StuffSpec,
        variable_name: str,
        search_scope: str | None,
        read_scope: str | None,
    ) -> Stuff | None:
        """Shape an envelope naming a structureless concept, or return ``None`` for every other explicit form (R5).

        The envelope's concept is resolved through the injected provider first. A concept that does
        not resolve returns ``None`` too, so the bottom-up factory reports it exactly as it reports
        any unknown envelope concept. A structureless envelope is honoured wherever its concept is
        compatible with the declared one, which is an ``Anything`` or a ``Dynamic`` slot, and there
        its content is raw data at every depth; anywhere else it is refused before anything is built,
        since an ``Anything`` value is not known to satisfy anything narrower.
        """
        envelope_concept_ref: Any
        content: Any
        if isinstance(value, DictStuff):
            envelope_concept_ref, content = value.concept, value.content
        elif cls._is_envelope_dict(value):
            envelope_dict = cast("dict[str, Any]", value)
            envelope_concept_ref, content = envelope_dict["concept"], envelope_dict["content"]
        else:
            return None
        if not isinstance(envelope_concept_ref, str):
            return None
        try:
            envelope_concept = concept_provider.get_required_entry_concept(concept_ref_or_code=envelope_concept_ref, search_scope=search_scope)
        except ConceptLibraryConceptNotFoundError:
            return None
        if envelope_concept.declares_a_structure_class:
            return None

        expected_shape = cls._render_expected_shape(concept_provider=concept_provider, stuff_spec=stuff_spec)
        if not concept_provider.is_compatible(tested_concept=envelope_concept, wanted_concept=declared_concept):
            raise ExplicitConceptIncompatibleError.make(
                variable_name=variable_name,
                declared_concept_ref=declared_concept.concept_ref,
                provided_concept_ref=envelope_concept.concept_ref,
                expected_shape=expected_shape,
            )
        if content is None:
            raise NullInputError.make(variable_name=variable_name, declared_concept_ref=declared_concept.concept_ref, expected_shape=expected_shape)
        if isinstance(content, ListContent):
            # A prebuilt list is the same value as the bare list of its items, and is shaped as one.
            content = list(cast("ListContent[StuffContent]", content).items)
        shaping_spec = stuff_spec
        if NativeConceptCode.is_dynamic_concept(concept_code=declared_concept.code):
            # Match `_shape_explicit` at a Dynamic slot: the signature cannot guide list-vs-single
            # shape there, so the content's own shape decides it.
            shaping_spec = StuffSpec(concept=declared_concept, multiplicity=True if isinstance(content, list) else None)
        shaped_content = cls._shape_with_multiplicity(
            content,
            concept_provider=concept_provider,
            stuff_spec=shaping_spec,
            input_kind=InputKind.ANYTHING,
            variable_name=variable_name,
            search_scope=search_scope,
            read_scope=read_scope,
            inputs_base_dir=None,
            is_raw_data=True,
        )
        return StuffFactory.make_stuff(concept=envelope_concept, content=shaped_content, name=variable_name)

    @classmethod
    def _reconcile_explicit_multiplicity(
        cls, stuff: Stuff, *, concept_provider: ConceptProviderAbstract, stuff_spec: StuffSpec, variable_name: str
    ) -> None:
        """Enforce the unambiguous D2 shape rules on an explicit form (D6 governs only its concept).

        An explicit form whose built content is a ``ListContent`` must not fill a singular slot, and must
        match a declared fixed count — the same list-vs-singular and ``[N]``-count rules the bare-value
        path enforces in ``_shape_with_multiplicity``. Without this, a caller handing an explicit
        ``ListContent`` (or an envelope whose ``content`` is a list) to a singular-declared input would
        have it *silently* stored into the singular slot. The singular-under-``[]`` auto-wrap question is
        deliberately left to the caller's literal form (an open question, L-260930-c32629):
        an explicit singular is taken as given, not auto-wrapped.
        """
        content = stuff.content
        is_list, fixed_count = cls._peel_multiplicity(stuff_spec.multiplicity)
        if not isinstance(content, ListContent):
            if fixed_count is not None:
                # A single value is one item, never the N a fixed count declares, whether or not a
                # singular under `[]` is ever auto-wrapped.
                raise MultiplicityCountMismatchError.make(
                    variable_name=variable_name,
                    declared_concept_ref=stuff_spec.concept.concept_ref,
                    expected_count=fixed_count,
                    provided_count=1,
                    expected_shape=cls._render_expected_shape(concept_provider=concept_provider, stuff_spec=stuff_spec),
                )
            return
        list_content = cast("ListContent[StuffContent]", content)
        if not is_list:
            raise ListWhereSingularError.make(
                variable_name=variable_name,
                declared_concept_ref=stuff_spec.concept.concept_ref,
                provided_description=f"a list of {len(list_content.items)} item(s)",
                provided_count=len(list_content.items),
                expected_shape=cls._render_expected_shape(concept_provider=concept_provider, stuff_spec=stuff_spec),
            )
        if fixed_count is not None and len(list_content.items) != fixed_count:
            raise MultiplicityCountMismatchError.make(
                variable_name=variable_name,
                declared_concept_ref=stuff_spec.concept.concept_ref,
                expected_count=fixed_count,
                provided_count=len(list_content.items),
                expected_shape=cls._render_expected_shape(concept_provider=concept_provider, stuff_spec=stuff_spec),
            )

    @classmethod
    def _is_explicit(cls, value: Any) -> bool:
        """Whether a value is an explicit form: a ``{"concept", "content"}`` envelope, a ``DictStuff``,
        or an already-built ``StuffContent``/``ListContent`` object (D6).

        A dict whose keys are *exactly* ``{"concept", "content"}`` is always read as an envelope — even
        if a declared structured concept happens to have fields by those names (the deterministic
        collision rule; the escape hatch for that pathological structure is a nested envelope).
        """
        if isinstance(value, (DictStuff, StuffContent)):
            return True
        return cls._is_envelope_dict(value)

    @classmethod
    def _is_envelope_dict(cls, value: Any) -> bool:
        """Whether a value is a plain object whose keys are exactly ``concept`` and ``content``."""
        return isinstance(value, dict) and set(cast("dict[Any, Any]", value).keys()) == {"concept", "content"}

    @classmethod
    def _wrong_kind(
        cls, *, concept_provider: ConceptProviderAbstract, stuff_spec: StuffSpec, variable_name: str, expected_kind: str, value: Any
    ) -> WrongScalarKindError:
        return WrongScalarKindError.make(
            variable_name=variable_name,
            declared_concept_ref=stuff_spec.concept.concept_ref,
            expected_kind=expected_kind,
            provided_description=cls._describe_value(value),
            expected_shape=cls._render_expected_shape(concept_provider=concept_provider, stuff_spec=stuff_spec),
        )

    @classmethod
    def _is_content_of_declared_concept(
        cls, *, value: Any, declared_concept: Concept, stuff_spec: StuffSpec, concept_provider: ConceptProviderAbstract
    ) -> bool:
        """Whether a bare value the fallback has no reading for is the declared concept's own content, unwrapped.

        It is when the value, or every item of a list at a multiple input, is an object whose keys are all
        fields of the concept's structure and which validates as it. `Dynamic` and `Composite` hold any
        object, so a value fitting them says nothing about what the caller meant, and they never answer.
        """
        if NativeConceptCode.is_dynamic_concept(concept_code=declared_concept.code):
            return False
        structure_class = concept_provider.get_structure_class(concept=declared_concept)
        if issubclass(structure_class, CompositeContent):
            return False
        is_multiple, _ = cls._peel_multiplicity(stuff_spec.multiplicity)
        if is_multiple:
            if not isinstance(value, list) or not value:
                return False
            items = cast("list[Any]", value)
        else:
            items = [value]
        field_names = set(structure_class.model_fields)
        for item in items:
            if not isinstance(item, dict) or not item:
                return False
            item_dict = cast("dict[Any, Any]", item)
            if not set(item_dict) <= field_names:
                return False
            try:
                structure_class.model_validate(item_dict)
            except ValidationError:
                return False
        return True

    @classmethod
    def _is_scalar_at_a_verdict_input(cls, *, value: Any, declared_concept: Concept, concept_provider: ConceptProviderAbstract) -> bool:
        """Whether a bare value the fallback has no reading for is a scalar, or a list of scalars, at an input of a verdict native.

        A caller sends a `Rating`'s level alone by mistake, which no container native invites, so only an
        input whose concept is or refines a verdict native answers. A string never reaches here, since the
        factory reads it as a `Text`. An object is
        never a scalar: whether it is the verdict's content unwrapped is `_is_content_of_declared_concept`'s
        question. `Dynamic` is compatible with every concept, so it never answers.
        """
        if NativeConceptCode.is_dynamic_concept(concept_code=declared_concept.code):
            return False
        if isinstance(value, dict):
            return False
        if isinstance(value, list) and any(isinstance(item, dict) for item in cast("list[Any]", value)):
            return False
        for verdict_native in (NativeConceptCode.CHOICE, NativeConceptCode.RATING):
            wanted_concept = concept_provider.get_native_concept(native_concept=verdict_native)
            if concept_provider.is_compatible(tested_concept=declared_concept, wanted_concept=wanted_concept, strict=True):
                return True
        return False

    @classmethod
    def _declaration_suggested_for(cls, *, value: Any) -> str | None:
        """The declaration that reads a bare value the fallback has no reading for, or ``None`` when no
        declaration reads it, so the refusal never advises a declaration that would refuse the value too.
        """
        if isinstance(value, dict):
            return "'JSON'" if cls._is_json_encodable(value=value) else None
        if isinstance(value, list):
            items = cast("list[Any]", value)
            if not items or not all(cls._anything_reads_item(item=item) for item in items):
                return None
            if all(isinstance(item, dict) for item in items):
                return "'JSON[]'"
            return "'Anything[]'"
        return "'Anything'" if cls._anything_reads_item(item=value) else None

    @classmethod
    def _anything_reads_item(cls, *, item: Any) -> bool:
        """Whether the `Anything` arm builds a content for one value, as a single value or a list item.

        Mirrors what `_build_anything_content` and `_shape_list` accept: a boolean, a finite number,
        a string, a date or a time, and an object JSON can encode that is not shaped like an envelope.
        """
        if isinstance(item, (bool, str, datetime.date, datetime.time)):
            return True
        if isinstance(item, (int, float)):
            return cls._is_json_number(value=item)
        if isinstance(item, dict):
            return not cls._is_envelope_dict(item) and cls._is_json_encodable(value=item)
        return False

    @classmethod
    def _is_json_encodable(cls, *, value: Any) -> bool:
        """Whether JSON can hold a value as it is, with no NaN or infinity anywhere inside it."""
        try:
            json.dumps(value, allow_nan=False)
        except (TypeError, ValueError):
            return False
        return True

    @classmethod
    def _render_expected_shape(cls, *, concept_provider: ConceptProviderAbstract, stuff_spec: StuffSpec) -> str:
        """Render the expected input shape from the signature, reused verbatim in D4 error hints.

        The example is bounded by `[interpreter.method_limits] max_expected_shape_fields`, as every example
        `StuffSpec.render_stuff_spec` writes: past it, a nested concept is named, `ClassName(...)`, rather than expanded.
        """
        rendered = stuff_spec.render_stuff_spec(
            concept_provider=concept_provider, output_format=ConceptRepresentationFormat.JSON, max_fields=expected_shape_field_budget()
        )
        return json.dumps(rendered, ensure_ascii=False)

    @classmethod
    def _is_json_number(cls, *, value: Any) -> bool:
        """Whether a value is a number JSON can hold: never a boolean, and never NaN or an infinity,
        which a TOML inputs file can spell but JSON serialization turns into `null`.
        """
        # bool is a subclass of int, and a boolean is never a number.
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        return not isinstance(value, float) or math.isfinite(value)

    @classmethod
    def _describe_value(cls, value: Any) -> str:
        """A short human description of a provided value, for error messages: its kind and its size, never the value.

        The value is the run's input, which no message carries, since a message reaches the operator's diagnostics and
        the log lines. An object's keys are the caller's text too, so it is described by how many it holds.
        """
        # bool before int: bool is a subclass of int.
        if value is None:
            return "null"
        if isinstance(value, bool):
            return "a boolean"
        if isinstance(value, float) and not math.isfinite(value):
            return "a number JSON cannot hold, NaN or an infinity"
        if isinstance(value, str):
            return f"a string of {len(value)} character(s)"
        if isinstance(value, (int, float)):
            return "a number"
        if isinstance(value, list):
            return f"a list of {len(cast('list[Any]', value))} item(s)"
        if isinstance(value, dict):
            return f"an object of {len(cast('dict[Any, Any]', value))} key(s)"
        return f"a value of type {type(value).__name__}"
