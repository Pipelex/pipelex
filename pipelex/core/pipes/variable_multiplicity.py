from __future__ import annotations

import re
from enum import StrEnum

from mthds.protocol.pipe_io_contracts import OutputPresenceMarker, PresenceMarker
from mthds.protocol.problem.registry import MethodOutputMultiplicityMismatchExpected
from pydantic import BaseModel, Field

from pipelex.core.pipes.declared_count_bounds import DECLARED_ITEM_COUNT_MAX_DIGITS
from pipelex.core.pipes.exceptions import PipeVariableMultiplicityError

__all__ = [
    "MULTIPLICITY_PATTERN",
    "OPTIONAL_ITEMS_SUFFIX",
    "AuthoredPresence",
    "MultiplicityParseResult",
    "VariableMultiplicity",
    "VariableMultiplicityResolution",
    "fixed_count_from_digits",
    "fixed_item_count",
    "format_concept_with_multiplicity",
    "has_misplaced_markers",
    "is_multiple_multiplicity",
    "is_multiplicity_compatible",
    "make_variable_multiplicity",
    "multiplicity_kind",
    "multiplicity_from_bracket_content",
    "normalize_variable_multiplicity",
    "parse_concept_with_multiplicity",
    "presence_from_symbol",
]

VariableMultiplicity = bool | int

# The io-ref suffix grammar: an optional multiplicity suffix ("[]" or "[N]") followed by an
# optional presence marker ("?" optional / "??" tolerant / "!" force). Order is fixed: multiplicity then presence.
# Group `concept`: concept ref or code; group `brackets`: bracket content (None / "" / digits); group `marker`: presence
# marker symbol (None / "?" / "??" / "!"). The pattern reads "??" on either side of a pipe, so that the checks which
# know the side can say where it belongs.
# "?[]" is the one suffix that puts a marker before brackets, and it stands alone: it says of the items, not of the value,
# that they may be missing (group `optional_items`). "?[N]", "??[]" and "?[]?" are not read.
MULTIPLICITY_PATTERN = (
    r"^(?P<concept>[a-zA-Z_][a-zA-Z0-9_]*(?:\.[a-zA-Z_][a-zA-Z0-9_]*)*)"
    r"(?:(?P<optional_items>\?\[\])|(?:\[(?P<brackets>\d*)\])?(?P<marker>\?\??|!)?)$"
)


OPTIONAL_ITEMS_SUFFIX = "?[]"
"""The suffix of an open list whose items may be missing."""


# A concept reference followed by any run of brackets and presence symbols, which `MULTIPLICITY_PATTERN` reads only when it
# is one multiplicity suffix then one marker. What this matches and that pattern does not is a marker written twice or
# before the brackets, such as `Text?!` or `Text??[]`, `Text?[]` aside.
# One group reads the whole run, so that a reference of any length is read in one pass: whether it holds a marker is asked apart.
_SUFFIX_RUN_PATTERN = r"^[a-zA-Z_][a-zA-Z0-9_]*(?:\.[a-zA-Z_][a-zA-Z0-9_]*)*((?:\[\d*\]|[?!])+)$"


def has_misplaced_markers(*, concept_spec: str) -> bool:
    """Whether a concept reference the parser refuses is wrong by its presence markers alone: two of them, or one before its brackets."""
    if re.match(MULTIPLICITY_PATTERN, concept_spec) is not None:
        return False
    suffix_run = re.match(_SUFFIX_RUN_PATTERN, concept_spec)
    return suffix_run is not None and any(marker in suffix_run.group(1) for marker in "?!")


def normalize_variable_multiplicity(*, multiplicity: VariableMultiplicity | None) -> VariableMultiplicity | None:
    """Collapse a fixed count of one onto the single form the language says it already is.

    `Concept[1]` declares the same slot as `Concept` — a count of one is a way of spelling the count
    out, not a distinct multiplicity, and nothing wraps such a value in a list. Applying that here, at
    every site that builds a multiplicity from authored syntax or from caller arguments, is what makes
    the value `1` unrepresentable downstream: no consumer has to remember the rule, and none of them
    can re-derive it differently.

    `True` is left alone. `bool` is a subclass of `int` and `True == 1`, so a variable-length `[]` would
    otherwise collapse the way `[1]` does. An out-of-range count (`0`, from a caller that did not go
    through the parser) is left alone too: it is invalid, and silently repairing it would hide that.
    """
    if multiplicity is None or isinstance(multiplicity, bool):
        return multiplicity
    return None if multiplicity == 1 else multiplicity


