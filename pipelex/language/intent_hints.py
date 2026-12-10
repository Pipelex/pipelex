"""Intent hints — the language-standard knowledge shared by every hints consumer.

Single owner, inside pipelex, of the MTHDS hints vocabularies (spec: `mthds/docs/spec/intent-hints.md`):
the seven defined keys, `intent`, `role` and `part` for a value and `stage`, `task`, `focus` and `stakes` for a
step, the closed word list of each, the one precedence
implementation (`merge_hints`), and the applicability judgments. The refinement-chain walks stay where
they are (crate normalization, the input-form deriver); they all call the merge defined here so the
standard's key-by-key precedence has exactly one implementation.

The `intent` vocabulary and the value classes each of its words applies to are the `mthds` package's
(`mthds.protocol.intent_hints`), read here rather than copied: this module re-exports its `IntentWord`
and maps pipelex's own site classification, `HintSiteValueKind`, onto its `IntentSiteClass`. The
vocabularies are the ones the standard pinned at 11.2.0, which added the four pipe keys; 11.1.0 had added
`webpage` for a document-valued site. Hints are non-normative: nothing in this module participates in any verdict or execution decision.
"""

from collections.abc import Sequence
from enum import StrEnum

from mthds.protocol.intent_hints import FocusWord, IntentSiteClass, IntentWord, StageWord, StakesWord, TaskWord

INTENT_HINT_KEY = "intent"
"""The key whose word says what a value is: prose, a label, a rating, a photo..."""

ROLE_HINT_KEY = "role"
"""The key whose word says what part an input slot plays in the job the method does."""

PART_HINT_KEY = "part"
"""The key whose word says what part of its record a structure field is."""

STAGE_HINT_KEY = "stage"
"""The pipe key whose word says where a step sits in the method's arc: intake, analysis, judgment, delivery..."""

TASK_HINT_KEY = "task"
"""The pipe key whose word says what kind of work a step does: extraction, scoring, decision, writing..."""

FOCUS_HINT_KEY = "focus"
"""The pipe key whose word says how much a step matters to a person reading the method."""

STAKES_HINT_KEY = "stakes"
"""The pipe key whose word says what a mistake at a step costs."""

VALUE_HINT_KEYS = frozenset({INTENT_HINT_KEY, ROLE_HINT_KEY, PART_HINT_KEY})
"""The keys that describe a value, which apply to a concept, a structure field or an input slot, never to a pipe."""

PIPE_HINT_KEYS = frozenset({STAGE_HINT_KEY, TASK_HINT_KEY, FOCUS_HINT_KEY, STAKES_HINT_KEY})
"""The keys that describe a step, which apply to a pipe only (spec: intent-hints.md, "The Pipe Vocabularies")."""

KNOWN_HINT_KEYS = VALUE_HINT_KEYS | PIPE_HINT_KEYS
"""Keys defined by the pinned standard version; anything else is preserved-but-warned content."""


class RoleWord(StrEnum):
    """The closed `role` vocabulary: what part an input plays in the job, from what changes every run to what rarely does."""

    SUBJECT = "subject"
    CONTEXT = "context"
    GUIDANCE = "guidance"
    REFERENCE = "reference"
    SETTING = "setting"


class PartWord(StrEnum):
    """The closed `part` vocabulary: what part of its record a structure field is."""

    TITLE = "title"
    SUMMARY = "summary"
    VERDICT = "verdict"
    METRIC = "metric"
    BODY = "body"
    EVIDENCE = "evidence"
    DETAIL = "detail"

    @property
    def is_held_once(self) -> bool:
        """Whether one structure should give this part to one field at most: its title, its summary and its verdict."""
        match self:
            case PartWord.TITLE | PartWord.SUMMARY | PartWord.VERDICT:
                return True
            case PartWord.METRIC | PartWord.BODY | PartWord.EVIDENCE | PartWord.DETAIL:
                return False


