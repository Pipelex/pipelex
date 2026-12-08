from enum import StrEnum

from pipelex.core.concepts.native.exceptions import NativeConceptDefinitionError
from pipelex.core.concepts.validation import is_concept_ref_or_code_valid
from pipelex.core.domains.domain import SpecialDomain
from pipelex.core.qualified_ref import QualifiedRef
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.choice_content import ChoiceContent
from pipelex.core.stuffs.composite_content import CompositeContent
from pipelex.core.stuffs.date_content import DateContent
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.dynamic_content import DynamicContent
from pipelex.core.stuffs.html_content import HtmlContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.json_content import JSONContent
from pipelex.core.stuffs.markdown_content import MarkdownContent
from pipelex.core.stuffs.number_content import NumberContent
from pipelex.core.stuffs.page_content import PageContent
from pipelex.core.stuffs.rating_content import RatingContent
from pipelex.core.stuffs.search_result_content import SearchResultContent
from pipelex.core.stuffs.text_and_images_content import TextAndImagesContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.core.stuffs.time_content import TimeContent
from pipelex.core.stuffs.transcript_content import TranscriptContent, TranscriptSegmentContent
from pipelex.core.stuffs.yes_no_content import YesNoContent
from pipelex.language.intent_hints import HintSiteValueKind