def fixed_count_from_digits(*, digits: str, slot: str) -> int:
    """The count a run of digits from a `[N]` suffix writes, refused when it has more digits than any runtime allows.

    The digits are counted on the string, leading zeros aside, before they are converted, so a count of thousands of
    digits is refused by this typed error naming its slot rather than by Python's limit on converting long integer
    strings. Every runtime's maximum lies below the bound (`pipelex.core.pipes.declared_count_bounds`); whether the
    count passes the maximum in force is the load's check, not the parser's.

    Args:
        digits: The digits between the brackets, as `MULTIPLICITY_PATTERN` matched them.
        slot: Where the count is written, for the message, such as "'Text[...]'" or "the input 'items'".

    Raises:
        PipeVariableMultiplicityError: The count is written with more than `DECLARED_ITEM_COUNT_MAX_DIGITS` digits.
    """
    significant = digits.lstrip("0")
    significant_digits = len(significant)
    if significant_digits > DECLARED_ITEM_COUNT_MAX_DIGITS:
        msg = (
            f"The count declared for {slot} is written with {significant_digits} digits, more than any runtime allows: "
            f"a declared count has at most {DECLARED_ITEM_COUNT_MAX_DIGITS} digits."
        )
        raise PipeVariableMultiplicityError(msg)
    # Converted without its leading zeros, which may be thousands long: Python refuses to convert a string of more than
    # 4,300 digits, zeros included, and the bound above counts only the significant ones.
    return int(significant or "0")


def multiplicity_from_bracket_content(*, bracket_content: str | None) -> VariableMultiplicity | None:
    """The multiplicity an io-ref's bracket suffix denotes, already normalized.

    The three arms of the suffix grammar: no brackets is a single item, `[]` a variable-length list,
    `[N]` a fixed count — and `[1]` the single form, per `normalize_variable_multiplicity`. This is the
    only place bracket text becomes a multiplicity value; `parse_concept_with_multiplicity` layers the
    `N >= 1` rule on top, and callers that have already matched `MULTIPLICITY_PATTERN` themselves use
    this rather than re-deriving the arms.
    """
    if bracket_content is None:
        return None
    if bracket_content == "":
        return True
    return normalize_variable_multiplicity(multiplicity=fixed_count_from_digits(digits=bracket_content, slot="a slot"))


