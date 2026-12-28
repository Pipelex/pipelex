import re
from collections.abc import Iterator, Mapping
from typing import Any, TypeVar, cast, get_args

from pydantic import ValidationError
from pydantic_core import ErrorDetails
from pydantic_core.core_schema import CoreSchemaType
from typing_extensions import override

from pipelex import log
from pipelex.core.concepts.concept_blueprint import ConceptBlueprint
from pipelex.core.concepts.exceptions import ContractFactInvalidError
from pipelex.core.exceptions import PipelexBundleBlueprintValidationErrorData
from pipelex.core.pipes.exceptions import PipeVariableMultiplicityError
from pipelex.core.pipes.variable_multiplicity import parse_concept_with_multiplicity
from pipelex.libraries.pipe.pipe_suggestions import MAIN_PIPE_DECLARATION, close_pipe_refs
from pipelex.mthds_parsing.exceptions import (
    InvalidPipeCodeSyntaxError,
    MainPipeUnresolvedError,
    NativeConceptRedeclarationError,
)
from pipelex.mthds_parsing.handle_pipe_errors import extract_wrapped_pipe_validation_error
from pipelex.mthds_parsing.helpers import ValidationErrorScope, get_error_scope
from pipelex.pipe_controllers.binding.binding_concept_resolvers import BlueprintConceptWalkResolver, qualify_concept_ref
from pipelex.pipe_controllers.binding.binding_derivation import BindingRoot, derive_binding
from pipelex.pipe_controllers.binding.exceptions import BindingPathUnresolvedError
from pipelex.pipe_controllers.sequence.pipe_sequence_blueprint import SEQUENCE_STEP_TAGS
from pipelex.pipe_machinery.pipe_blueprint import PIPE_SIGNATURE_TYPE_TAG, PipeType
from pipelex.tools.misc.string_utils import get_root_from_dotted_path
from pipelex.validation_error_types import PipeValidationErrorType

PIPELEX_BUNDLE_BLUEPRINT_DOMAIN_FIELD = "domain"
PIPELEX_BUNDLE_BLUEPRINT_SOURCE_FIELD = "source"
PIPELEX_BUNDLE_BLUEPRINT_MAIN_PIPE_FIELD = "main_pipe"
PIPELEX_BUNDLE_BLUEPRINT_PIPE_FIELD = "pipe"
PIPELEX_BUNDLE_BLUEPRINT_CONCEPT_FIELD = "concept"

_WrappedValueErrorT = TypeVar("_WrappedValueErrorT", bound=ValueError)

# Distinctive fragments of the two type-tag errors raised by the bundle blueprint's `pipe`
# before-validator (via `normalize_typeless_signature_section` in `pipe_blueprint.py`). Kept in sync
# with those single-source messages. They map to DIFFERENT structured
# categories — no-type-declared is `MISSING_PIPE_TYPE`, the retired-tag-declared is `UNKNOWN_PIPE_TYPE`
# (a declared-but-invalid type) — and both name the pipe as ``Pipe `<code>``` so the pipe code is
# recoverable from the message. See `_categorize_typeless_pipe_error`.
_MISSING_PIPE_TYPE_MARKER = "has no `type` but declares"
_EXPLICIT_SIGNATURE_TAG_MARKER = "is no longer a pipe type"

# The tags of the union a `[pipe.<code>]` section validates through. Pydantic names the tag it routed to in
# an error's location (`pipe.<code>.PipeLLM.<field>`), but the tag is not a field of the bundle.
_PIPE_UNION_TAGS = frozenset([*PipeType.value_list(), PIPE_SIGNATURE_TYPE_TAG])

# Pydantic's own schema tags that contain a hyphen ("function-after", "tagged-union"...). A key an author
# writes may contain one too ("prompt-template"), so a hyphen alone does not make a location element pydantic's.
_PYDANTIC_HYPHENATED_SCHEMA_TAGS = frozenset(tag for tag in get_args(CoreSchemaType) if "-" in tag)

# The pydantic error type of a key the model does not define, whose location ends with the key as written.
_PYDANTIC_EXTRA_FORBIDDEN_ERROR_TYPE = "extra_forbidden"

# The prefix pydantic puts before the message of a ``ValueError`` a validator raised.
_PYDANTIC_VALUE_ERROR_PREFIX = "Value error, "


