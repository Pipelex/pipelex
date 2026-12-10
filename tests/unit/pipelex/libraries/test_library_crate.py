import logging

import pytest

from pipelex.libraries.concept.exceptions import ConceptLibraryError
from pipelex.libraries.library_crate import LibraryCrate
from pipelex.libraries.library_crate_factory import LibraryCrateFactory
from pipelex.libraries.pipe.exceptions import PipeLibraryError
from pipelex.mthds_parsing.pipelex_bundle_blueprint import MainPipeResultLine, PipelexBundleBlueprint
from tests.unit.pipelex.libraries.library_crate_cases import BlueprintSamples

DOMAIN_FIELD_CONFLICT_MESSAGE = "Two declarations of a domain disagree on a field, and the first value is kept"


class TestLibraryCrate:
    """Tests for LibraryCrate model and LibraryCrateFactory."""

    def test_json_round_trip(self):
        """LibraryCrate serializes to JSON and deserializes back identically."""
        crate = LibraryCrateFactory.make_from_blueprints(
            blueprints=[BlueprintSamples.SCORING_BUNDLE],
        )
        json_str = crate.model_dump_json()
        restored = LibraryCrate.model_validate_json(json_str)
        assert restored.concepts == crate.concepts
        assert restored.pipes == crate.pipes
        assert restored.domains == crate.domains
        assert restored.source_map == crate.source_map
        assert restored.fingerprint == crate.fingerprint

    def test_merge_same_domain(self):
        """Two bundles for the same domain merge their concepts and pipes."""
        crate = LibraryCrateFactory.make_from_blueprints(
            blueprints=[BlueprintSamples.SCORING_BUNDLE, BlueprintSamples.SCORING_EXTRA_BUNDLE],
        )
        assert "scoring.WeightedScore" in crate.concepts
        assert "scoring.ScoreBreakdown" in crate.concepts
        assert "scoring.compute_score" in crate.pipes
        assert "scoring.explain_score" in crate.pipes
        # Domain metadata: first-write-wins
        assert "scoring" in crate.domains
        assert crate.domains["scoring"].description == "Scoring domain"

    @pytest.mark.parametrize(
        "blueprints",
        [
            [BlueprintSamples.META_MEMBER_BUNDLE, BlueprintSamples.SCORING_BUNDLE],
            [BlueprintSamples.SCORING_BUNDLE, BlueprintSamples.META_MEMBER_BUNDLE],
        ],
    )
    def test_main_pipe_merges_from_same_domain_sibling(self, blueprints: list[PipelexBundleBlueprint]):
        """A membership-only file loaded first must not hide a later same-domain main_pipe."""
        pipeline_bundle = PipelexBundleBlueprint(
            source="/fake/meta_pipeline.mthds",
            domain="meta",
            main_pipe="compute_score",
            pipe=BlueprintSamples.SCORING_BUNDLE.pipe,
        )
        ordered = [pipeline_bundle if blueprint is BlueprintSamples.SCORING_BUNDLE else blueprint for blueprint in blueprints]

        crate = LibraryCrateFactory.make_from_blueprints(blueprints=ordered)

        assert crate.domains["meta"].main_pipe == "compute_score"

    def test_merge_across_domains(self):
        """Bundles with different domains produce refs qualified with respective domains."""
        crate = LibraryCrateFactory.make_from_blueprints(
            blueprints=[BlueprintSamples.SCORING_BUNDLE, BlueprintSamples.ANALYTICS_BUNDLE],
        )
        assert "scoring.WeightedScore" in crate.concepts
        assert "analytics.Metric" in crate.concepts
        assert "scoring.compute_score" in crate.pipes
        assert "analytics.compute_metric" in crate.pipes
        assert "scoring" in crate.domains
        assert "analytics" in crate.domains

    def test_string_concept_preserved(self):
        """String-described concepts are preserved as strings (not converted to ConceptBlueprint)."""
        crate = LibraryCrateFactory.make_from_blueprints(
            blueprints=[BlueprintSamples.STRING_CONCEPT_BUNDLE],
        )
        concept = crate.concepts["simple.MyConcept"]
        assert isinstance(concept, str)
        assert concept == "A simple concept described as a string"

    def test_concept_collision_cross_file_raises(self):
        """Two bundles from different files declaring the same concept_ref raise ConceptLibraryError."""
        with pytest.raises(ConceptLibraryError, match=r"two different bundle files"):
            LibraryCrateFactory.make_from_blueprints(
                blueprints=[BlueprintSamples.SCORING_BUNDLE, BlueprintSamples.SCORING_DUPLICATE_CONCEPT_BUNDLE],
            )

    def test_concept_collision_same_file_raises(self):
        """Two bundles from the same file declaring the same concept_ref raise ConceptLibraryError."""
        with pytest.raises(ConceptLibraryError, match=r"declared twice in the same bundle file"):
            LibraryCrateFactory.make_from_blueprints(
                blueprints=[BlueprintSamples.SCORING_BUNDLE, BlueprintSamples.SCORING_SAME_FILE_DUPLICATE_CONCEPT_BUNDLE],
            )

    def test_pipe_collision_cross_file_raises(self):
        """Two bundles from different files declaring the same pipe_ref raise PipeLibraryError."""
        with pytest.raises(PipeLibraryError, match=r"two different bundle files"):
            LibraryCrateFactory.make_from_blueprints(
                blueprints=[BlueprintSamples.SCORING_BUNDLE, BlueprintSamples.SCORING_DUPLICATE_PIPE_BUNDLE],
            )

    def test_pipe_collision_same_file_raises(self):
        """Two bundles from the same file declaring the same pipe_ref raise PipeLibraryError."""
        with pytest.raises(PipeLibraryError, match=r"declared twice in the same bundle file"):
            LibraryCrateFactory.make_from_blueprints(
                blueprints=[BlueprintSamples.SCORING_BUNDLE, BlueprintSamples.SCORING_SAME_FILE_DUPLICATE_PIPE_BUNDLE],
            )

    def test_fingerprint_determinism(self):
        """Same blueprints produce the same fingerprint; different blueprints produce different ones."""
        crate_a = LibraryCrateFactory.make_from_blueprints(
            blueprints=[BlueprintSamples.SCORING_BUNDLE],
        )
        crate_b = LibraryCrateFactory.make_from_blueprints(
            blueprints=[BlueprintSamples.SCORING_BUNDLE],
        )
        assert crate_a.fingerprint == crate_b.fingerprint
        assert crate_a.fingerprint != ""

        crate_c = LibraryCrateFactory.make_from_blueprints(
            blueprints=[BlueprintSamples.ANALYTICS_BUNDLE],
        )
        assert crate_a.fingerprint != crate_c.fingerprint

    def test_empty_blueprints(self):
        """Bundle with no concepts and no pipes produces empty dicts and a valid fingerprint."""
        crate = LibraryCrateFactory.make_from_blueprints(
            blueprints=[BlueprintSamples.EMPTY_BUNDLE],
        )
        assert crate.concepts == {}
        assert crate.pipes == {}
        assert "empty_domain" in crate.domains
        assert crate.fingerprint != ""

    def test_source_map_populated(self):
        """Source map tracks concept_ref and pipe_ref to their source file paths."""
        crate = LibraryCrateFactory.make_from_blueprints(
            blueprints=[BlueprintSamples.SCORING_BUNDLE],
        )
        assert crate.source_map["scoring.WeightedScore"] == "/fake/scoring.mthds"
        assert crate.source_map["scoring.compute_score"] == "/fake/scoring.mthds"

    def test_none_source_excluded_from_source_map(self):
        """Bundles with source=None produce valid crates but no source_map entries."""
        crate = LibraryCrateFactory.make_from_blueprints(
            blueprints=[BlueprintSamples.NONE_SOURCE_BUNDLE],
        )
        assert "nosource.Item" in crate.concepts
        assert "nosource.process_item" in crate.pipes
        assert "nosource.Item" not in crate.source_map
        assert "nosource.process_item" not in crate.source_map

    def test_concept_collision_none_source_raises(self):
        """Two bundles with source=None declaring the same concept_ref raise ConceptLibraryError."""
        with pytest.raises(ConceptLibraryError, match=r"two different bundle files"):
            LibraryCrateFactory.make_from_blueprints(
                blueprints=[BlueprintSamples.NONE_SOURCE_BUNDLE, BlueprintSamples.NONE_SOURCE_DUPLICATE_CONCEPT_BUNDLE],
            )

    def test_signature_then_concrete_concrete_wins(self):
        """A signature followed by a concrete pipe reconciles: the concrete wins."""
        crate = LibraryCrateFactory.make_from_blueprints(
            blueprints=[BlueprintSamples.SIG_SIGNATURE_BUNDLE, BlueprintSamples.SIG_CONCRETE_BUNDLE],
        )
        winner = crate.pipes["reconcile.summarize"]
        assert winner.is_signature is False
        assert crate.source_map["reconcile.summarize"] == "/fake/reconcile_concrete.mthds"

    def test_concrete_then_signature_concrete_wins(self):
        """A concrete pipe followed by a signature reconciles the same way (order-independent)."""
        crate = LibraryCrateFactory.make_from_blueprints(
            blueprints=[BlueprintSamples.SIG_CONCRETE_BUNDLE, BlueprintSamples.SIG_SIGNATURE_BUNDLE],
        )
        winner = crate.pipes["reconcile.summarize"]
        assert winner.is_signature is False
        assert crate.source_map["reconcile.summarize"] == "/fake/reconcile_concrete.mthds"

    def test_signature_plus_signature_matching_is_order_independent(self):
        """Two matching signatures collapse to one, and the winner does not depend on load order."""
        crate_ab = LibraryCrateFactory.make_from_blueprints(
            blueprints=[BlueprintSamples.SIG_SIGNATURE_BUNDLE, BlueprintSamples.SIG_SIGNATURE_DUP_BUNDLE],
        )
        crate_ba = LibraryCrateFactory.make_from_blueprints(
            blueprints=[BlueprintSamples.SIG_SIGNATURE_DUP_BUNDLE, BlueprintSamples.SIG_SIGNATURE_BUNDLE],
        )
        assert crate_ab.pipes["reconcile.summarize"].is_signature is True
        assert crate_ba.pipes["reconcile.summarize"].is_signature is True
        # Deterministic tie-break: same surviving source and same fingerprint regardless of order.
        assert crate_ab.source_map["reconcile.summarize"] == crate_ba.source_map["reconcile.summarize"]
        assert crate_ab.fingerprint == crate_ba.fingerprint

    def test_a_result_line_follows_the_declaration_that_won_its_pipe(self):
        """A manifest's line recorded for a declaration that a later bundle's declaration then beats is not carried: the
        crate's line, and so its fingerprint, follow the winner, which takes none here.
        """
        header = BlueprintSamples.SIG_SIGNATURE_BUNDLE.model_copy(deep=True)
        header.attach_main_pipe_result_line(main_pipe_result_line=MainPipeResultLine(pipe_code="summarize", result_line="Header {{ output.text }}"))
        crate = LibraryCrateFactory.make_from_blueprints(blueprints=[header, BlueprintSamples.SIG_CONCRETE_BUNDLE])
        assert crate.pipes["reconcile.summarize"].is_signature is False
        assert crate.result_lines == {}
        unworded = LibraryCrateFactory.make_from_blueprints(blueprints=[BlueprintSamples.SIG_SIGNATURE_BUNDLE, BlueprintSamples.SIG_CONCRETE_BUNDLE])
        assert crate.fingerprint == unworded.fingerprint

    def test_signature_plus_signature_mismatched_raises(self):
        """Two signatures with differing contracts raise a PipeLibraryError."""
        with pytest.raises(PipeLibraryError, match=r"mismatched contracts"):
            LibraryCrateFactory.make_from_blueprints(
                blueprints=[BlueprintSamples.SIG_SIGNATURE_BUNDLE, BlueprintSamples.SIG_SIGNATURE_MISMATCH_BUNDLE],
            )

    def test_signature_plus_concrete_mismatched_inputs_raises(self):
        """A signature and a concrete with differing inputs raise a PipeLibraryError."""
        with pytest.raises(PipeLibraryError, match=r"mismatched contracts"):
            LibraryCrateFactory.make_from_blueprints(
                blueprints=[BlueprintSamples.SIG_SIGNATURE_BUNDLE, BlueprintSamples.SIG_CONCRETE_MISMATCH_BUNDLE],
            )

    @pytest.mark.parametrize(
        ("implementation_slot", "expected_formats"),
        [
            pytest.param("Document", ["pdf", "docx"], id="unlisted-takes-the-signature-s-list"),
            pytest.param({"concept": "Document", "file_formats": ["pdf"]}, ["pdf"], id="narrowed-keeps-its-own"),
            pytest.param({"concept": "Document", "file_formats": ["pdf", "html"]}, None, id="widened-is-refused"),
        ],
    )
    def test_an_implementation_keeps_the_file_formats_its_signature_promises(
        self, implementation_slot: str | dict[str, object], expected_formats: list[str] | None
    ):
        """A signature's slot listing formats promises a caller files in those and no other: the implementation may
        narrow the list, never widen it, and a slot it leaves unlisted takes the signature's.
        """
        signature = PipelexBundleBlueprint.model_validate(
            {
                "source": "/fake/read_header.mthds",
                "domain": "reconcile",
                "description": "Reconciliation domain",
                "pipe": {
                    "read": {
                        "description": "Read a contract",
                        "inputs": {"doc": {"concept": "Document", "file_formats": ["pdf", "docx"]}},
                        "output": "Text",
                    }
                },
            }
        )
        implementation = PipelexBundleBlueprint.model_validate(
            {
                "source": "/fake/read_concrete.mthds",
                "domain": "reconcile",
                "description": "Reconciliation domain",
                "pipe": {
                    "read": {
                        "type": "PipeLLM",
                        "description": "Read a contract",
                        "inputs": {"doc": implementation_slot},
                        "output": "Text",
                        "prompt": "Read $doc.",
                    }
                },
            }
        )
        for blueprints in ([signature, implementation], [implementation, signature]):
            if expected_formats is None:
                with pytest.raises(PipeLibraryError, match=r"widens the file formats") as raised:
                    LibraryCrateFactory.make_from_blueprints(blueprints=blueprints)
                assert raised.value.own_error_code == "method.signature_mismatch"
                continue
            crate = LibraryCrateFactory.make_from_blueprints(blueprints=blueprints)
            winner = crate.pipes["reconcile.read"]
            assert winner.is_signature is False
            assert winner.inputs is not None
            slot = winner.inputs["doc"]
            assert not isinstance(slot, str)
            assert slot.file_formats == expected_formats

    def test_signature_with_inputs_plus_concrete_without_inputs_raises(self):
        """Exact-match: a header with explicit inputs and a concrete that omits them mismatch."""
        with pytest.raises(PipeLibraryError, match=r"mismatched contracts"):
            LibraryCrateFactory.make_from_blueprints(
                blueprints=[BlueprintSamples.SIG_SIGNATURE_BUNDLE, BlueprintSamples.SIG_CONCRETE_NO_INPUTS_BUNDLE],
            )

    @pytest.mark.parametrize(
        "blueprints",
        [
            [BlueprintSamples.SIG_SIGNATURE_BUNDLE, BlueprintSamples.SIG_CONCRETE_NO_SOURCE_BUNDLE],
            [BlueprintSamples.SIG_CONCRETE_NO_SOURCE_BUNDLE, BlueprintSamples.SIG_SIGNATURE_BUNDLE],
        ],
    )
    def test_sourceless_concrete_winner_clears_stale_source(self, blueprints: list[PipelexBundleBlueprint]):
        """A concrete with no source wins over a signature without leaving the signature's file in source_map."""
        crate = LibraryCrateFactory.make_from_blueprints(blueprints=blueprints)
        assert crate.pipes["reconcile.summarize"].is_signature is False
        # The losing signature's file must not be misattributed to the winning concrete.
        assert "reconcile.summarize" not in crate.source_map

    @pytest.mark.parametrize(
        "blueprints",
        [
            # Header outputs bare `Summary`; concrete outputs same-domain-qualified `reconcile.Summary`.
            [BlueprintSamples.SIG_SIGNATURE_BARE_SUMMARY_BUNDLE, BlueprintSamples.SIG_CONCRETE_QUALIFIED_SUMMARY_BUNDLE],
            # Header contract uses `native.Text`; concrete uses bare native `Text`.
            [BlueprintSamples.SIG_SIGNATURE_NATIVE_QUALIFIED_BUNDLE, BlueprintSamples.SIG_CONCRETE_BUNDLE],
            # Same variable-length output, bare `Summary[]` vs qualified `reconcile.Summary[]`.
            [BlueprintSamples.SIG_SIGNATURE_LIST_BARE_BUNDLE, BlueprintSamples.SIG_CONCRETE_LIST_QUALIFIED_BUNDLE],
            # Same fixed-count output, bare `Summary[2]` vs qualified `reconcile.Summary[2]`.
            [BlueprintSamples.SIG_SIGNATURE_LIST_FIXED_BUNDLE, BlueprintSamples.SIG_CONCRETE_LIST_FIXED_QUALIFIED_BUNDLE],
            # Same external-domain output `other_domain.Insight` on both sides (kept verbatim).
            [BlueprintSamples.SIG_SIGNATURE_EXTERNAL_OUTPUT_BUNDLE, BlueprintSamples.SIG_CONCRETE_EXTERNAL_OUTPUT_BUNDLE],
        ],
    )
    def test_contracts_reconcile_across_equivalent_concept_spellings(self, blueprints: list[PipelexBundleBlueprint]):
        """Bare<->qualified, native, fixed-count, and external-domain spellings of the same contract reconcile (concrete wins)."""
        crate = LibraryCrateFactory.make_from_blueprints(blueprints=blueprints)
        assert crate.pipes["reconcile.summarize"].is_signature is False

    @pytest.mark.parametrize(
        "blueprints",
        [
            # Differing multiplicity: `Summary[]` (header, variable) vs `reconcile.Summary` (concrete, single).
            [BlueprintSamples.SIG_SIGNATURE_LIST_BARE_BUNDLE, BlueprintSamples.SIG_CONCRETE_QUALIFIED_SUMMARY_BUNDLE],
            # Variable `Summary[]` vs fixed `reconcile.Summary[2]` — `[]` must NOT conflate with `[N]`.
            [BlueprintSamples.SIG_SIGNATURE_LIST_BARE_BUNDLE, BlueprintSamples.SIG_CONCRETE_LIST_FIXED_QUALIFIED_BUNDLE],
            # Regression guard: variable `Summary[]` vs fixed `reconcile.Summary[1]` — the exact pair the
            # `True == 1` bool/int conflation would have wrongly accepted.
            [BlueprintSamples.SIG_SIGNATURE_LIST_BARE_BUNDLE, BlueprintSamples.SIG_CONCRETE_LIST_ONE_QUALIFIED_BUNDLE],
            # Genuinely different output concept: `Brief` (header) vs `reconcile.Summary` (concrete).
            [BlueprintSamples.SIG_SIGNATURE_BRIEF_BUNDLE, BlueprintSamples.SIG_CONCRETE_QUALIFIED_SUMMARY_BUNDLE],
            # External-domain `other_domain.Insight` (header) vs same-domain bare `Summary` (concrete) — must not match.
            [BlueprintSamples.SIG_SIGNATURE_EXTERNAL_OUTPUT_BUNDLE, BlueprintSamples.SIG_CONCRETE_QUALIFIED_SUMMARY_BUNDLE],
        ],
    )
    def test_contracts_still_mismatch_when_genuinely_different(self, blueprints: list[PipelexBundleBlueprint]):
        """Differing multiplicity (incl. `[]` vs `[N]`), a different concept, or an external-domain ref still raises."""
        with pytest.raises(PipeLibraryError, match=r"mismatched contracts"):
            LibraryCrateFactory.make_from_blueprints(blueprints=blueprints)

    @pytest.mark.parametrize(
        "blueprints",
        [
            # Root first, then the membership-only sibling.
            [BlueprintSamples.META_ROOT_BUNDLE, BlueprintSamples.META_MEMBER_BUNDLE],
            # Sibling first (empty metadata): the root must still win — order-independent.
            [BlueprintSamples.META_MEMBER_BUNDLE, BlueprintSamples.META_ROOT_BUNDLE],
        ],
    )
    def test_domain_metadata_membership_sibling_defers_to_root(self, blueprints: list[PipelexBundleBlueprint], caplog: pytest.LogCaptureFixture):
        """A membership-only sibling (no description/system_prompt) defers to the root's header in either order, silently."""
        with caplog.at_level(logging.WARNING):
            crate = LibraryCrateFactory.make_from_blueprints(blueprints=blueprints)
        assert crate.domains["meta"].description == "Meta domain"
        assert crate.domains["meta"].system_prompt == "You are a meta assistant."
        assert not [record for record in caplog.records if record.getMessage() == DOMAIN_FIELD_CONFLICT_MESSAGE]

    def test_domain_metadata_same_values_no_warning(self, caplog: pytest.LogCaptureFixture):
        """Two files declaring the same non-empty description/system_prompt merge without warning."""
        with caplog.at_level(logging.WARNING):
            crate = LibraryCrateFactory.make_from_blueprints(
                blueprints=[BlueprintSamples.META_ROOT_BUNDLE, BlueprintSamples.META_SAME_BUNDLE],
            )
        assert crate.domains["meta"].description == "Meta domain"
        assert crate.domains["meta"].system_prompt == "You are a meta assistant."
        assert not [record for record in caplog.records if record.getMessage() == DOMAIN_FIELD_CONFLICT_MESSAGE]

    def test_domain_metadata_conflict_keeps_first_and_warns(self, caplog: pytest.LogCaptureFixture):
        """Two files declaring different non-empty values keep the first and warn for each field."""
        with caplog.at_level(logging.WARNING):
            crate = LibraryCrateFactory.make_from_blueprints(
                blueprints=[BlueprintSamples.META_ROOT_BUNDLE, BlueprintSamples.META_CONFLICT_BUNDLE],
            )
        assert crate.domains["meta"].description == "Meta domain"
        assert crate.domains["meta"].system_prompt == "You are a meta assistant."
        # A short field carries both values, while a prompt never rides the line.
        conflicts = {
            record.__dict__["metadata_field"]: (
                record.__dict__["domain_code"],
                record.__dict__.get("established_value"),
                record.__dict__.get("incoming_value"),
            )
            for record in caplog.records
            if record.getMessage() == DOMAIN_FIELD_CONFLICT_MESSAGE
        }
        assert conflicts == {"description": ("meta", "Meta domain", "A different meta domain"), "system_prompt": ("meta", None, None)}
