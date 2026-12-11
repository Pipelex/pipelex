from typing import ClassVar

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.pipes.variable_multiplicity import VariableMultiplicity
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.stuff import Stuff
from pipelex.core.stuffs.stuff_factory import StuffBlueprint, StuffFactory
from pipelex.core.stuffs.text_content import TextContent
from pipelex.pipe_run.exceptions import PipeRouterError
from tests.cases import DocumentTestCases, ImageTestCases


class SomeContentWithImageAttribute(StructuredContent):
    image_attribute: ImageContent


class SomeContentWithImageSubObjectAttribute(StructuredContent):
    image_attribute: ImageContent
    sub_object: SomeContentWithImageAttribute | None = None


class PipeTestCases:
    SYSTEM_PROMPT = "You are a pirate, you always talk like a pirate."
    USER_PROMPT = "In 3 sentences, tell me about the sea."
    USER_TEXT_TRICKY_1 = """
        When my son was 7 he was 3ft tall. When he was 8 he was 4ft tall. When he was 9 he was 5ft tall.
        How tall do you think he was when he was 12? and at 15?
    """
    USER_TEXT_TRICKY_2 = """
        A man, a cabbage, and a goat are trying to cross a river.
        They have a boat that can only carry three things at once. How do they do it?
    """
    USER_TEXT_COLORS = """
        The sky is blue.
        The grass is green.
        The sun is yellow.
        The moon is white.
    """
    MULTI_IMG_DESC_PROMPT = "If there is one image, describe it. If there are multiple images, compare them."
    URL_IMG_GANTT_PNG = "https://pipelex-web.s3.amazonaws.com/tests/gantt_tree_house.png"  # AI generated
    URL_IMG_FASHION_PHOTO_1 = "https://storage.googleapis.com/public_test_files_7fa6_4277_9ab/fashion/fashion_photo_1.jpg"  # AI generated
    URL_IMG_FASHION_PHOTO_2 = "https://storage.googleapis.com/public_test_files_7fa6_4277_9ab/fashion/fashion_photo_2.png"  # AI generated

    # Create simple Stuff objects
    SIMPLE_STUFF_TEXT = StuffFactory.make_stuff(
        name="text",
        concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.TEXT),
        content=TextContent(text="Describe a t-shirt in 2 sentences"),
    )
    SIMPLE_STUFF_IMAGE = StuffFactory.make_stuff(
        name="image",
        concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.IMAGE),
        content=ImageContent(url=URL_IMG_FASHION_PHOTO_1),
    )
    SIMPLE_STUFF_DOCUMENT = StuffFactory.make_stuff(
        name="document",
        concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.DOCUMENT),
        content=DocumentContent(url=DocumentTestCases.DOCUMENT_URLS[0]),
    )
    COMPLEX_STUFF = StuffFactory.make_stuff(
        name="complex",
        concept=ConceptFactory.make(concept_code="Complex", domain_code="tests", description="tests.Complex", structure_class_name="Complex"),
        content=ListContent(
            items=[
                TextContent(text="The quick brown fox jumps over the lazy dog"),
                ImageContent(url=URL_IMG_GANTT_PNG),
            ],
        ),
    )

    STUFF_CONTENT_WITH_IMAGE_ATTRIBUTE_1 = SomeContentWithImageAttribute(image_attribute=ImageContent(url=URL_IMG_FASHION_PHOTO_1))
    STUFF_WITH_IMAGE_ATTRIBUTE = StuffFactory.make_stuff(
        concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.IMAGE),
        content=STUFF_CONTENT_WITH_IMAGE_ATTRIBUTE_1,
        name="stuff_with_image",
    )
    STUFF_CONTENT_WITH_IMAGE_ATTRIBUTE_IN_SUB_OBJECT = SomeContentWithImageSubObjectAttribute(
        image_attribute=ImageContent(url=URL_IMG_FASHION_PHOTO_2),
        sub_object=STUFF_CONTENT_WITH_IMAGE_ATTRIBUTE_1,
    )
    STUFF_WITH_IMAGE_ATTRIBUTE_IN_SUB_OBJECT = StuffFactory.make_stuff(
        concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.IMAGE),
        content=STUFF_CONTENT_WITH_IMAGE_ATTRIBUTE_IN_SUB_OBJECT,
        name="stuff_with_image_in_sub_object",
    )
    STUFFS_IMAGE_ATTRIBUTES: ClassVar[list[tuple[Stuff, list[str]]]] = [  # stuff, attribute_paths
        (STUFF_WITH_IMAGE_ATTRIBUTE, ["stuff_with_image.image_attribute"]),
        (
            STUFF_WITH_IMAGE_ATTRIBUTE_IN_SUB_OBJECT,
            ["stuff_with_image_in_sub_object.image_attribute"],
        ),
        (
            STUFF_WITH_IMAGE_ATTRIBUTE_IN_SUB_OBJECT,
            ["stuff_with_image_in_sub_object.sub_object.image_attribute"],
        ),
        (
            STUFF_WITH_IMAGE_ATTRIBUTE_IN_SUB_OBJECT,
            [
                "stuff_with_image_in_sub_object.image_attribute",
                "stuff_with_image_in_sub_object.sub_object.image_attribute",
            ],
        ),
    ]
    TRICKY_QUESTION_BLUEPRINT = StuffBlueprint(
        stuff_name="question",
        concept_ref="answer.Question",
        content=USER_TEXT_TRICKY_2,
    )
    NO_INPUT: ClassVar[list[tuple[str, str]]] = [  # topic, pipe
        (
            "Test with no input",
            "test_no_input",
        ),
        (
            "Test with no input that could be long",
            "test_no_input_that_could_be_long",
        ),
    ]
    NO_INPUT_PARALLEL1: ClassVar[list[tuple[str, str, VariableMultiplicity | None]]] = [  # topic, pipe, multiplicity
        (
            "Nature colors painting",
            "choose_colors",
            5,
        ),
        (
            "Power Rangers colors",
            "imagine_nature_scene_of_original_power_rangers_colors",
            None,
        ),
        (
            "Power Rangers colors",
            "imagine_nature_scene_of_alltime_power_rangers_colors",
            True,
        ),
    ]

    STUFF_AND_PIPE: ClassVar[list[tuple[str, Stuff, str]]] = [  # topic, stuff, pipe_code
        (
            "Process Simple Image",
            SIMPLE_STUFF_IMAGE,
            "simple_llm_test_from_image",
        ),
    ]
    FAILURE_PIPES: ClassVar[list[tuple[str, type[Exception], str]]] = [
        (
            "infinite_loop_1",
            PipeRouterError,
            "Exceeded pipe stack limit",
        ),
    ]