def _extract_wrapped_value_error(error: ErrorDetails, *, error_class: type[_WrappedValueErrorT]) -> _WrappedValueErrorT | None:
    """Extract the typed ``ValueError`` of class ``error_class`` that a blueprint validator raised and pydantic wrapped, or ``None``.

    A blueprint validator raises a typed ``ValueError`` subclass, such as ``NativeConceptRedeclarationError`` from
    ``validate_concept_keys``, ``InvalidPipeCodeSyntaxError`` from the ``main_pipe`` / ``pipe`` field validators,
    ``MainPipeUnresolvedError`` from ``validate_main_pipe`` or ``ContractFactInvalidError`` from the contract-fact and
    choice-option validators, so pydantic reports a ``value_error`` and keeps the original in ``ctx["error"]``, the same
    wrapping ``extract_wrapped_pipe_validation_error`` unwraps for pipe errors.
    Structural, never message-matched: the facts the item names ride the exception itself.
    """
    if error["type"] != "value_error":
        return None
    ctx: dict[str, Any] | None = error.get("ctx")
    if ctx:
        original_error = ctx.get("error")
        if isinstance(original_error, error_class):
            return original_error
    return None


def _contract_fact_site_path(*, loc: tuple[int | str, ...], fact: str) -> str | None:
    """The bundle-root path of the site a contract fact sits on: the pydantic ``loc``, its own elements and the key dropped.

    A field validator's ``loc`` ends with the key (``concept.Review.structure.score.minimum``), a model validator's at the
    site (``pipe.review.inputs.budget``); an option table's fault ends inside its list (``….choices.1``). So the trailing
    list indices go first, then the last part only when it is the key: a field may be named like a fact (a field named
    ``maximum`` whose ``maximum`` is malformed is the site ``concept.Review.structure.maximum``), so a part is never
    dropped for its name anywhere else.
    """
    raw_parts = (_bundle_field_path(loc=loc, ends_with_authored_key=False) or "").split(".")
    parts = [part for part in raw_parts if part and part not in _CONTRACT_FACT_INTERNAL_LOC_ELEMENTS]
    while parts and parts[-1].isdigit():
        parts.pop()
    if parts and parts[-1] == fact:
        parts.pop()
    return ".".join(parts) or None


_CONTRACT_FACT_INTERNAL_LOC_ELEMENTS = frozenset({"InputSlotBlueprint", "ConceptStructureBlueprint", "ChoiceOptionTable", "OutcomeTable"})
"""The model names pydantic puts in a ``loc`` when it validates a union arm, which no author writes as a key."""


def _main_pipe_strip_is_safe(*, offending_code: str, stripped_code: str, blueprint_dict: dict[str, Any]) -> bool:
    """Whether stripping ``main_pipe`` is provably safe at the document level.

    The ``main_pipe`` raise site runs before the ``pipe`` field validates, so it cannot see the
    declarations — this categorizer can (it holds the raw bundle dict), making it the document-level
    gate the raise site cannot be. The strip is safe iff EXACTLY ONE of the two codes exists as a
    declaration key:

    - Only the bare tail exists: ``main_pipe`` is an over-qualified *reference* (a same-domain
      qualified ref resolves to the bare pipe), so stripping just normalizes the spelling.
    - Only the dotted code exists: its paired strip-namespace rename will materialize the bare
      target, so the strip converges with it (the loop's cross-file collision split still drops
      the pair together when a sibling file blocks the rename).
    - Both exist: the dotted declaration's own rename is collision-blocked, and stripping
      ``main_pipe`` would silently retarget it from the dotted declaration the author referenced
      to the unrelated bare one — suppressed, ambiguity left to a human.
    - Neither exists (typo'd tail): stripping would rewrite ``main_pipe`` to a pipe that does not
      exist — a SAFE-labeled fix mutating the file while the bundle stays invalid — suppressed.
    """
    raw_pipe = blueprint_dict.get(PIPELEX_BUNDLE_BLUEPRINT_PIPE_FIELD)
    if not isinstance(raw_pipe, dict):
        return False
    pipe_keys = {key for key in cast("dict[Any, Any]", raw_pipe) if isinstance(key, str)}
    return (offending_code in pipe_keys) != (stripped_code in pipe_keys)