class AuthoredPresence(StrEnum):
    """The presence marker an author writes after a concept, on an input or on an output.

    The standard's wire holds two vocabularies, `PresenceMarker` for the inputs of a pipe and `OutputPresenceMarker` for
    its output, since `!` is written on inputs alone and `??` on outputs alone. The parser reads a marker before anything
    checks the side it is on, and one `StuffSpec` serves both sides, so this engine holds the four words as one type and
    turns one into the wire's word where a contract is built (`as_input_presence`, `as_output_presence`).
    """

    PLAIN = "plain"
    """No marker. An input is needed; an output is given by every run that completes."""

    OPTIONAL = "optional"
    """`?`. The value may be absent."""

    FORCE = "force"
    """`!`, on an input: the value is asserted to be there, and the run fails when it is absent."""

    TOLERANT = "tolerant"
    """`??`, on an output: the value may be absent, and becomes so when the pipe fails with a failure `??` tolerates."""

    @property
    def is_optional(self) -> bool:
        """Whether the value may be absent, which `?` and `??` both say: what the output contract states as `optional`."""
        match self:
            case AuthoredPresence.OPTIONAL | AuthoredPresence.TOLERANT:
                return True
            case AuthoredPresence.PLAIN | AuthoredPresence.FORCE:
                return False

    @property
    def is_plain(self) -> bool:
        """Whether no marker is written, which is what a plural slot always reports."""
        match self:
            case AuthoredPresence.PLAIN:
                return True
            case AuthoredPresence.OPTIONAL | AuthoredPresence.FORCE | AuthoredPresence.TOLERANT:
                return False

    @property
    def is_force(self) -> bool:
        """Whether the marker is the force assertion, `!`."""
        match self:
            case AuthoredPresence.FORCE:
                return True
            case AuthoredPresence.PLAIN | AuthoredPresence.OPTIONAL | AuthoredPresence.TOLERANT:
                return False

    @property
    def is_tolerant(self) -> bool:
        """Whether the marker is `??`, which lets a failure of the pipe become an absence."""
        match self:
            case AuthoredPresence.TOLERANT:
                return True
            case AuthoredPresence.PLAIN | AuthoredPresence.OPTIONAL | AuthoredPresence.FORCE:
                return False

    @property
    def symbol(self) -> str:
        """The suffix the marker is written as, the empty string for a plain slot: the inverse of `presence_from_symbol`."""
        match self:
            case AuthoredPresence.PLAIN:
                return ""
            case AuthoredPresence.OPTIONAL:
                return "?"
            case AuthoredPresence.FORCE:
                return "!"
            case AuthoredPresence.TOLERANT:
                return "??"

    def as_input_presence(self) -> PresenceMarker:
        """The word the standard's wire gives this marker on an input.

        Raises:
            PipeVariableMultiplicityError: For `??`, which no loaded input carries, since the blueprint refuses it there.
        """
        match self:
            case AuthoredPresence.PLAIN:
                return PresenceMarker.PLAIN
            case AuthoredPresence.OPTIONAL:
                return PresenceMarker.OPTIONAL
            case AuthoredPresence.FORCE:
                return PresenceMarker.FORCE
            case AuthoredPresence.TOLERANT:
                msg = "The marker '??' is written on an output, so no input contract can state it"
                raise PipeVariableMultiplicityError(msg)

    def as_output_presence(self) -> OutputPresenceMarker:
        """The word the standard's wire gives this marker on an output.

        Raises:
            PipeVariableMultiplicityError: For `!`, which no loaded output carries, since the blueprint refuses it there.
        """
        match self:
            case AuthoredPresence.PLAIN:
                return OutputPresenceMarker.PLAIN
            case AuthoredPresence.OPTIONAL:
                return OutputPresenceMarker.OPTIONAL
            case AuthoredPresence.TOLERANT:
                return OutputPresenceMarker.TOLERANT
            case AuthoredPresence.FORCE:
                msg = "The marker '!' is written on an input, so no output contract can state it"
                raise PipeVariableMultiplicityError(msg)


def presence_from_symbol(*, symbol: str | None) -> AuthoredPresence:
    """The presence marker an io-ref suffix symbol denotes: nothing is plain, `?` optional, `??` tolerant, `!` force.

    The symbol grammar is this engine's parser, not the standard's wire vocabulary, so it lives here beside
    `MULTIPLICITY_PATTERN`.
    """
    match symbol:
        case None | "":
            return AuthoredPresence.PLAIN
        case "?":
            return AuthoredPresence.OPTIONAL
        case "??":
            return AuthoredPresence.TOLERANT
        case "!":
            return AuthoredPresence.FORCE
        case _:
            msg = f"Invalid presence marker symbol: '{symbol}'. Expected '?', '??', '!', or nothing."
            raise PipeVariableMultiplicityError(msg)


class VariableMultiplicityResolution(BaseModel):
    """Result of resolving output multiplicity settings between base and override values."""

    resolved_multiplicity: VariableMultiplicity | None = Field(description="The final multiplicity value to use after resolution")
    is_multiple_outputs_enabled: bool = Field(description="Whether multiple values should be expected/generated")
    specific_output_count: int | None = Field(default=None, description="Exact number of items to expect/generate, if specified")