class NativeConceptCode(StrEnum):
    DYNAMIC = "Dynamic"
    TEXT = "Text"
    MARKDOWN = "Markdown"
    IMAGE = "Image"
    DOCUMENT = "Document"
    AUDIO = "Audio"
    TRANSCRIPT = "Transcript"
    TRANSCRIPT_SEGMENT = "TranscriptSegment"
    HTML = "Html"
    TEXT_AND_IMAGES = "TextAndImages"
    NUMBER = "Number"
    YES_NO = "YesNo"
    CHOICE = "Choice"
    RATING = "Rating"
    DATE = "Date"
    TIME = "Time"
    PAGE = "Page"
    JSON = "JSON"
    SEARCH_RESULT = "SearchResult"
    ANYTHING = "Anything"
    COMPOSITE = "Composite"

    @property
    def as_output_multiple_indeterminate(self) -> str:
        return f"{self.value}[]"

    @property
    def is_composite(self) -> bool:
        """Whether this native concept can hold a named composition (a PipeParallel combination)."""
        match self:
            case NativeConceptCode.COMPOSITE:
                return True
            case (
                NativeConceptCode.DYNAMIC
                | NativeConceptCode.TEXT
                | NativeConceptCode.MARKDOWN
                | NativeConceptCode.IMAGE
                | NativeConceptCode.DOCUMENT
                | NativeConceptCode.AUDIO
                | NativeConceptCode.TRANSCRIPT
                | NativeConceptCode.TRANSCRIPT_SEGMENT
                | NativeConceptCode.HTML
                | NativeConceptCode.TEXT_AND_IMAGES
                | NativeConceptCode.NUMBER
                | NativeConceptCode.YES_NO
                | NativeConceptCode.CHOICE
                | NativeConceptCode.RATING
                | NativeConceptCode.DATE
                | NativeConceptCode.TIME
                | NativeConceptCode.PAGE
                | NativeConceptCode.JSON
                | NativeConceptCode.SEARCH_RESULT
                | NativeConceptCode.ANYTHING
            ):
                return False

    @property
    def site_value_kind(self) -> HintSiteValueKind:
        """What a value of this native is, for intent-hint applicability and the contract facts' value classes.

        `Text` and `Markdown` (which refines it) are text-valued, `Number` number-valued, `Date` date-valued and `Time`
        time-valued, the standard's value classes. `Image` is image-valued, `Document` document-valued and `Audio`
        audio-valued, which only the intent words `photo`, `screenshot`, `scan` and `webpage` and a file-valued output care about.
        Every other native is a structured site holding no plain value, the verdict natives `YesNo`, `Choice` and
        `Rating` and the `Transcript` and its `TranscriptSegment` included.
        """
        match self:
            case NativeConceptCode.TEXT | NativeConceptCode.MARKDOWN:
                return HintSiteValueKind.TEXT_VALUED
            case NativeConceptCode.NUMBER:
                return HintSiteValueKind.NUMBER_VALUED
            case NativeConceptCode.DATE:
                return HintSiteValueKind.DATE_VALUED
            case NativeConceptCode.TIME:
                return HintSiteValueKind.TIME_VALUED
            case NativeConceptCode.IMAGE:
                return HintSiteValueKind.IMAGE_VALUED
            case NativeConceptCode.DOCUMENT:
                return HintSiteValueKind.DOCUMENT_VALUED
            case NativeConceptCode.AUDIO:
                return HintSiteValueKind.AUDIO_VALUED
            case (
                NativeConceptCode.DYNAMIC
                | NativeConceptCode.TRANSCRIPT
                | NativeConceptCode.TRANSCRIPT_SEGMENT
                | NativeConceptCode.HTML
                | NativeConceptCode.TEXT_AND_IMAGES
                | NativeConceptCode.YES_NO
                | NativeConceptCode.CHOICE
                | NativeConceptCode.RATING
                | NativeConceptCode.PAGE
                | NativeConceptCode.JSON
                | NativeConceptCode.SEARCH_RESULT
                | NativeConceptCode.ANYTHING
                | NativeConceptCode.COMPOSITE
            ):
                return HintSiteValueKind.OTHER

    @property
    def is_verdict_native(self) -> bool:
        """Whether a field typed by this native holds a verdict: `YesNo`, `Choice` or `Rating`, which a `part = "verdict"` takes."""
        match self:
            case NativeConceptCode.YES_NO | NativeConceptCode.CHOICE | NativeConceptCode.RATING:
                return True
            case (
                NativeConceptCode.TEXT
                | NativeConceptCode.MARKDOWN
                | NativeConceptCode.NUMBER
                | NativeConceptCode.DATE
                | NativeConceptCode.TIME
                | NativeConceptCode.IMAGE
                | NativeConceptCode.DOCUMENT
                | NativeConceptCode.AUDIO
                | NativeConceptCode.TRANSCRIPT
                | NativeConceptCode.TRANSCRIPT_SEGMENT
                | NativeConceptCode.DYNAMIC
                | NativeConceptCode.HTML
                | NativeConceptCode.TEXT_AND_IMAGES
                | NativeConceptCode.PAGE
                | NativeConceptCode.JSON
                | NativeConceptCode.SEARCH_RESULT
                | NativeConceptCode.ANYTHING
                | NativeConceptCode.COMPOSITE
            ):
                return False

    @property
    def refined_native(self) -> "NativeConceptCode | None":
        """The native concept this one refines, or None when it refines none.

        `Markdown` refines `Text`: a Markdown value is a text, so it is accepted wherever a `Text` is,
        while a plain `Text` is not a Markdown. Its content class subclasses the refined one's, which
        gives it the same shape, so compatibility with such a native is decided by lineage and never
        by shape (`ConceptLibrary.is_compatible`).
        """
        match self:
            case NativeConceptCode.MARKDOWN:
                return NativeConceptCode.TEXT
            case (
                NativeConceptCode.DYNAMIC
                | NativeConceptCode.TEXT
                | NativeConceptCode.IMAGE
                | NativeConceptCode.DOCUMENT
                | NativeConceptCode.AUDIO
                | NativeConceptCode.TRANSCRIPT
                | NativeConceptCode.TRANSCRIPT_SEGMENT
                | NativeConceptCode.HTML
                | NativeConceptCode.TEXT_AND_IMAGES
                | NativeConceptCode.NUMBER
                | NativeConceptCode.YES_NO
                | NativeConceptCode.CHOICE
                | NativeConceptCode.RATING
                | NativeConceptCode.DATE
                | NativeConceptCode.TIME
                | NativeConceptCode.PAGE
                | NativeConceptCode.JSON
                | NativeConceptCode.SEARCH_RESULT
                | NativeConceptCode.ANYTHING
                | NativeConceptCode.COMPOSITE
            ):
                return None

    @property
    def is_pinned_by_the_standard(self) -> bool:
        """Whether the MTHDS standard's page pins this native's definition, which `pinned_blueprints.py` copies.

        `Markdown` is the one native Pipelex defines ahead of the standard: its blueprint in
        `pinned_blueprints.py` is Pipelex's own until the standard's page defines it, and the day it
        does, this returns True for it and `PINNED_NATIVES_MTHDS_VERSION` moves to the version that
        re-pinned the set. The conformance test against the page reads only the natives this is True for.
        """
        match self:
            case NativeConceptCode.MARKDOWN:
                return False
            case (
                NativeConceptCode.DYNAMIC
                | NativeConceptCode.TEXT
                | NativeConceptCode.IMAGE
                | NativeConceptCode.DOCUMENT
                | NativeConceptCode.AUDIO
                | NativeConceptCode.TRANSCRIPT
                | NativeConceptCode.TRANSCRIPT_SEGMENT
                | NativeConceptCode.HTML
                | NativeConceptCode.TEXT_AND_IMAGES
                | NativeConceptCode.NUMBER
                | NativeConceptCode.YES_NO
                | NativeConceptCode.CHOICE
                | NativeConceptCode.RATING
                | NativeConceptCode.DATE
                | NativeConceptCode.TIME
                | NativeConceptCode.PAGE
                | NativeConceptCode.JSON
                | NativeConceptCode.SEARCH_RESULT
                | NativeConceptCode.ANYTHING
                | NativeConceptCode.COMPOSITE
            ):
                return True

    @property
    def is_file(self) -> bool:
        """Whether a value of this native is a file, given by its url: `Image`, `Document` and `Audio`.

        A concept that is or refines one of these takes `{"url": ...}` as the file itself, whatever the url's suffix,
        so a `.csv` or `.xlsx` url there is never a table of rows (`ConceptProviderAbstract.is_file_concept`).
        """
        match self:
            case NativeConceptCode.IMAGE | NativeConceptCode.DOCUMENT | NativeConceptCode.AUDIO:
                return True
            case (
                NativeConceptCode.DYNAMIC
                | NativeConceptCode.TRANSCRIPT
                | NativeConceptCode.TRANSCRIPT_SEGMENT
                | NativeConceptCode.TEXT
                | NativeConceptCode.MARKDOWN
                | NativeConceptCode.HTML
                | NativeConceptCode.TEXT_AND_IMAGES
                | NativeConceptCode.NUMBER
                | NativeConceptCode.YES_NO
                | NativeConceptCode.CHOICE
                | NativeConceptCode.RATING
                | NativeConceptCode.DATE
                | NativeConceptCode.TIME
                | NativeConceptCode.PAGE
                | NativeConceptCode.JSON
                | NativeConceptCode.SEARCH_RESULT
                | NativeConceptCode.ANYTHING
                | NativeConceptCode.COMPOSITE
            ):
                return False

    @property
    def concept_ref(self) -> str:
        return f"{SpecialDomain.NATIVE}.{self.value}"

    @property
    def structure_class_name(self) -> str:
        return f"{self.value}Content"

    @property
    def structure_class(self) -> type | None:
        """Get the structure class for this native concept.

        Returns:
            The structure class, or None if this concept doesn't have a dedicated content class
        """
        match self:
            case NativeConceptCode.DYNAMIC:
                return DynamicContent
            case NativeConceptCode.TEXT:
                return TextContent
            case NativeConceptCode.MARKDOWN:
                return MarkdownContent
            case NativeConceptCode.IMAGE:
                return ImageContent
            case NativeConceptCode.DOCUMENT:
                return DocumentContent
            case NativeConceptCode.AUDIO:
                return AudioContent
            case NativeConceptCode.TRANSCRIPT:
                return TranscriptContent
            case NativeConceptCode.TRANSCRIPT_SEGMENT:
                return TranscriptSegmentContent
            case NativeConceptCode.HTML:
                return HtmlContent
            case NativeConceptCode.TEXT_AND_IMAGES:
                return TextAndImagesContent
            case NativeConceptCode.NUMBER:
                return NumberContent
            case NativeConceptCode.YES_NO:
                return YesNoContent
            case NativeConceptCode.CHOICE:
                return ChoiceContent
            case NativeConceptCode.RATING:
                return RatingContent
            case NativeConceptCode.DATE:
                return DateContent
            case NativeConceptCode.TIME:
                return TimeContent
            case NativeConceptCode.PAGE:
                return PageContent
            case NativeConceptCode.JSON:
                return JSONContent
            case NativeConceptCode.SEARCH_RESULT:
                return SearchResultContent
            case NativeConceptCode.COMPOSITE:
                return CompositeContent
            case NativeConceptCode.ANYTHING:
                # This doesn't have a dedicated content class
                return None

    @classmethod
    def is_native_structure_class(cls, class_name: str) -> bool:
        """Check if a class name is a native structure class.

        Args:
            class_name: The class name to check

        Returns:
            True if it's a native structure class
        """
        return class_name in cls.native_concept_class_names()

    @classmethod
    def get_native_structure_class(cls, class_name: str) -> type | None:
        """Get the native structure class by name.

        Args:
            class_name: The class name to look up

        Returns:
            The structure class, or None if not found
        """
        if not cls.is_native_structure_class(class_name):
            msg = f"Class name '{class_name}' is not a native structure class"
            raise NativeConceptDefinitionError(msg)
        for native_code in cls:
            if native_code.structure_class_name == class_name:
                return native_code.structure_class
        return None

    @classmethod
    def is_text_concept(cls, concept_code: str) -> bool:
        try:
            enum_value = NativeConceptCode(concept_code)
        except ValueError:
            return False

        match enum_value:
            case NativeConceptCode.TEXT | NativeConceptCode.MARKDOWN:
                return True
            case (
                NativeConceptCode.DYNAMIC
                | NativeConceptCode.IMAGE
                | NativeConceptCode.DOCUMENT
                | NativeConceptCode.AUDIO
                | NativeConceptCode.TRANSCRIPT
                | NativeConceptCode.TRANSCRIPT_SEGMENT
                | NativeConceptCode.HTML
                | NativeConceptCode.TEXT_AND_IMAGES
                | NativeConceptCode.NUMBER
                | NativeConceptCode.YES_NO
                | NativeConceptCode.CHOICE
                | NativeConceptCode.RATING
                | NativeConceptCode.DATE
                | NativeConceptCode.TIME
                | NativeConceptCode.PAGE
                | NativeConceptCode.ANYTHING
                | NativeConceptCode.JSON
                | NativeConceptCode.SEARCH_RESULT
                | NativeConceptCode.COMPOSITE
            ):
                return False

    @classmethod
    def is_structureless_concept(cls, concept_code: str) -> bool:
        """Whether a native code deliberately declares no structure class.

        `Anything` is the untyped vehicle: `structure_class` is `None` for it, so the
        `AnythingContent` name that `structure_class_name` derives mechanically has no class behind
        it and never will. Callers that resolve a structure class must not ask for this one's — its
        absence is a property of the concept, not a missing registration.
        """
        try:
            enum_value = NativeConceptCode(concept_code)
        except ValueError:
            return False

        match enum_value:
            case NativeConceptCode.ANYTHING:
                return True
            case (
                NativeConceptCode.DYNAMIC
                | NativeConceptCode.TEXT
                | NativeConceptCode.MARKDOWN
                | NativeConceptCode.IMAGE
                | NativeConceptCode.DOCUMENT
                | NativeConceptCode.AUDIO
                | NativeConceptCode.TRANSCRIPT
                | NativeConceptCode.TRANSCRIPT_SEGMENT
                | NativeConceptCode.HTML
                | NativeConceptCode.TEXT_AND_IMAGES
                | NativeConceptCode.NUMBER
                | NativeConceptCode.YES_NO
                | NativeConceptCode.CHOICE
                | NativeConceptCode.RATING
                | NativeConceptCode.DATE
                | NativeConceptCode.TIME
                | NativeConceptCode.PAGE
                | NativeConceptCode.JSON
                | NativeConceptCode.SEARCH_RESULT
                | NativeConceptCode.COMPOSITE
            ):
                return False

    @classmethod
    def is_dynamic_concept(cls, concept_code: str) -> bool:
        try:
            enum_value = NativeConceptCode(concept_code)
        except ValueError:
            return False

        match enum_value:
            case (
                NativeConceptCode.TEXT
                | NativeConceptCode.MARKDOWN
                | NativeConceptCode.IMAGE
                | NativeConceptCode.DOCUMENT
                | NativeConceptCode.AUDIO
                | NativeConceptCode.TRANSCRIPT
                | NativeConceptCode.TRANSCRIPT_SEGMENT
                | NativeConceptCode.HTML
                | NativeConceptCode.TEXT_AND_IMAGES
                | NativeConceptCode.NUMBER
                | NativeConceptCode.YES_NO
                | NativeConceptCode.CHOICE
                | NativeConceptCode.RATING
                | NativeConceptCode.DATE
                | NativeConceptCode.TIME
                | NativeConceptCode.PAGE
                | NativeConceptCode.ANYTHING
                | NativeConceptCode.JSON
                | NativeConceptCode.SEARCH_RESULT
                | NativeConceptCode.COMPOSITE
            ):
                return False
            case NativeConceptCode.DYNAMIC:
                return True

    @classmethod
    def values_list(cls) -> list["NativeConceptCode"]:
        return list(cls)

    @classmethod
    def native_concept_class_names(cls):
        return [native_concept.structure_class_name for native_concept in cls]

    @classmethod
    def is_native_concept_ref_or_code(cls, concept_ref_or_code: str) -> bool:
        if not is_concept_ref_or_code_valid(concept_ref_or_code=concept_ref_or_code):
            return False

        if "." in concept_ref_or_code:
            ref = QualifiedRef.parse(concept_ref_or_code)
            assert ref.domain_path is not None
            return SpecialDomain.is_native(domain_code=ref.domain_path) and ref.local_code in cls.values_list()
        return concept_ref_or_code in cls.values_list()

    @classmethod
    def is_valid_native_concept_ref(cls, concept_ref: str) -> bool:
        """Check if the string is a valid native concept string (e.g., native.Text, native.Image).

        Unlike is_native_concept_ref_or_code, this method requires the full concept string
        with the native domain prefix (e.g., "native.Text" is valid, but "Text" alone is not).

        Args:
            concept_ref: The concept string to validate

        Returns:
            True if the string is a valid native concept string with domain prefix
        """
        if "." not in concept_ref:
            return False
        ref = QualifiedRef.parse(concept_ref)
        assert ref.domain_path is not None
        return SpecialDomain.is_native(domain_code=ref.domain_path) and ref.local_code in cls.values_list()

    @classmethod
    def validate_native_concept_ref_or_code(cls, concept_ref_or_code: str) -> None:
        if not cls.is_native_concept_ref_or_code(concept_ref_or_code=concept_ref_or_code):
            msg = f"Concept string or code '{concept_ref_or_code}' is not a valid native concept string or code"
            raise NativeConceptDefinitionError(msg)

    @classmethod
    def get_validated_native_concept_ref(cls, concept_ref_or_code: str) -> str:
        cls.validate_native_concept_ref_or_code(concept_ref_or_code=concept_ref_or_code)
        if "." in concept_ref_or_code:
            return concept_ref_or_code
        else:
            return f"{SpecialDomain.NATIVE}.{concept_ref_or_code}"


def is_file_valued_native(*, native_ref: str) -> bool:
    """Whether a native concept ref (`Image`, `native.Document`) names a file-valued concept: an Image, a Document or an Audio."""
    return NativeConceptCode(QualifiedRef.parse(native_ref).local_code).site_value_kind.is_file_valued