class RawBundleConcepts(Mapping[str, ConceptBlueprint | str]):
    """The concepts a raw bundle dict declares, by domain-qualified ref, each read only once it is looked up.

    A concept whose declaration does not validate is held as undeclared. The iteration goes over every declared ref,
    those of such concepts included.
    """

    def __init__(self, *, blueprint_dict: dict[str, Any], domain: str) -> None:
        raw_concepts = blueprint_dict.get(PIPELEX_BUNDLE_BLUEPRINT_CONCEPT_FIELD)
        self._raw_concepts = cast("dict[Any, Any]", raw_concepts) if isinstance(raw_concepts, dict) else {}
        self._ref_prefix = f"{domain}."

    @override
    def __getitem__(self, concept_ref: str) -> ConceptBlueprint | str:
        if not concept_ref.startswith(self._ref_prefix):
            raise KeyError(concept_ref)
        raw_concept = self._raw_concepts[concept_ref.removeprefix(self._ref_prefix)]
        if isinstance(raw_concept, str):
            return raw_concept
        try:
            return ConceptBlueprint.model_validate(raw_concept)
        except ValidationError as exc:
            raise KeyError(concept_ref) from exc

    @override
    def __iter__(self) -> Iterator[str]:
        return (f"{self._ref_prefix}{concept_code}" for concept_code in self._raw_concepts if isinstance(concept_code, str))

    @override
    def __len__(self) -> int:
        return sum(1 for _ in self)


def make_raw_bundle_concept_resolver(*, blueprint_dict: dict[str, Any]) -> BlueprintConceptWalkResolver | None:
    """What reads the concepts of a raw bundle dict for the walks its errors ask for, ``None`` when it declares no domain.

    The parser makes one for all the errors of a bundle, so that each concept is read once at most. A template reads a
    single-field native's pinned field (`$data.text` on a `Text`), which a binding refuses as a leaf, so the walk is told
    to read those natives through their field.
    """
    domain = blueprint_dict.get(PIPELEX_BUNDLE_BLUEPRINT_DOMAIN_FIELD)
    if not isinstance(domain, str):
        return None
    return BlueprintConceptWalkResolver(
        concept_blueprints=RawBundleConcepts(blueprint_dict=blueprint_dict, domain=domain), walks_single_field_natives=True
    )


def _redundant_input_unwalkable_reason(
    *,
    dotted_input_name: str,
    pipe_code: str | None,
    domain: str | None,
    blueprint_dict: dict[str, Any],
    concept_resolver: BlueprintConceptWalkResolver | None,
) -> str | None:
    """Why a redundant dotted input's path cannot be read through its root's declared concept, or ``None`` when it can.

    Deleting the dotted key leaves the root typed by its own declaration, which the deletion is safe for only when
    that concept holds the field the key named. The raise site sees the `inputs` table alone, so the check is made
    here, on the raw bundle dict, by the binding walk over the bundle's own concepts and the natives: a concept the
    bundle does not declare cannot be walked, and the deletion is then not proven safe.
    """
    if pipe_code is None or domain is None or concept_resolver is None:
        return "the pipe or its domain is unknown"
    raw_pipes = blueprint_dict.get(PIPELEX_BUNDLE_BLUEPRINT_PIPE_FIELD)
    raw_pipe = cast("dict[str, Any]", raw_pipes).get(pipe_code) if isinstance(raw_pipes, dict) else None
    raw_inputs = cast("dict[str, Any]", raw_pipe).get("inputs") if isinstance(raw_pipe, dict) else None
    root_name = get_root_from_dotted_path(dotted_input_name)
    raw_root_spec = cast("dict[str, Any]", raw_inputs).get(root_name) if isinstance(raw_inputs, dict) else None
    if not isinstance(raw_root_spec, str):
        return f"the root '{root_name}' is not declared with a concept"
    try:
        parsed_root_spec = parse_concept_with_multiplicity(raw_root_spec)
    except PipeVariableMultiplicityError:
        return f"the root '{root_name}' is declared as '{raw_root_spec}', which is not a concept"
    root_concept_ref = qualify_concept_ref(concept_ref=parsed_root_spec.concept_ref_or_code, domain_code=domain)
    try:
        derive_binding(
            path=dotted_input_name,
            root=BindingRoot(concept_ref=root_concept_ref, multiplicity=parsed_root_spec.multiplicity),
            resolver=concept_resolver,
        )
    except BindingPathUnresolvedError as exc:
        return str(exc)
    return None