PIPE_HINT_VOCABULARIES: dict[str, tuple[str, ...]] = {
    STAGE_HINT_KEY: tuple(StageWord),
    TASK_HINT_KEY: tuple(TaskWord),
    FOCUS_HINT_KEY: tuple(FocusWord),
    STAKES_HINT_KEY: tuple(StakesWord),
}
"""The words of each pipe key, in the standard's order, from the protocol's closed vocabularies (`mthds.protocol.intent_hints`)."""


class HintSiteValueKind(StrEnum):
    """What a site's value is, for applicability judgment.

    Callers classify their site with their own structural knowledge (field types; refinement chains
    reaching a native; description-only concepts are text-valued; plural sites judged per item for an
    intent word) and hand the classification here. The text, number, date and time kinds are also the
    standard's value classes, which decide where a contract fact applies (`pipelex.language.contract_facts`).
    """

    TEXT_VALUED = "text_valued"
    NUMBER_VALUED = "number_valued"
    DATE_VALUED = "date_valued"
    TIME_VALUED = "time_valued"
    IMAGE_VALUED = "image_valued"
    DOCUMENT_VALUED = "document_valued"
    AUDIO_VALUED = "audio_valued"
    OTHER = "other"

    @property
    def is_text_valued(self) -> bool:
        match self:
            case HintSiteValueKind.TEXT_VALUED:
                return True
            case (
                HintSiteValueKind.NUMBER_VALUED
                | HintSiteValueKind.DATE_VALUED
                | HintSiteValueKind.TIME_VALUED
                | HintSiteValueKind.IMAGE_VALUED
                | HintSiteValueKind.DOCUMENT_VALUED
                | HintSiteValueKind.AUDIO_VALUED
                | HintSiteValueKind.OTHER
            ):
                return False

    @property
    def is_number_valued(self) -> bool:
        match self:
            case HintSiteValueKind.NUMBER_VALUED:
                return True
            case (
                HintSiteValueKind.TEXT_VALUED
                | HintSiteValueKind.DATE_VALUED
                | HintSiteValueKind.TIME_VALUED
                | HintSiteValueKind.IMAGE_VALUED
                | HintSiteValueKind.DOCUMENT_VALUED
                | HintSiteValueKind.AUDIO_VALUED
                | HintSiteValueKind.OTHER
            ):
                return False

    @property
    def intent_site_class(self) -> IntentSiteClass | None:
        """The standard's value class this kind of site is judged as for an `intent` word, if any.

        Dates, times and audio recordings take no intent word of this version, nor does any other site,
        so they map to no class and every word is inapplicable on them.
        """
        match self:
            case HintSiteValueKind.TEXT_VALUED:
                return IntentSiteClass.TEXT
            case HintSiteValueKind.NUMBER_VALUED:
                return IntentSiteClass.NUMBER
            case HintSiteValueKind.IMAGE_VALUED:
                return IntentSiteClass.IMAGE
            case HintSiteValueKind.DOCUMENT_VALUED:
                return IntentSiteClass.DOCUMENT
            case HintSiteValueKind.DATE_VALUED | HintSiteValueKind.TIME_VALUED | HintSiteValueKind.AUDIO_VALUED | HintSiteValueKind.OTHER:
                return None

    @property
    def is_file_valued(self) -> bool:
        """Whether a value of this kind is a file: an image, a document or an audio recording."""
        match self:
            case HintSiteValueKind.IMAGE_VALUED | HintSiteValueKind.DOCUMENT_VALUED | HintSiteValueKind.AUDIO_VALUED:
                return True
            case (
                HintSiteValueKind.TEXT_VALUED
                | HintSiteValueKind.NUMBER_VALUED
                | HintSiteValueKind.DATE_VALUED
                | HintSiteValueKind.TIME_VALUED
                | HintSiteValueKind.OTHER
            ):
                return False


