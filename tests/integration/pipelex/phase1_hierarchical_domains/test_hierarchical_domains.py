"""E2E spec tests for Phase 1: Hierarchical Domains + Pipe Namespacing.

These tests validate actual .mthds files through the full pipeline:
interpret -> blueprint -> factory -> dry run (no inference).
"""

from pathlib import Path

import pytest

from pipelex.mthds_parsing.exceptions import MthdsParserError
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.validate_bundle import validate_bundle, validate_bundles_from_directory

VALID_DIR = Path(__file__).parent / "valid_fixtures"
INVALID_DIR = Path(__file__).parent / "invalid_fixtures"


@pytest.mark.asyncio(loop_scope="class")
class TestHierarchicalDomainsAndPipeNamespacing:
    """E2E spec tests for hierarchical domains and pipe namespacing."""

    # ========== POSITIVE TESTS ==========

    @pytest.mark.parametrize(
        ("fixture_name", "expected_domain"),
        [
            pytest.param("hierarchical_domain_single.mthds", "legal", id="single_segment"),
            pytest.param("hierarchical_domain_deep.mthds", "legal.contracts.shareholder", id="deeply_nested"),
            # A PipeSequence step names the pipe 'scoring.compute_score' of another domain
            pytest.param("cross_domain_pipe_refs.mthds", "orchestration", id="cross_domain_pipe_ref"),
            # An input names the concept 'legal.contracts.NonCompeteClause' of another domain
            pytest.param("cross_domain_concept_refs.mthds", "analysis", id="cross_domain_concept_ref"),
        ],
    )
    async def test_valid_bundle_keeps_its_domain(self, fixture_name: str, expected_domain: str):
        """A valid bundle validates on its own, beside its library directory, and keeps the domain it declares."""
        result = await validate_bundle(
            mthds_file_path=VALID_DIR / fixture_name,
            library_dirs=[VALID_DIR],
        )
        assert result is not None
        assert len(result.blueprints) == 1
        assert result.blueprints[0].domain == expected_domain
        assert len(result.pipes) > 0

    async def test_nested_hierarchical_domain(self):
        """Nested hierarchical domain 'legal.contracts' with concepts and pipes."""
        result = await validate_bundle(
            mthds_file_path=VALID_DIR / "hierarchical_domain_nested.mthds",
            library_dirs=[VALID_DIR],
        )
        assert result is not None
        assert len(result.blueprints) == 1
        assert result.blueprints[0].domain == "legal.contracts"
        assert result.blueprints[0].concept is not None
        assert "NonCompeteClause" in result.blueprints[0].concept
        assert len(result.pipes) > 0

    async def test_multi_bundle_directory_load(self):
        """All valid .mthds files from the fixtures directory loaded together."""
        result = await validate_bundles_from_directory(directory=VALID_DIR)
        assert result is not None
        assert len(result.blueprints) >= 6

        domain_names = {blueprint.domain for blueprint in result.blueprints}
        assert "legal" in domain_names
        assert "legal.contracts" in domain_names
        assert "legal.contracts.shareholder" in domain_names
        assert "scoring" in domain_names
        assert "orchestration" in domain_names
        assert "analysis" in domain_names

    # ========== NEGATIVE TESTS ==========

    @pytest.mark.parametrize(
        ("fixture_name", "refusal"),
        [
            pytest.param("invalid_double_dot.mthds_invalid", r"legal\.\.contracts", id="double_dot_domain"),
            pytest.param("invalid_leading_dot.mthds_invalid", r"\.legal", id="leading_dot_domain"),
            pytest.param("invalid_same_domain_pipe_ref.mthds_invalid", r"nonexistent_pipe", id="same_domain_missing_pipe"),
        ],
    )
    async def test_invalid_bundle_is_refused(self, fixture_name: str, refusal: str):
        """A malformed domain, or a reference to a pipe its own domain does not declare, raises a validation error."""
        with pytest.raises((ValidateBundleError, MthdsParserError), match=refusal):
            await validate_bundle(mthds_contents=[(INVALID_DIR / fixture_name).read_text(encoding="utf-8")])

    async def test_a_file_that_is_no_mthds_bundle_is_refused(self):
        """A file handed over by its path is refused on its extension, whatever it holds."""
        with pytest.raises(ValidateBundleError, match=r"must be a \.mthds bundle"):
            await validate_bundle(mthds_file_path=INVALID_DIR / "invalid_double_dot.mthds_invalid")