def _categorize_typeless_pipe_error(
    message: str,
    *,
    domain: str | None,
    source: str | None,
) -> PipelexBundleBlueprintValidationErrorData | None:
    """Categorize the two type-tag errors raised by the `pipe` before-validator.

    They are distinct failure modes and get distinct `error_type`s:

    - A `[pipe.x]` section with **no** `type` that declares more than the signature contract →
      `MISSING_PIPE_TYPE` (the author is describing an implementation but named no type).
    - A section that writes the retired explicit `type = "PipeSignature"` → `UNKNOWN_PIPE_TYPE` (a
      `type` **was** declared, but it is no longer a valid pipe type — the same category as a typo'd
      type; the message carries the specific migration guidance).

    Both are raised on the aggregate `pipe` field, so their pydantic `loc` carries no pipe code —
    recover it from the shared ``Pipe `<code>``` prefix so agent/API surfaces get a clean, located item.

    Args:
        message: The error message from the validation
        domain: Domain code
        source: Source file path

    Returns:
        Categorized error data, or None if not one of the two type-tag errors
    """
    if _MISSING_PIPE_TYPE_MARKER in message:
        error_type = PipeValidationErrorType.MISSING_PIPE_TYPE
    elif _EXPLICIT_SIGNATURE_TAG_MARKER in message:
        error_type = PipeValidationErrorType.UNKNOWN_PIPE_TYPE
    else:
        return None
    pipe_code_match = re.search(r"Pipe `([^`]+)`", message)
    return PipelexBundleBlueprintValidationErrorData(
        error_type=error_type,
        domain_code=domain,
        source=source,
        pipe_code=pipe_code_match.group(1) if pipe_code_match else None,
        message=message,
    )


def _is_pydantic_internal_loc_element(element: str) -> bool:
    """Check if a loc element is a pydantic internal type discriminator rather than a user-facing field name.

    Pydantic loc tuples contain both field names (e.g. "structure", "cv_summary") and
    internal type discriminators (e.g. "ConceptBlueprint", "dict[str,union[str,function-after]]",
    "function-after", "str"). We filter out the internal ones to build cleaner error paths.
    """
    # Elements containing brackets are pydantic type names (e.g. "dict[str,...]"), and so are its hyphenated
    # schema tags (e.g. "function-after"); a hyphenated key the author wrote is kept.
    if "[" in element or element in _PYDANTIC_HYPHENATED_SCHEMA_TAGS:
        return True
    # Builtin type names and pydantic model class names used as union discriminators
    return element in {"str", "int", "float", "bool", "list", "dict", "set", "tuple", "none", "ConceptBlueprint"}


def _categorize_concept_validation_error(
    loc: tuple[int | str, ...],
    *,
    message: str,
    domain: str | None,
    source: str | None,
) -> PipelexBundleBlueprintValidationErrorData | None:
    """Categorize concept validation errors (e.g., missing concept_ref in structure fields).

    Args:
        loc: Location tuple from pydantic validation error
        message: The error message from the validation
        domain: Domain code
        source: Source file path

    Returns:
        Categorized error data with concept_code and enriched message, or None for
        noise errors (e.g. pydantic union branch failures like "Input should be a valid string")
    """
    # Skip pydantic union branch failure noise: when validating a union type like
    # `ConceptBlueprint | str`, pydantic tries each branch and reports failures for both.
    # The "Input should be a valid string" errors from the `str` branch are not actionable.
    if message == "Input should be a valid string":
        return None

    concept_code: str | None = None
    if len(loc) >= 2:
        concept_code = str(loc[1])

    # Build a clean location path filtering out pydantic internal type discriminators
    # e.g. "concept.InterviewPreparationPackage.structure.cv_summary" instead of
    # "concept.InterviewPreparationPackage.ConceptBlueprint.structure.dict[str,union[str,function-after]].cv_summary.function-after"
    clean_parts = [str(part) for part in loc if not _is_pydantic_internal_loc_element(str(part))]
    location_path = ".".join(clean_parts)

    enriched_message = f"Concept validation error at '{location_path}': {message}"

    return PipelexBundleBlueprintValidationErrorData(
        domain_code=domain,
        source=source,
        concept_code=concept_code,
        # The declaration's key path, which names where the rule is broken in the item's sentence.
        field_path=location_path or None,
        message=enriched_message,
    )