class FieldShape(StrEnum):
    """The shape of a structure field, beyond its value kind, that decides where a `part` word applies."""

    # A field holding one value of its value kind, a concept-typed field included.
    SCALAR = "scalar"
    # An enumeration field: `choices` declared.
    ENUMERATION = "enumeration"
    # A `boolean` field.
    BOOLEAN = "boolean"
    # A concept-typed field whose concept is a verdict native, `YesNo`, `Choice` or `Rating`, or refines one.
    VERDICT_NATIVE = "verdict_native"
    # A `list` field, judged as a whole and never by its item.
    LIST = "list"
    # Any other field: a `dict`, or a concept field holding a structure.
    OTHER = "other"

    @property
    def is_scalar(self) -> bool:
        match self:
            case FieldShape.SCALAR:
                return True
            case FieldShape.ENUMERATION | FieldShape.BOOLEAN | FieldShape.VERDICT_NATIVE | FieldShape.LIST | FieldShape.OTHER:
                return False


def merge_hints(layers: Sequence[dict[str, str] | None]) -> dict[str, str] | None:
    """Merge hint layers key by key, ordered farthest to nearest — a later layer wins.

    The one precedence implementation: the refinement chain (base before refiner) and the
    site-over-concept merge (concept layer before site layer) both express their order here.
    An empty result is `None` — absent hints are an absent member, never an empty table.
    """
    merged: dict[str, str] = {}
    for layer in layers:
        if layer:
            merged.update(layer)
    # Sorted here too: merged results are installed via model_copy(update=...), which bypasses the
    # blueprint validators that sort authored tables, yet still reach canonical serialization.
    return dict(sorted(merged.items())) or None


def is_intent_word_known(word: str) -> bool:
    return word in set(IntentWord)


def is_role_word_known(*, word: str) -> bool:
    return word in set(RoleWord)


def is_part_word_known(*, word: str) -> bool:
    return word in set(PartWord)


def intent_applicable_kinds(*, word: IntentWord) -> frozenset[HintSiteValueKind]:
    """The site value kinds an intent word applies to: those whose value class the `mthds` package lists for it.

    The applicability itself is `IntentWord.site_classes`, which the `mthds` package states exhaustively over
    the vocabulary, so a word the standard adds arrives with its applicability (unknown raw words are filtered
    out by `is_intent_word_known` upstream).
    """
    return frozenset(kind for kind in HintSiteValueKind if intent_word_applies(word, site_kind=kind))


def intent_word_applies(word: IntentWord, *, site_kind: HintSiteValueKind) -> bool:
    """Whether an intent word applies to a site of the given value kind."""
    site_class = site_kind.intent_site_class
    return site_class is not None and site_class in word.site_classes


def part_word_applies(*, word: PartWord, site_kind: HintSiteValueKind, field_shape: FieldShape) -> bool:
    """Whether a `part` word applies to a structure field, judged against the field itself, never a list field's item.

    `title` and `summary` take a text-valued field, `metric` a number-valued one, `verdict` an enumeration, a boolean,
    a number-valued field or a verdict native, and `body`, `evidence` and `detail` any field.
    """
    match word:
        case PartWord.BODY | PartWord.EVIDENCE | PartWord.DETAIL:
            return True
        case PartWord.TITLE | PartWord.SUMMARY:
            return field_shape.is_scalar and site_kind.is_text_valued
        case PartWord.METRIC:
            return field_shape.is_scalar and site_kind.is_number_valued
        case PartWord.VERDICT:
            match field_shape:
                case FieldShape.ENUMERATION | FieldShape.BOOLEAN | FieldShape.VERDICT_NATIVE:
                    return True
                case FieldShape.SCALAR:
                    return site_kind.is_number_valued
                case FieldShape.LIST | FieldShape.OTHER:
                    return False


def applicable_intent(hints: dict[str, str] | None, *, site_kind: HintSiteValueKind) -> IntentWord | None:
    """The effective `intent` word, only when it is known AND applicable to the site.

    The deriver's and the lint's shared question: absent, unknown, and inapplicable intents all
    answer `None`, leaving the consumer on its own semantic-layer defaults.
    """
    if not hints:
        return None
    word = hints.get(INTENT_HINT_KEY)
    if word is None or not is_intent_word_known(word):
        return None
    intent = IntentWord(word)
    if not intent_word_applies(intent, site_kind=site_kind):
        return None
    return intent