def make_variable_multiplicity(*, nb_items: int | None, multiple_items: bool | None) -> VariableMultiplicity | None:
    """This function takes two mutually exclusive parameters that control how many items a variable can have
    and converts them into a single VariableMultiplicity type.

    Args:
        nb_items: Specific number of outputs to generate. If provided and truthy,
                  takes precedence over multiple_output.
        multiple_items: Boolean flag indicating whether to generate multiple outputs.
                        If True, lets the LLM decide how many outputs to generate.

    Examples:
        >>> make_variable_multiplicity(nb_items=3, multiple_items=None)
        3
        >>> make_variable_multiplicity(nb_items=None, multiple_items=True)
        True
        >>> print(make_variable_multiplicity(nb_items=None, multiple_items=False))
        None
        >>> make_variable_multiplicity(nb_items=0, multiple_items=True)
        True
        >>> print(make_variable_multiplicity(nb_items=1, multiple_items=True))  # a count of one is the single form
        None

    """
    variable_multiplicity: VariableMultiplicity | None
    if nb_items:
        variable_multiplicity = nb_items
    elif multiple_items:
        variable_multiplicity = True
    else:
        variable_multiplicity = None
    return normalize_variable_multiplicity(multiplicity=variable_multiplicity)


def is_multiple_multiplicity(*, multiplicity: VariableMultiplicity | None) -> bool:
    """Whether a multiplicity denotes a list of items.

    True for a variable-length list (`[]`) and for a fixed count above one (`[N]`, N > 1).
    A fixed count of exactly one (`[1]`) stays single: no list framing.
    """
    if multiplicity is None:
        return False
    if isinstance(multiplicity, bool):
        return multiplicity
    return multiplicity > 1


def fixed_item_count(*, multiplicity: VariableMultiplicity | None) -> int | None:
    """The exact item count when the multiplicity is a fixed count above one, else None.

    Both a variable-length list (`True`) and a single item (`None` or `[1]`) report None —
    only a genuine fixed-length list carries a count. The bool check must come first:
    `True` is an `int` in Python and would otherwise read as a count of 1.
    """
    if multiplicity is None or isinstance(multiplicity, bool):
        return None
    return multiplicity if multiplicity > 1 else None


def multiplicity_kind(*, multiplicity: VariableMultiplicity | None) -> MethodOutputMultiplicityMismatchExpected:
    """The kind of a multiplicity as a problem names it: one item, a list, or a list of a fixed length.

    A fixed count of one (`[1]`) is one item, as everywhere else in the chain.
    """
    if fixed_item_count(multiplicity=multiplicity) is not None:
        return MethodOutputMultiplicityMismatchExpected.FIXED
    if is_multiple_multiplicity(multiplicity=multiplicity):
        return MethodOutputMultiplicityMismatchExpected.LIST
    return MethodOutputMultiplicityMismatchExpected.SINGLE


class MultiplicityParseResult(BaseModel):
    concept_ref_or_code: str
    multiplicity: int | bool | None
    presence: AuthoredPresence = AuthoredPresence.PLAIN
    optional_items: bool = False
    """Whether the reference is written `X?[]`, an open list whose items may be missing. Its presence is plain: the list itself never is."""


