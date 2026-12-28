from typing import Callable

import pytest

from pipelex.core.concepts.exceptions import ConceptStringError
from pipelex.core.pipes.inputs.input_stuff_specs_factory import InputStuffSpecsFactory, InputStuffSpecsFactoryError
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.pipes.variable_multiplicity import AuthoredPresence
from pipelex.interpreter_hub import get_concept_library
from pipelex.libraries.concept.exceptions import ConceptLibraryError
from tests.unit.pipelex.core.pipes.data import (
    CONCEPT_CODE_RESOLUTION_TEST_CASES,
    DIFFERENT_CONCEPT_CODES_TEST_CASES,
    FIXED_COUNT_TEST_CASES,
    MULTIPLE_ITEMS_EMPTY_BRACKETS_TEST_CASES,
)


class TestMakeInputRequirementsFromString:
    """Test the InputStuffSpecsFactory.make_from_str method."""

    @pytest.mark.parametrize(
        ("domain_code", "stuff_spec_str", "expected_concept_ref"),
        MULTIPLE_ITEMS_EMPTY_BRACKETS_TEST_CASES,
    )
    def test_multiple_items_with_empty_brackets(
        self, domain_code: str, stuff_spec_str: str, expected_concept_ref: str, load_empty_library: Callable[[], None]
    ):
        load_empty_library()
        """Test parsing a concept string with empty brackets (multiple items)."""
        result = InputStuffSpecsFactory.make_from_string(
            domain_code=domain_code, stuff_spec_str=stuff_spec_str, concept_provider=get_concept_library()
        )

        assert isinstance(result, StuffSpec)
        assert result.concept.concept_ref == expected_concept_ref
        assert result.multiplicity is True

    @pytest.mark.parametrize(
        ("domain_code", "stuff_spec_str", "expected_concept_ref", "expected_multiplicity"),
        FIXED_COUNT_TEST_CASES,
    )
    def test_fixed_count_with_number_in_brackets(
        self, domain_code: str, stuff_spec_str: str, expected_concept_ref: str, expected_multiplicity: int, load_empty_library: Callable[[], None]
    ):
        """Test parsing a concept string with a number in brackets (fixed count)."""
        load_empty_library()
        result = InputStuffSpecsFactory.make_from_string(
            domain_code=domain_code, stuff_spec_str=stuff_spec_str, concept_provider=get_concept_library()
        )

        assert isinstance(result, StuffSpec)
        assert result.concept.concept_ref == expected_concept_ref
        assert result.multiplicity == expected_multiplicity

    def test_fixed_count_of_one_is_the_single_form(self, load_empty_library: Callable[[], None]):
        """`Concept[1]` builds a single-item spec, exactly as a bare `Concept` does.

        This factory parses input specs with its own regex rather than the shared parser, so it is the
        second place the `[1]`-is-single ruling has to hold — and the one the memory shaper reads.
        """
        load_empty_library()
        result = InputStuffSpecsFactory.make_from_string(
            domain_code="native", stuff_spec_str="native.Image[1]", concept_provider=get_concept_library()
        )
        assert result.concept.concept_ref == "native.Image"
        assert result.multiplicity is None
        assert result.is_multiple() is False

    @pytest.mark.parametrize(
        ("domain_code", "stuff_spec_str", "expected_concept_ref"),
        DIFFERENT_CONCEPT_CODES_TEST_CASES,
    )
    def test_different_concept_codes(self, domain_code: str, stuff_spec_str: str, expected_concept_ref: str, load_empty_library: Callable[[], None]):
        load_empty_library()
        """Test parsing various concept codes without multiplicity."""
        result = InputStuffSpecsFactory.make_from_string(
            domain_code=domain_code, stuff_spec_str=stuff_spec_str, concept_provider=get_concept_library()
        )
        assert result.concept.concept_ref == expected_concept_ref
        assert result.multiplicity is None

    @pytest.mark.parametrize(
        ("stuff_spec_str", "expected_presence", "expected_multiplicity"),
        [
            ("native.Text", AuthoredPresence.PLAIN, None),
            ("native.Text?", AuthoredPresence.OPTIONAL, None),
            ("native.Text!", AuthoredPresence.FORCE, None),
        ],
    )
    def test_presence_markers(
        self,
        stuff_spec_str: str,
        expected_presence: AuthoredPresence,
        expected_multiplicity: int | bool | None,
        load_empty_library: Callable[[], None],
    ):
        """Test parsing presence markers on input stuff spec strings."""
        load_empty_library()
        result = InputStuffSpecsFactory.make_from_string(domain_code="native", stuff_spec_str=stuff_spec_str, concept_provider=get_concept_library())
        assert result.concept.concept_ref == "native.Text"
        assert result.multiplicity == expected_multiplicity
        assert result.presence == expected_presence

    @pytest.mark.parametrize(
        "stuff_spec_str",
        [
            pytest.param("nonexistent.InvalidConcept", id="single"),
            pytest.param("nonexistent.InvalidConcept[5]", id="with-a-fixed-count"),
        ],
    )
    def test_concept_not_found_raises_error(self, stuff_spec_str: str, load_empty_library: Callable[[], None]):
        """A concept the library does not hold raises ConceptLibraryError, with or without a multiplicity."""
        load_empty_library()
        with pytest.raises(ConceptLibraryError):
            InputStuffSpecsFactory.make_from_string(domain_code="nonexistent", stuff_spec_str=stuff_spec_str, concept_provider=get_concept_library())

    def test_empty_string_raises_value_error(self, load_empty_library: Callable[[], None]):
        load_empty_library()
        """Test that an empty string raises InputStuffSpecsFactorySyntaxError."""
        with pytest.raises(InputStuffSpecsFactoryError, match="Invalid input stuff spec string") as exc_info:
            InputStuffSpecsFactory.make_from_string(domain_code="native", stuff_spec_str="", concept_provider=get_concept_library())
        # This error is raised directly without a cause
        assert exc_info.value.__cause__ is None

    @pytest.mark.parametrize(
        "stuff_spec_str",
        [
            # Brackets with non-digit content are part of the concept string, which then fails concept validation.
            pytest.param("native.Text[abc]", id="non-digit-brackets"),
            # Whitespace is never trimmed: leading whitespace fails the domain, trailing whitespace the concept code.
            pytest.param(" native.Text", id="leading-whitespace"),
            pytest.param("native.Text ", id="trailing-whitespace"),
            # Only the last brackets are a multiplicity: "native.Text[5][10]" leaves "native.Text[5]" as the concept.
            pytest.param("native.Text[5][10]", id="multiple-brackets"),
            # Brackets at the start are part of the concept string and fail domain validation.
            pytest.param("[5]native.Text", id="brackets-at-the-start"),
        ],
    )
    def test_a_malformed_spec_string_is_refused_as_a_concept_string_error(self, stuff_spec_str: str, load_empty_library: Callable[[], None]):
        """A spec string the regex reads as a malformed concept raises InputStuffSpecsFactoryError caused by a ConceptStringError."""
        load_empty_library()
        with pytest.raises(InputStuffSpecsFactoryError) as exc_info:
            InputStuffSpecsFactory.make_from_string(domain_code="native", stuff_spec_str=stuff_spec_str, concept_provider=get_concept_library())
        assert exc_info.value.__cause__ is not None
        assert isinstance(exc_info.value.__cause__, ConceptStringError)

    @pytest.mark.parametrize(
        ("domain_code", "stuff_spec_str", "expected_concept_ref", "expected_multiplicity", "description"),
        CONCEPT_CODE_RESOLUTION_TEST_CASES,
    )
    def test_concept_code_resolution(
        self,
        domain_code: str,
        stuff_spec_str: str,
        expected_concept_ref: str,
        expected_multiplicity: int | bool | None,
        description: str,
        load_empty_library: Callable[[], None],
    ):
        """Test that concept codes are resolved correctly with domain and concept_codes_from_same_domain.

        This tests:
        1. Native concepts are always recognized regardless of domain parameter
        2. concept_codes_from_same_domain helps resolve ambiguous concept codes
        """
        load_empty_library()
        result = InputStuffSpecsFactory.make_from_string(
            domain_code=domain_code, stuff_spec_str=stuff_spec_str, concept_provider=get_concept_library()
        )

        assert isinstance(result, StuffSpec)
        assert result.concept.concept_ref == expected_concept_ref, f"Failed: {description}"
        assert result.multiplicity == expected_multiplicity, f"Failed: {description}"