class PipeExtractTestCases:
    PIPE_OCR_IMAGE_TEST_CASES: ClassVar[list[str]] = [
        ImageTestCases.IMAGE_FILE_PATH_PNG_2,
        ImageTestCases.IMAGE_URL_PNG,
    ]
    PIPE_OCR_PDF_TEST_CASES: ClassVar[list[str]] = DocumentTestCases.PDF_FILE_PATHS + DocumentTestCases.DOCUMENT_URLS


class ImageGenTestCases:
    IMAGE_GEN_PROMPT_CONTENTS: ClassVar[list[tuple[str, str, str | None]]] = [  # topic, positive_text, negative_text
        # ("dog wearing sunglasses", "a dog wearing sunglasses", "blue sky"),
        # ("otter playing poker", "an otter playing poker", None),
        ("coding woman with dragon tatoo", "a woman with a dragon tatoo, wearing a tank top, coding in python", None),
    ]


class BasicStructuredDataTestCases:
    """Test cases for extracting basic structured data without union types."""

    EXTRACTION_PROMPT = """
Extract information from the following text:
@data
"""

    # ConceptWithSimpleStructure test cases
    SIMPLE_STRUCTURE_1 = """
    - name: "Alice Johnson"
    - age: 28
    - is_active: true
    """

    SIMPLE_STRUCTURE_2 = """
    The person's name is Bob Smith, they are 45 years old and their account is not active (is_active: false).
    """

    # ConceptWithOptionals test cases
    OPTIONAL_ALL_PRESENT = """
    - required_field: "This is required"
    - optional_string: "This optional has a value"
    - optional_number: 42
    - optional_date: "2024-03-15T10:30:00"
    """

    OPTIONAL_SOME_MISSING = """
    - required_field: "Only required field present"
    - optional_string: NOT PROVIDED (should be null)
    - optional_number: 100
    - optional_date: NOT PROVIDED (should be null)
    """

    OPTIONAL_ALL_MISSING = """
    - required_field: "Mandatory value here"
    Note: All optional fields should be null/None as they are not provided.
    """

    # ConceptWithLists test cases
    LISTS_WITH_DATA = """
    - string_list: ["apple", "banana", "cherry", "date"]
    - number_list: [1, 2, 3, 5, 8, 13]
    - optional_list: ["first", "second", "third"]
    """

    LISTS_EMPTY = """
    - string_list: [] (empty list)
    - number_list: [] (empty list)
    - optional_list: null (not provided, should be None)
    """

    LISTS_MIXED = """
    - string_list: ["only", "one"]
    - number_list: [42]
    - optional_list: NOT PROVIDED (should be null)
    """

    # ConceptWithNestedStructures test cases
    NESTED_FULL = """
    - simple_nested: {
        name: "Nested Person",
        age: 30,
        is_active: true
      }
    - optional_nested: {
        required_field: "Nested required",
        optional_string: "Has value",
        optional_number: 55,
        optional_date: "2024-01-20T14:00:00"
      }
    - list_of_nested: [
        {name: "First", age: 20, is_active: true},
        {name: "Second", age: 25, is_active: false}
      ]
    """

    NESTED_PARTIAL = """
    - simple_nested: {
        name: "Main Structure",
        age: 40,
        is_active: false
      }
    - optional_nested: NOT PROVIDED (should be None)
    - list_of_nested: [] (empty list)
    """

    NESTED_COMPLEX = """
    - simple_nested: {
        name: "Complex Example",
        age: 35,
        is_active: true
      }
    - optional_nested: {
        required_field: "Required in optional",
        optional_string: null,
        optional_number: null,
        optional_date: "2024-12-01T09:30:00"
      }
    - list_of_nested: [
        {name: "Solo Entry", age: 50, is_active: true}
      ]
    """

    # Combined test cases for parametrized tests
    STRUCTURE_TEST_CASES: ClassVar[list[tuple[str, str, str]]] = [  # topic, data, concept
        # ("Simple structure basic", SIMPLE_STRUCTURE_1, "ConceptWithSimpleStructure"),
        ("Simple structure narrative", SIMPLE_STRUCTURE_2, "ConceptWithSimpleStructure"),
        # ("Optionals all present", OPTIONAL_ALL_PRESENT, "ConceptWithOptionals"),
        # ("Optionals some missing", OPTIONAL_SOME_MISSING, "ConceptWithOptionals"),
        # ("Optionals all missing", OPTIONAL_ALL_MISSING, "ConceptWithOptionals"),
        # ("Lists with data", LISTS_WITH_DATA, "ConceptWithLists"),
        # ("Lists empty", LISTS_EMPTY, "ConceptWithLists"),
        # ("Lists mixed", LISTS_MIXED, "ConceptWithLists"),
        # ("Nested full", NESTED_FULL, "ConceptWithNestedStructures"),
        # ("Nested partial", NESTED_PARTIAL, "ConceptWithNestedStructures"),
        # ("Nested complex", NESTED_COMPLEX, "ConceptWithNestedStructures"),
    ]