def parse_concept_with_multiplicity(concept_ref_or_code: str) -> MultiplicityParseResult:
    """Parse a concept specification string to extract concept, multiplicity, and presence.

    Supported formats:
    - "ConceptName" -> (ConceptName, None, plain)
    - "ConceptName[]" -> (ConceptName, True, plain)
    - "ConceptName[5]" -> (ConceptName, 5, plain)
    - "ConceptName[1]" -> (ConceptName, None, plain) — a count of one IS the single form
    - "ConceptName?" -> (ConceptName, None, optional)
    - "ConceptName??" -> (ConceptName, None, tolerant)
    - "ConceptName!" -> (ConceptName, None, force)
    - "ConceptName?[]" -> (ConceptName, True, plain), with `optional_items`: an open list whose items may be missing
    - "domain.ConceptName" and any of the suffixes above on a qualified ref

    The parser accepts multiplicity + presence combinations ("ConceptName[]?") so that callers with
    context (blueprint input vs output validation) can reject them with a precise, typed error; the
    D1 v1 rule that markers are mutually exclusive with multiplicity is NOT enforced here.

    A fixed count of one collapses to the single form here (see `normalize_variable_multiplicity`), so
    the value `1` never leaves the parser and no consumer downstream can frame a `[1]` slot as a
    one-item list. The collapse is canonicalizing, not lossy in meaning: re-rendering a parsed
    "ConceptName[1]" yields "ConceptName", the other spelling of the same slot.

    Args:
        concept_ref_or_code: Concept specification string with optional multiplicity brackets
            and optional presence marker (order fixed: multiplicity then presence)

    Returns:
        MultiplicityParseResult with concept (without suffixes), multiplicity, and presence

    Raises:
        PipeVariableMultiplicityError: If the concept specification has invalid syntax
            or if multiplicity is zero or negative (a pipe must produce at least one output)
    """
    match = re.match(MULTIPLICITY_PATTERN, concept_ref_or_code)

    if not match:
        msg = (
            f"Invalid concept specification syntax: '{concept_ref_or_code}'. "
            f"Expected format: 'ConceptName' or 'domain.ConceptName' with an optional multiplicity "
            f"suffix ('[]' or '[N]') and/or an optional presence marker ('?', '??' or '!') after it, "
            f"or with '?[]' for a list whose items may be missing, "
            f"where concept and domain names must start with a letter or underscore."
        )
        raise PipeVariableMultiplicityError(msg)

    extracted_concept = match.group("concept")
    if match.group("optional_items") is not None:
        return MultiplicityParseResult(concept_ref_or_code=extracted_concept, multiplicity=True, optional_items=True)
    bracket_content = match.group("brackets")
    marker_symbol = match.group("marker")

    # The bracket content is `\d*`: None (no brackets), "" (`[]`), or digits (`[N]`). Only the digit arm can be out
    # of range, and it is refused before the suffix is projected onto a multiplicity: first a count written with more
    # digits than any runtime allows, on the string, then a count below one.
    if bracket_content and fixed_count_from_digits(digits=bracket_content, slot=f"'{extracted_concept}'") <= 0:
        msg = f"Invalid multiplicity value in '{concept_ref_or_code}': multiplicity must be at least 1. A pipe must produce at least one output."
        raise PipeVariableMultiplicityError(msg)
    multiplicity = multiplicity_from_bracket_content(bracket_content=bracket_content)

    return MultiplicityParseResult(
        concept_ref_or_code=extracted_concept,
        multiplicity=multiplicity,
        presence=presence_from_symbol(symbol=marker_symbol),
    )


