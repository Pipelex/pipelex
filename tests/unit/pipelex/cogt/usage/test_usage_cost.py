import math

import pytest

from pipelex.cogt.usage.cost_category import CostCategory
from pipelex.cogt.usage.cost_registry import CostRegistry
from pipelex.cogt.usage.pricing_unit import PricingUnit
from pipelex.cogt.usage.usage_cost import compute_tokens_usage_cost, compute_total_cost
from pipelex.reporting.reporting_types import AnyTokensUsage
from tests.unit.pipelex.cogt.usage.cases import (
    RATED_EXPECTED_COST,
    SPEECH_GEN_BILLED_CHARACTERS,
    TRANSCRIPTION_BILLED_SECONDS,
    UsageFixtures,
)


class TestComputeTokensUsageCost:
    def test_total_cost_adds_up_the_components(self):
        """A call's total is what it read uncached, plus what it read from the cache, plus what it wrote."""
        assert compute_total_cost(input_non_cached_cost=1.0, input_cached_cost=0.5, output_cost=2.0) == 3.5

    def test_none_when_unrated(self):
        """No rate table (own-GPU, dry/mock run) means no cost claim — None, not 0.0."""
        assert compute_tokens_usage_cost(UsageFixtures.unrated_usage()) is None

    def test_rated_cost_value(self):
        assert compute_tokens_usage_cost(UsageFixtures.llm_usage()) == RATED_EXPECTED_COST

    def test_cached_discount_fallback(self):
        """Without an explicit cached rate, cached input tokens cost 50% of the input rate."""
        expected = 600 * (2.0 / 1_000_000) + 400 * (0.5 * 2.0 / 1_000_000) + 250 * (10.0 / 1_000_000)
        assert compute_tokens_usage_cost(UsageFixtures.cached_fallback_usage()) == expected

    @pytest.mark.parametrize(
        "tokens_usage",
        UsageFixtures.all_variants(),
        ids=["llm", "img_gen", "extract", "search", "judgment", "transcription", "speech_gen"],
    )
    def test_parity_with_cost_registry_per_record(self, tokens_usage: AnyTokensUsage):
        """The wire cost equals the canonical CostRegistry total for the same record — one cost engine, no drift."""
        cost_report = CostRegistry.complete_cost_report(tokens_usage=tokens_usage)
        registry_total = compute_total_cost(
            input_non_cached_cost=cost_report.costs_by_token_category[CostCategory.INPUT_NON_CACHED],
            input_cached_cost=cost_report.costs_by_token_category[CostCategory.INPUT_CACHED],
            output_cost=cost_report.costs_by_token_category.get(CostCategory.OUTPUT, 0.0),
        )
        assert compute_tokens_usage_cost(tokens_usage) == registry_total

    def test_parity_with_aggregate_run_total(self):
        """Summing per-record wire costs reproduces the CLI cost table's run total."""
        tokens_usages = UsageFixtures.all_variants()
        wire_total = 0.0
        for tokens_usage in tokens_usages:
            record_cost = compute_tokens_usage_cost(tokens_usage)
            assert record_cost is not None
            wire_total += record_cost
        aggregated = CostRegistry.aggregate_costs(tokens_usages=tokens_usages)
        # Compared to within floating-point noise rather than bit-for-bit: the two totals are the same
        # sum of the same per-record costs, but they add them up in different orders and in different
        # groupings, so once there are enough records the last bit diverges. A real drift between the
        # two — a category one side excludes and the other does not — is many orders of magnitude
        # larger than this tolerance and still fails here.
        assert abs(wire_total - aggregated.total_cost) < 1e-12

    @pytest.mark.parametrize(
        ("tokens_usage", "pricing_unit", "expected_cost"),
        [
            (UsageFixtures.transcription_usage(), PricingUnit.SECOND, TRANSCRIPTION_BILLED_SECONDS * 0.0001),
            (UsageFixtures.speech_gen_usage(), PricingUnit.CHARACTER, SPEECH_GEN_BILLED_CHARACTERS * 0.000016),
        ],
        ids=["transcription_seconds", "speech_gen_characters"],
    )
    def test_audio_families_are_priced_per_unit(self, tokens_usage: AnyTokensUsage, pricing_unit: PricingUnit, expected_cost: float):
        """A transcription is priced by its seconds and a speech generation by its characters: a unit's price is its `input` plus `output`."""
        assert tokens_usage.pricing_unit == pricing_unit
        assert not tokens_usage.pricing_unit.counts_tokens
        usage_cost = compute_tokens_usage_cost(tokens_usage)
        assert usage_cost is not None
        assert math.isclose(usage_cost, expected_cost)
        cost_report = CostRegistry.complete_cost_report(tokens_usage=tokens_usage)
        assert cost_report.model_type == tokens_usage.model_type
        report_cost = sum(cost_report.costs_by_token_category.get(category, 0.0) for category in (CostCategory.INPUT_NON_CACHED, CostCategory.OUTPUT))
        assert math.isclose(report_cost, expected_cost)

    def test_a_cost_report_prices_seconds_and_characters_together(self):
        """The run's cost summary totals a transcription's seconds and a speech generation's characters, each under its own model."""
        summary = CostRegistry.build_cost_summary([UsageFixtures.transcription_usage(), UsageFixtures.speech_gen_usage()])

        assert summary is not None
        assert math.isclose(summary["total_cost"], TRANSCRIPTION_BILLED_SECONDS * 0.0001 + SPEECH_GEN_BILLED_CHARACTERS * 0.000016)
        costs_by_model: dict[tuple[str, str], float] = {(row["model_type"], row["model"]): row["cost"] for row in summary["by_model"]}
        assert set(costs_by_model) == {("transcription", "mai-transcribe-2"), ("speech_gen", "azure-neural-voices")}
        assert math.isclose(costs_by_model["transcription", "mai-transcribe-2"], TRANSCRIPTION_BILLED_SECONDS * 0.0001)
        assert math.isclose(costs_by_model["speech_gen", "azure-neural-voices"], SPEECH_GEN_BILLED_CHARACTERS * 0.000016)