class ComplexStructuredDataTestCases:
    """Test cases for extracting structured data with complex types (unions, dicts, etc.)."""

    EXTRACTION_PROMPT = """
Extract information from the following text:
@data
"""

    # ConceptWithDicts test cases
    DICTS_WITH_DATA = """
    - string_dict: {"key1": "value1", "key2": "value2", "name": "test"}
    - number_dict: {"count": 10, "score": 95, "id": 999}
    - optional_dict: {"status": "active", "mode": "production"}
    """

    DICTS_EMPTY = """
    - string_dict: {} (empty dictionary)
    - number_dict: {"total": 100}
    - optional_dict: null (not provided)
    """

    # ConceptWithUnions test cases
    UNIONS_STRING_VARIANT = """
    - string_or_int: "This is a string value"
    - optional_union: "Also a string"
    - list_of_unions: ["text1", "text2", 100, 200, "text3"]
    """

    UNIONS_INT_VARIANT = """
    - string_or_int: 42 (as integer)
    - optional_union: true (as boolean)
    - list_of_unions: [1, 2, 3, 4, 5]
    """

    UNIONS_MIXED = """
    - string_or_int: 999
    - optional_union: NOT PROVIDED (should be None)
    - list_of_unions: ["mixed", 123, "types", 456, "here"]
    """

    # ConceptWithComplexUnions test cases
    COMPLEX_UNIONS_1 = """
    - mixed_dict: {"status": "active", "count": 42, "enabled": true}
    - union_or_list: "single string value"
    - optional_complex_union: {"key1": "value1", "key2": "value2"}
    - number_or_bool: 3.14
    """

    COMPLEX_UNIONS_2 = """
    - mixed_dict: {"name": "test", "score": 100, "passed": false}
    - union_or_list: [10, 20, 30, 40]
    - optional_complex_union: ["item1", "item2", "item3"]
    - number_or_bool: true
    """

    COMPLEX_UNIONS_3 = """
    - mixed_dict: {} (empty dictionary)
    - union_or_list: [] (empty list as list of integers)
    - optional_complex_union: NOT PROVIDED (should be None)
    - number_or_bool: 0
    """

    # ConceptWithNestedUnions test cases
    NESTED_UNIONS_SIMPLE = """
    - simple_or_complex: {
        name: "John Doe",
        age: 25,
        is_active: true
      }
    - list_of_union_structures: []
    - optional_nested_union: null
    """

    NESTED_UNIONS_COMPLEX = """
    - simple_or_complex: {
        required_field: "Complex choice",
        optional_string: "Has a value",
        optional_number: null,
        optional_date: "2024-06-15T10:00:00"
      }
    - list_of_union_structures: [
        {name: "Simple", age: 30, is_active: false},
        {string_or_int: "text", optional_union: true, list_of_unions: [1, 2, 3]}
      ]
    - optional_nested_union: {
        string_or_int: 42,
        optional_union: null,
        list_of_unions: ["a", 1, "b", 2]
      }
    """

    NESTED_UNIONS_MIXED = """
    - simple_or_complex: {
        name: "Test User",
        age: 40,
        is_active: false
      }
    - list_of_union_structures: [
        {string_or_int: 100, optional_union: "string", list_of_unions: []},
        {name: "Another", age: 22, is_active: true}
      ]
    - optional_nested_union: {
        mixed_dict: {"x": 1, "y": "two", "z": false},
        union_or_list: "just a string",
        optional_complex_union: ["list", "of", "strings"],
        number_or_bool: false
      }
    """

    # Combined test cases for parametrized tests
    STRUCTURE_TEST_CASES: ClassVar[list[tuple[str, str, str]]] = [  # topic, data, concept
        ("Dicts with data", DICTS_WITH_DATA, "ConceptWithDicts"),
        ("Dicts empty", DICTS_EMPTY, "ConceptWithDicts"),
        ("Unions string variant", UNIONS_STRING_VARIANT, "ConceptWithUnions"),
        ("Unions int variant", UNIONS_INT_VARIANT, "ConceptWithUnions"),
        ("Unions mixed", UNIONS_MIXED, "ConceptWithUnions"),
        ("Complex unions 1", COMPLEX_UNIONS_1, "ConceptWithComplexUnions"),
        ("Complex unions 2", COMPLEX_UNIONS_2, "ConceptWithComplexUnions"),
        ("Complex unions 3", COMPLEX_UNIONS_3, "ConceptWithComplexUnions"),
        ("Nested unions simple", NESTED_UNIONS_SIMPLE, "ConceptWithNestedUnions"),
        ("Nested unions complex", NESTED_UNIONS_COMPLEX, "ConceptWithNestedUnions"),
        ("Nested unions mixed", NESTED_UNIONS_MIXED, "ConceptWithNestedUnions"),
    ]