def is_multiplicity_compatible(*, source_multiplicity: VariableMultiplicity | None, target_multiplicity: VariableMultiplicity | None) -> bool:
    """Check if a source multiplicity is compatible with a target multiplicity.

    This is used to validate that a pipe's output multiplicity can fulfill a required output multiplicity.
    For example, when validating a PipeSequence, the last step's output multiplicity (source) must be
    compatible with the sequence's declared output multiplicity (target).

    Compatibility rules:
    - A fixed count of one is normalized to the single form on both sides before any of the rules below
    - If target is None (single item), source must also be None
    - If target is True (variable list), source can be True OR any integer N >= 2
      (a fixed count is compatible with a variable-length expectation; a count of one is the
      single form and does not fulfill a list expectation)
    - If target is an integer N (fixed count), source must be exactly N

    Args:
        source_multiplicity: The actual multiplicity provided (e.g., from a sub-pipe's output)
        target_multiplicity: The required/expected multiplicity (e.g., declared on a sequence)

    Returns:
        True if source_multiplicity can fulfill target_multiplicity, False otherwise

    Examples:
        >>> is_multiplicity_compatible(source_multiplicity=None, target_multiplicity=None)
        True
        >>> is_multiplicity_compatible(source_multiplicity=True, target_multiplicity=True)
        True
        >>> is_multiplicity_compatible(source_multiplicity=3, target_multiplicity=True)  # Fixed count fulfills variable expectation
        True
        >>> is_multiplicity_compatible(source_multiplicity=True, target_multiplicity=3)  # Variable cannot fulfill fixed expectation
        False
        >>> is_multiplicity_compatible(source_multiplicity=3, target_multiplicity=3)
        True
        >>> is_multiplicity_compatible(source_multiplicity=3, target_multiplicity=5)  # Different fixed counts are incompatible
        False
        >>> is_multiplicity_compatible(source_multiplicity=None, target_multiplicity=True)  # Single cannot fulfill list expectation
        False
        >>> is_multiplicity_compatible(source_multiplicity=1, target_multiplicity=None)  # `[1]` IS the single form
        True
        >>> is_multiplicity_compatible(source_multiplicity=1, target_multiplicity=True)  # ...so it is not a list
        False
    """
    # `[1]` is the single form (`normalize_variable_multiplicity`), so it must compare as one on both
    # sides: a `[1]` step output fulfills a bare single declaration, and vice versa. Normalizing here
    # rather than trusting the parser keeps this helper's answer the same for a caller that built the
    # value itself.
    source_multiplicity = normalize_variable_multiplicity(multiplicity=source_multiplicity)
    target_multiplicity = normalize_variable_multiplicity(multiplicity=target_multiplicity)

    # Case 1: Target expects single item (None)
    if target_multiplicity is None:
        return source_multiplicity is None

    # Case 2: Target expects variable-length list (True)
    if target_multiplicity is True:
        # Accept True (variable) or any integer (fixed count)
        # Both represent "multiple items", just with different specificity
        # Note: We must explicitly check for bool first because bool is a subclass of int in Python
        # isinstance(False, int) returns True, which would incorrectly match False as a valid multiplicity
        return source_multiplicity is True or (isinstance(source_multiplicity, int) and not isinstance(source_multiplicity, bool))

    # Case 3: Target expects fixed count (integer)
    # Source must match exactly, but must not be a boolean
    # Note: We must explicitly check for bool first because bool is a subclass of int in Python
    # True == 1 evaluates to True, which would incorrectly match True (variable list) as compatible with 1 (fixed count)
    if isinstance(source_multiplicity, bool):
        return False
    return source_multiplicity == target_multiplicity


def format_concept_with_multiplicity(
    concept_code_or_string: str,
    *,
    multiplicity: VariableMultiplicity | None,
    presence: AuthoredPresence = AuthoredPresence.PLAIN,
    optional_items: bool = False,
) -> str:
    """Format a concept code or string with multiplicity and presence notation.

    This is the reverse operation of parse_concept_with_multiplicity.

    Args:
        concept_code_or_string: The concept code or string (e.g., "ConceptName" or "domain.ConceptName")
        multiplicity: The multiplicity value:
            - None: single item (no brackets)
            - True: variable-length list (empty brackets [])
            - int: fixed-length list (brackets with number [N])
        presence: The presence marker, rendered after the multiplicity suffix ("" / "?" / "??" / "!")
        optional_items: Whether the items of an open list may be missing, rendered as "?[]"

    Returns:
        Formatted concept specification string with multiplicity and presence notation

    Examples:
        >>> format_concept_with_multiplicity("Text", multiplicity=None)
        "Text"
        >>> format_concept_with_multiplicity("Text", multiplicity=True)
        "Text[]"
        >>> format_concept_with_multiplicity("Text", multiplicity=3)
        "Text[3]"
        >>> format_concept_with_multiplicity("Text", multiplicity=None, presence=AuthoredPresence.OPTIONAL)
        "Text?"
        >>> format_concept_with_multiplicity("domain.Text", multiplicity=None, presence=AuthoredPresence.FORCE)
        "domain.Text!"
        >>> format_concept_with_multiplicity("Text", multiplicity=True, optional_items=True)
        "Text?[]"
    """
    if optional_items:
        return f"{concept_code_or_string}{OPTIONAL_ITEMS_SUFFIX}"
    multiplicity_suffix: str
    if multiplicity is None:
        # Single item - no brackets
        multiplicity_suffix = ""
    elif multiplicity is True:
        # Variable-length list - empty brackets
        multiplicity_suffix = "[]"
    else:
        # Fixed-length list - brackets with number
        multiplicity_suffix = f"[{multiplicity}]"
    return f"{concept_code_or_string}{multiplicity_suffix}{presence.symbol}"