def _bundle_field_path(*, loc: tuple[int | str, ...], ends_with_authored_key: bool) -> str | None:
    """The dot path from the bundle root that a pydantic ``loc`` names, without pydantic's own elements.

    A pipe section validates through a union tagged by its ``type``, so pydantic puts the tag in the
    location (``pipe.summarize.PipeLLM.promtp``), and a sequence step through a union tagged by its shape
    (``pipe.run_all.PipeSequence.steps.0.pipe_step.batch_as``); those tags and pydantic's type discriminators
    are dropped, leaving the path the author would follow in the file (``pipe.summarize.promtp``). When the
    location ends with a key the author wrote (``ends_with_authored_key``), that key is kept whatever it
    looks like, since a key named ``str`` is still the key to fix.
    """
    parts = [str(part) for part in loc]
    if len(parts) >= 3 and parts[0] == PIPELEX_BUNDLE_BLUEPRINT_PIPE_FIELD and parts[2] in _PIPE_UNION_TAGS:
        del parts[2]
    if len(parts) >= 5 and parts[2] == "steps" and parts[3].isdigit() and parts[4] in SEQUENCE_STEP_TAGS:
        del parts[4]
    authored_key = parts.pop() if ends_with_authored_key and parts else None
    clean_parts = [part for part in parts if not _is_pydantic_internal_loc_element(part)]
    if authored_key is not None:
        clean_parts.append(authored_key)
    return ".".join(clean_parts) or None


def _pipe_field_name(*, loc: tuple[int | str, ...], field_name: str | None) -> str | None:
    """The path, inside its pipe's table, of the field a blueprint-stage error raised inside that pipe names.

    The error knows the field of the table it validated (``batch_as``) but not where that table sits in its pipe, which
    the pydantic ``loc`` gives (``pipe.run_all.PipeSequence.steps.0``): the field is joined to what follows the pipe's
    code, giving ``steps.0.batch_as``, or the field alone when the pipe's own table raised it.
    """
    if field_name is None:
        return None
    bundle_path = _bundle_field_path(loc=loc, ends_with_authored_key=False) or ""
    parts = bundle_path.split(".")
    inner_parts = parts[2:] if len(parts) >= 2 and parts[0] == PIPELEX_BUNDLE_BLUEPRINT_PIPE_FIELD else []
    return ".".join([*inner_parts, field_name])


def _make_uncategorized_blueprint_error(
    *,
    error: ErrorDetails,
    domain: str | None,
    source: str | None,
    pipe_code: str | None,
) -> PipelexBundleBlueprintValidationErrorData:
    """Keep an error no categorizer knows as an item of its own, with the locators its location gives.

    It carries no ``error_type``: no closed code identifies the fault, as for the parse-level residual.
    It keeps the ``source`` the parser seeded, the pipe its location names and the ``field_path``, so an
    error such as a misspelled field reaches the author beside the errors that are categorized, rather
    than only once those are fixed.
    """
    field_path = _bundle_field_path(loc=error["loc"], ends_with_authored_key=error["type"] == _PYDANTIC_EXTRA_FORBIDDEN_ERROR_TYPE)
    message = error["msg"].removeprefix(_PYDANTIC_VALUE_ERROR_PREFIX)
    return PipelexBundleBlueprintValidationErrorData(
        domain_code=domain,
        source=source,
        pipe_code=pipe_code,
        field_path=field_path,
        message=f"Validation error at '{field_path}': {message}" if field_path else message,
    )