class ValidationDetailBundles:
    """Bundles whose validation used to lose detail before the verdict reached the reader."""

    DOMAIN = "idea_board"
    SOURCE = "idea_board.mthds"

    # A misspelled field (`promtp`, which no categorizer knows) in one pipe, an undeclared prompt variable
    # (`$language`) in another: two errors, each its own item.
    TYPO_BESIDE_UNDECLARED_VARIABLE = """
domain      = "idea_board"
description = "Summarize and translate the notes pinned on the idea board"
main_pipe   = "summarize_notes"

[pipe.summarize_notes]
type        = "PipeLLM"
description = "Summarize the notes pinned on the board"
inputs      = { notes = "Text" }
output      = "Text"
promtp      = "Summarize these notes"
prompt      = "Summarize these notes for the weekly meeting: $notes"

[pipe.translate_notes]
type        = "PipeLLM"
description = "Translate the notes for the visiting team"
inputs      = { notes = "Text" }
output      = "Text"
prompt      = "Translate these notes into $language: $notes"
"""

    # The parallel `analyze_topic` combines a plural branch (`Idea[]`) into the single field `ideas` of
    # `IdeaReport`, so its dry run fails at the combine. The sequence `run_workshop` runs it as its second
    # step, so its own dry run fails for the same cause.
    NESTED_PARALLEL_MISMATCH = """
domain      = "idea_board"
description = "Run a small ideation workshop on a topic"
main_pipe   = "run_workshop"

[concept]
Idea        = "One idea proposed during the workshop"
IdeaSummary = "A short summary of the workshop's direction"

[concept.IdeaReport]
description = "The workshop's report: its ideas and its summary"

[concept.IdeaReport.structure]
ideas   = { type = "concept", concept_ref = "Idea", description = "The ideas", required = true }
summary = { type = "concept", concept_ref = "IdeaSummary", description = "The summary", required = true }

[pipe.run_workshop]
type        = "PipeSequence"
description = "Frame the topic, then analyze it"
inputs      = { topic = "Text" }
output      = "IdeaReport"
steps = [
  { pipe = "frame_topic", result = "framed_topic" },
  { pipe = "analyze_topic", result = "report" },
]

[pipe.frame_topic]
type        = "PipeLLM"
description = "Restate the topic as a question for the workshop"
inputs      = { topic = "Text" }
output      = "Text"
prompt      = "Restate this topic as one open question: $topic"

[pipe.propose_ideas]
type        = "PipeLLM"
description = "Propose ideas on the framed topic"
inputs      = { framed_topic = "Text" }
output      = "Idea[]"
prompt      = "Propose ideas answering: $framed_topic"

[pipe.summarize_direction]
type        = "PipeLLM"
description = "Summarize the direction the ideas take"
inputs      = { framed_topic = "Text" }
output      = "IdeaSummary"
prompt      = "Summarize the direction a workshop on this question should take: $framed_topic"

[pipe.analyze_topic]
type        = "PipeParallel"
description = "Propose ideas and summarize the direction at once"
inputs      = { framed_topic = "Text" }
output      = "IdeaReport"
branches = [
  { pipe = "propose_ideas", result = "ideas" },
  { pipe = "summarize_direction", result = "summary" },
]
"""

    # The string opened on line 2 is never closed: the parser stops at the line's end, column 38.
    TOML_SYNTAX_ERROR = """domain = "idea_board"
description = "An unterminated string
"""

    # `IdeaRanking` is declared nowhere, while the domain declares `Idea` and `IdeaSummary`.
    UNRESOLVED_CONCEPT = """
domain      = "idea_board"
description = "Rank the ideas pinned on the board"

[concept]
Idea        = "One idea pinned on the board"
IdeaSummary = "A short summary of the board"

[pipe.rank_ideas]
type        = "PipeLLM"
description = "Rank the ideas pinned on the board"
inputs      = { notes = "Text" }
output      = "IdeaRanking"
prompt      = "Rank the ideas in these notes: $notes"
"""

    # What a dry-run item must never carry again: the sweep's internal record, dumped as a Python repr.
    RECORD_REPR_MARKERS: ClassVar[tuple[str, ...]] = ("pipe_ref=", "status=", "DryRunStatus", "error_message=")

    # A caller's bundle whose sequence runs the failing parallel from a library directory the host loads.
    # ``NESTED_PARALLEL_MISMATCH`` stands in for that library: its ``analyze_topic`` fails its dry run.
    CALLER_OF_LIBRARY_PARALLEL = """
domain      = "workshop"
description = "A caller's bundle that runs the library's analysis"
main_pipe   = "run_library_analysis"

[pipe.run_library_analysis]
type        = "PipeSequence"
description = "Analyze the framed topic with the library's pipe"
inputs      = { framed_topic = "Text" }
output      = "idea_board.IdeaReport"
steps = [
  { pipe = "idea_board.analyze_topic", result = "report" },
]
"""
    CALLER_SOURCE = "api://bundle-0.mthds"


class InputUnresolvedBundles:
    """A bundle batching a sequence that routes each item through a condition whose outcomes are sequences."""

    DOMAIN = "cv_screening"
    SOURCE = "main.mthds"

    # `screen_cvs` batches `screen_cv` over the CVs. `screen_cv` routes each CV through the condition `route_candidate`
    # to one of two sequences, then `polish_reply` reads `routed`, the condition step's result. Each outcome sequence
    # stores its reply under its own last step's result, `invitation` or `rejection`, and the outcome's output under the
    # condition step's result, `routed`, so the bundle validates. A method whose dry run misses a value is refused at load
    # before then, so the test reading this bundle makes the miss itself: it stops the outcome sequences from storing
    # their output under `routed`, as a runtime failing to store a value the method's flow promised would.
    BATCH_OVER_CONDITION = """
domain      = "cv_screening"
description = "Screen every CV, inviting or rejecting each candidate"
main_pipe   = "screen_cvs"

[concept]
Resume = "The text of one candidate's CV"
Reply  = "A reply to a candidate"

[pipe.screen_cvs]
type        = "PipeSequence"
description = "Screen every CV"
inputs      = { cvs = "Resume[]" }
output      = "Reply[]"
steps = [
  { pipe = "screen_cv", batch_over = "cvs", batch_as = "cv", result = "replies" },
]

[pipe.screen_cv]
type        = "PipeSequence"
description = "Assess one CV, route it, then polish the reply"
inputs      = { cv = "Resume" }
output      = "Reply"
steps = [
  { pipe = "assess_cv", result = "assessment" },
  { pipe = "route_candidate", result = "routed" },
  { pipe = "polish_reply", result = "reply" },
]

[pipe.assess_cv]
type        = "PipeLLM"
description = "Decide whether the candidate fits"
inputs      = { cv = "Resume" }
output      = "Text"
prompt      = "Answer fit or no_fit for this CV: $cv"

[pipe.route_candidate]
type        = "PipeCondition"
description = "Invite a candidate who fits, reject one who does not"
inputs      = { cv = "Resume", assessment = "Text" }
output      = "Reply"
expression  = "assessment"
outcomes    = { fit = "invite", no_fit = "reject" }
default_outcome = "fail"

[pipe.invite]
type        = "PipeSequence"
description = "Write notes, then an invitation"
inputs      = { cv = "Resume", assessment = "Text" }
output      = "Reply"
steps = [
  { pipe = "write_notes", result = "notes" },
  { pipe = "write_invitation", result = "invitation" },
]

[pipe.reject]
type        = "PipeSequence"
description = "Write notes, then a rejection"
inputs      = { cv = "Resume", assessment = "Text" }
output      = "Reply"
steps = [
  { pipe = "write_notes", result = "notes" },
  { pipe = "write_rejection", result = "rejection" },
]

[pipe.write_notes]
type        = "PipeLLM"
description = "Write notes on the candidate"
inputs      = { cv = "Resume", assessment = "Text" }
output      = "Text"
prompt      = "Write notes on this CV: $cv, given this assessment: $assessment"

[pipe.write_invitation]
type        = "PipeLLM"
description = "Write an interview invitation"
inputs      = { cv = "Resume", notes = "Text" }
output      = "Reply"
prompt      = "Invite the author of this CV to an interview: $cv, using these notes: $notes"

[pipe.write_rejection]
type        = "PipeLLM"
description = "Write a rejection email"
inputs      = { cv = "Resume", notes = "Text" }
output      = "Reply"
prompt      = "Decline the author of this CV politely: $cv, using these notes: $notes"

[pipe.polish_reply]
type        = "PipeLLM"
description = "Polish the reply"
inputs      = { routed = "Reply" }
output      = "Reply"
prompt      = "Polish this reply: $routed"
"""