def categorize_blueprint_validation_error(
    error: ErrorDetails,
    *,
    blueprint_dict: dict[str, Any],
    concept_resolver: BlueprintConceptWalkResolver | None = None,
) -> PipelexBundleBlueprintValidationErrorData | None:
    """Categorize a BLUEPRINT validation error into structured error data.

    An error no categorizer knows is kept as an uncategorized item (no ``error_type``) located by its
    source, pipe and field path, so every error of a bundle becomes an item. ``None`` is returned only
    for the union-branch noise of a concept declared as ``ConceptBlueprint | str``, whose table branch
    already reports the fault.

    Args:
        error: Pydantic error from PipelexBundleBlueprint.model_validate()
        blueprint_dict: The blueprint dict being validated (for context extraction)
        concept_resolver: What reads the dict's concepts (``make_raw_bundle_concept_resolver``), for a caller
            categorizing every error of one bundle; one is made for this error alone when none is given

    Returns:
        PipelexBundleBlueprintValidationErrorData with all relevant fields populated, or None for concept union noise
    """
    # Read off the raw dict, whose values are whatever the author wrote: a `domain = 123` is itself one of
    # the errors being categorized, so a value that is not a string locates nothing.
    raw_domain = blueprint_dict.get(PIPELEX_BUNDLE_BLUEPRINT_DOMAIN_FIELD) if blueprint_dict else None
    raw_source = blueprint_dict.get(PIPELEX_BUNDLE_BLUEPRINT_SOURCE_FIELD) if blueprint_dict else None
    domain = raw_domain if isinstance(raw_domain, str) else None
    source = raw_source if isinstance(raw_source, str) else None

    loc = error["loc"]
    message = error["msg"]

    # Extract pipe code from location if available (e.g., ('pipe', 'extract_details_of_task', ...)).
    # The blueprint field is `pipe` (singular), so the loc key is "pipe" — the previous "pipes"
    # never matched, silently dropping the pipe_code locator from every categorized pipe item.
    pipe_code: str | None = None
    if len(loc) >= 2 and loc[0] == "pipe":
        pipe_code = str(loc[1])

    # The union-branch noise of an input slot declared as `str | InputSlotBlueprint`: a slot written as a table that
    # fails reports its fault through the table branch, and the `str` branch's "Input should be a valid string" adds
    # nothing an author can act on.
    if pipe_code is not None and error["type"] == "string_type" and "inputs" in loc and tuple(loc)[-1:] == ("str",):
        return None

    # A blueprint-stage ``PipeValidationError`` (e.g. the PipeBatch ``input_item_name`` ==
    # ``input_list_name`` collision raised by ``PipeBatchBlueprint.validate_inputs``, the SubPipe
    # ``batch_over`` == ``batch_as`` collision raised by ``SubPipeBlueprint.validate_batch_params``, or a
    # missing or unread input raised by the operators' shared ``check_inputs_match_variables``) is
    # raised *inside* a pydantic model validator, so pydantic wraps it as a ``value_error`` with the
    # original exception in ``ctx["error"]``. Unwrap it — mirroring the pipe categorizer's
    # ``extract_wrapped_pipe_validation_error`` (one shared helper) — so its structured ``error_type``
    # and locators survive instead of degrading to an uncategorized residual (``error_type`` absent).
    # This recovers the ``error_type`` for ANY blueprint-stage ``PipeValidationError``, not just batch.
    #
    # Category decision: the recovered item stays ``blueprint_validation`` (the only shape this
    # categorizer emits), NOT re-bucketed to ``pipe_validation``. The fault genuinely surfaced at the
    # blueprint-parse boundary — inside ``PipelexBundleBlueprint.model_validate``, before any pipe was
    # instantiated — so ``blueprint_validation`` is the honest stage; we recover the ``error_type``,
    # not the stage. The wrapped error carries no ``pipe_code`` / ``domain_code`` of its own at this
    # boundary, so backfill the locators from the pydantic ``loc`` (the ``pipe.<code>`` prefix) and the
    # bundle dict, preferring any the error does carry.
    wrapped_pipe_error = extract_wrapped_pipe_validation_error(error)
    if wrapped_pipe_error is not None:
        # A redundant dotted input is safe to delete only when the root's declared concept holds the field the key named,
        # which only this document-level view, holding the bundle's concepts, can check.
        redundant_input_unwalkable_reason: str | None = None
        if wrapped_pipe_error.redundant_input_name is not None:
            redundant_input_unwalkable_reason = _redundant_input_unwalkable_reason(
                dotted_input_name=wrapped_pipe_error.redundant_input_name,
                pipe_code=wrapped_pipe_error.pipe_code or pipe_code,
                domain=domain,
                blueprint_dict=blueprint_dict,
                concept_resolver=concept_resolver or make_raw_bundle_concept_resolver(blueprint_dict=blueprint_dict),
            )
        return PipelexBundleBlueprintValidationErrorData(
            error_type=wrapped_pipe_error.error_type,
            domain_code=wrapped_pipe_error.domain_code or domain,
            source=wrapped_pipe_error.file_path or source,
            pipe_code=wrapped_pipe_error.pipe_code or pipe_code,
            message=wrapped_pipe_error.explanation or str(wrapped_pipe_error),
            variable_names=wrapped_pipe_error.variable_names,
            field_name=_pipe_field_name(loc=loc, field_name=wrapped_pipe_error.field_name),
            redundant_input_name=wrapped_pipe_error.redundant_input_name,
            dropped_input_marker=wrapped_pipe_error.dropped_input_marker,
            root_input_marker=wrapped_pipe_error.root_input_marker,
            redundant_input_unwalkable_reason=redundant_input_unwalkable_reason,
        )

    # A misplaced or invalid contract fact: a blueprint validator raised a typed ``ValueError`` carrying the key at fault and
    # the reason, which the message cannot carry structurally. The site is the declaration the pydantic ``loc`` names, a
    # structure field, an input slot or a concept, by its bundle-root path without the key itself.
    wrapped_contract_fact = _extract_wrapped_value_error(error, error_class=ContractFactInvalidError)
    if wrapped_contract_fact is not None:
        site_path = _contract_fact_site_path(loc=loc, fact=wrapped_contract_fact.fact)
        concept_code = str(loc[1]) if len(loc) >= 2 and loc[0] == "concept" else None
        return PipelexBundleBlueprintValidationErrorData(
            error_type=PipeValidationErrorType.CONTRACT_FACT_INVALID,
            domain_code=domain,
            source=source,
            pipe_code=pipe_code,
            concept_code=concept_code,
            field_path=site_path,
            message=str(wrapped_contract_fact),
            params={"fact": wrapped_contract_fact.fact, "reason": wrapped_contract_fact.reason, "field_path": site_path},
        )

    # A native-concept redeclaration: ``validate_concept_keys`` raised a typed ``ValueError``
    # carrying the offending code (which the pydantic ``loc`` — ``("concept",)`` — cannot). Recover
    # it structurally so the fix planner can strip exactly that concept key.
    wrapped_native_redeclaration = _extract_wrapped_value_error(error, error_class=NativeConceptRedeclarationError)
    if wrapped_native_redeclaration is not None:
        return PipelexBundleBlueprintValidationErrorData(
            error_type=PipeValidationErrorType.NATIVE_CONCEPT_REDECLARATION,
            domain_code=domain,
            source=source,
            concept_code=wrapped_native_redeclaration.concept_code,
            # The table that redeclares it, by its bundle-root path, where a caller edits the bundle.
            field_path=f"concept.{wrapped_native_redeclaration.concept_code}",
            # The exception's own clean message, not the pydantic ``msg`` (which carries a
            # "Value error, " prefix) — same choice as the wrapped-pipe-error path above.
            message=str(wrapped_native_redeclaration),
        )

    # A pipe code that breaks the naming rules: ``validate_pipe_keys`` / ``validate_main_pipe_syntax``
    # raised a typed ``ValueError`` carrying the offending name, and the stripped bare code when the
    # name is a strippable same-domain over-qualified one (which the message text and pydantic ``loc``
    # — ``("pipe",)`` / ``("main_pipe",)`` — cannot carry). ``pipe_code`` discriminates the two raise
    # sites for the planner: the offending code for a declaration-key rename, ``None`` for a
    # ``main_pipe`` value strip (loc's first element names the field, which ``field_path`` keeps). A
    # malformed code or a cross-package ref carries no stripped code → unfixable.
    #
    # The ``main_pipe`` raise site cannot see the declarations (the ``pipe`` field validates after
    # it), so the safety gate lives here, on the raw bundle dict: a strip that would retarget
    # ``main_pipe`` to a different declaration, or rewrite it to a pipe that does not exist,
    # keeps its category but loses the enrichment → no fix is planned.
    wrapped_invalid_pipe_code = _extract_wrapped_value_error(error, error_class=InvalidPipeCodeSyntaxError)
    if wrapped_invalid_pipe_code is not None:
        is_main_pipe = bool(loc) and loc[0] == PIPELEX_BUNDLE_BLUEPRINT_MAIN_PIPE_FIELD
        stripped_pipe_code: str | None = wrapped_invalid_pipe_code.stripped_code
        if (
            is_main_pipe
            and stripped_pipe_code is not None
            and not _main_pipe_strip_is_safe(
                offending_code=wrapped_invalid_pipe_code.offending_code,
                stripped_code=stripped_pipe_code,
                blueprint_dict=blueprint_dict,
            )
        ):
            stripped_pipe_code = None
        return PipelexBundleBlueprintValidationErrorData(
            error_type=PipeValidationErrorType.INVALID_PIPE_CODE_SYNTAX,
            domain_code=domain,
            source=source,
            pipe_code=None if is_main_pipe else wrapped_invalid_pipe_code.offending_code,
            field_path=PIPELEX_BUNDLE_BLUEPRINT_MAIN_PIPE_FIELD if is_main_pipe else None,
            identifier_name=wrapped_invalid_pipe_code.offending_code,
            stripped_pipe_code=stripped_pipe_code,
            message=str(wrapped_invalid_pipe_code),
        )

    # A ``main_pipe`` naming no pipe the bundle defines: ``validate_main_pipe`` raised a typed ``ValueError``
    # carrying the name and the bundle's pipes, which a model validator's empty pydantic ``loc`` cannot carry. It is
    # the bundle's own ``method.pipe_unresolved``, refused as a manifest's ``main_pipe`` naming no pipe is: its
    # ``pipe`` is the declaration holding the reference, ``main_pipe``, which ``field_path`` locates. A ``main_pipe``
    # names one of its own bundle's pipes, so each of them is a candidate, those nearest the name first.
    wrapped_main_pipe_unresolved = _extract_wrapped_value_error(error, error_class=MainPipeUnresolvedError)
    if wrapped_main_pipe_unresolved is not None:
        defined_pipe_refs = wrapped_main_pipe_unresolved.defined_pipe_refs
        nearest_refs = close_pipe_refs(name=wrapped_main_pipe_unresolved.main_pipe, pipe_refs=defined_pipe_refs)
        candidates = [*nearest_refs, *(pipe_ref for pipe_ref in defined_pipe_refs if pipe_ref not in nearest_refs)]
        return PipelexBundleBlueprintValidationErrorData(
            error_type=PipeValidationErrorType.UNRESOLVED_PIPE_DEPENDENCY,
            domain_code=domain,
            source=source,
            field_path=PIPELEX_BUNDLE_BLUEPRINT_MAIN_PIPE_FIELD,
            missing_pipe_code=wrapped_main_pipe_unresolved.main_pipe,
            params={"pipe": MAIN_PIPE_DECLARATION, "candidates": candidates},
            message=str(wrapped_main_pipe_unresolved),
        )

    error_scope = get_error_scope(loc)

    # Categorize based on error scope
    match error_scope:
        case ValidationErrorScope.CONCEPT:
            # Concept validation errors (e.g., missing concept_ref in structure fields)
            # Returns None for noise errors like union branch failures, which we silently skip
            return _categorize_concept_validation_error(
                loc=loc,
                message=message,
                domain=domain,
                source=source,
            )
        case ValidationErrorScope.PIPE | ValidationErrorScope.DOMAIN | ValidationErrorScope.MAIN_PIPE | ValidationErrorScope.BUNDLE:
            pass

    # Unknown pipe `type`: a pydantic discriminated-union tag failure (the pipe declared a `type`
    # matching no known pipe operator/controller). Carry it as a categorized blueprint item with the
    # pipe_code locator instead of letting it fall through to a bare residual.
    if error["type"] == "union_tag_invalid" and pipe_code is not None:
        return PipelexBundleBlueprintValidationErrorData(
            error_type=PipeValidationErrorType.UNKNOWN_PIPE_TYPE,
            domain_code=domain,
            source=source,
            pipe_code=pipe_code,
            message=message,
        )

    # Type-tag errors from the before-validator (raised on the aggregate `pipe` field, so the
    # pipe_code is recovered from the message rather than the bare `loc`): a typeless section
    # declaring more than the contract → MISSING_PIPE_TYPE; the retired explicit tag → UNKNOWN_PIPE_TYPE.
    missing_type_error = _categorize_typeless_pipe_error(
        message=message,
        domain=domain,
        source=source,
    )
    if missing_type_error:
        return missing_type_error

    # No categorizer knows it: keep it as an item of its own, never dropped because another item exists.
    log.verbose(f"A bundle blueprint validation error is not categorized: {error_scope} - {source} - {domain}")
    return _make_uncategorized_blueprint_error(error=error, domain=domain, source=source, pipe_code=pipe_code)
