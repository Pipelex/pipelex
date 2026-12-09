from pathlib import Path
from typing import Any

import pytest

from pipelex.config import get_config
from pipelex.graph.graphspec import GraphSpec
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.runtime_hub import scoped_event_log
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tracing.graphspec_assembler import GraphSpecAssembler
from pipelex.tracing.ndjson_event_log import NdjsonEventLog

_DOMAIN = "graphspec_meaning_facts"
_STATING_BUNDLE = f"""
domain = "{_DOMAIN}"
description = "A method stating the meaning facts the GraphSpec carries"
main_pipe = "frame"

[concept.Amount]
description = "An amount of money"
refines = "Number"
unit = "EUR"
hints = {{ role = "measure" }}

[concept.Price]
description = "A price, counted in its base's unit"
refines = "Amount"

[concept.Verdict]
description = "A verdict on an offer"
hints = {{ part = "outcome", house_word = "kept as written" }}

[concept.Verdict.structure]
summary = {{ type = "text", description = "What the verdict says", hints = {{ part = "evidence" }} }}
cost = {{ type = "number", description = "What it costs", unit = "USD" }}
total = {{ type = "concept", concept_ref = "Price", description = "The total price" }}
fee = {{ type = "concept", concept_ref = "Price", description = "A fee in another currency", unit = "GBP" }}
remark = {{ type = "text", description = "A field stating nothing" }}

[concept.Verdict.structure.level]
description = "How good the offer is"
choices = [
  {{ value = "strong", label = "Strong", tone = "positive" }},
  "fair",
  {{ value = "weak", description = "Not worth it" }},
]

[concept.DetailedVerdict]
description = "A verdict with its details"
refines = "Verdict"

[pipe.frame]
type = "PipeCompose"
description = "Frame the offer"
inputs = {{ subject = {{ concept = "Text", hints = {{ role = "subject", intent = "scan" }} }}, price = "Price", verdict = "DetailedVerdict" }}
output = "Text"
template = "{{{{ subject }}}} at {{{{ price }}}}: {{{{ verdict.summary }}}}"
"""

_SILENT_BUNDLE = f"""
domain = "{_DOMAIN}_silent"
description = "A method stating no meaning fact"
main_pipe = "frame"

[concept.Offer]
description = "An offer"

[concept.Offer.structure]
summary = {{ type = "text", description = "What the offer says" }}
cost = {{ type = "number", description = "What it costs" }}

[pipe.frame]
type = "PipeCompose"
description = "Frame the offer"
inputs = {{ subject = {{ concept = "Text", description = "The subject" }}, offer = "Offer" }}
output = "Text"
template = "{{{{ subject }}}}: {{{{ offer.summary }}}}"
"""

_EXPECTED_SUBJECT_SLOT_HINTS = {"intent": "scan", "role": "subject"}
_EXPECTED_VERDICT_FIELDS: dict[str, Any] = {
    "summary": {"hints": {"part": "evidence"}},
    "cost": {"unit": "USD"},
    "total": {"unit": "EUR"},
    "fee": {"unit": "GBP"},
    "level": {
        "choices": [
            {"value": "strong", "label": "Strong", "tone": "positive"},
            {"value": "fair"},
            {"value": "weak", "description": "Not worth it"},
        ]
    },
}
_EXISTING_CONCEPT_MEMBERS = {"code", "domain_code", "description", "structure_class_name", "refines", "json_schema", "source"}
_EXISTING_SLOT_MEMBERS = {"concept", "multiplicity", "presence", "contract_facts", "choice_values"}


async def _run_and_rebuild(*, bundle: str, run_mode: PipeRunMode, traces_dir: Path) -> tuple[GraphSpec, GraphSpec]:
    """The run's own GraphSpec, and the one the distributed rebuild assembles from the run's trace events."""
    execution_config = get_config().interpreter.pipeline_execution.with_execution_overrides(generate_graph=True, mock_inputs=True)
    runner = PipelexMTHDSProtocol(pipe_run_mode=run_mode, execution_config=execution_config)
    event_log = NdjsonEventLog(traces_dir=str(traces_dir))
    with scoped_event_log(event_log):
        response = await runner.execute(mthds_contents=[bundle])
    graph_spec = response.pipe_output.graph_spec
    assert graph_spec is not None
    assert graph_spec.meta["mode"] == run_mode
    events = event_log.read_events(response.pipe_output.pipeline_run_id)
    rebuilt = GraphSpecAssembler.assemble(events, graph_id="rebuilt")
    return graph_spec, rebuilt


@pytest.mark.asyncio(loop_scope="class")
class TestGraphspecMeaningFacts:
    @pytest.mark.parametrize("run_mode", [PipeRunMode.DRY, PipeRunMode.LIVE])
    async def test_each_stated_fact_reads_back_from_the_graph(self, tmp_path: Path, run_mode: PipeRunMode) -> None:
        """Slot hints, an inherited unit and every field fact reach the run's graph and its rebuild alike.

        A `concept` field takes the resolved unit of the concept it holds, and its own `unit` replaces it.
        """
        graph_spec, rebuilt = await _run_and_rebuild(bundle=_STATING_BUNDLE, run_mode=run_mode, traces_dir=tmp_path)

        for graph in (graph_spec, rebuilt):
            inputs = graph.pipe_registry[f"{_DOMAIN}.frame"]["inputs"]
            assert inputs["subject"]["hints"] == _EXPECTED_SUBJECT_SLOT_HINTS
            assert "hints" not in inputs["price"]
            assert "hints" not in inputs["verdict"]

            concepts = graph.concept_registry
            verdict_entry = concepts[f"{_DOMAIN}.DetailedVerdict"]
            # A refiner has its base's structure, so its base's fields; its base's own hints stay its base's.
            assert verdict_entry["fields"] == _EXPECTED_VERDICT_FIELDS
            assert list(verdict_entry["fields"]) == ["summary", "cost", "total", "fee", "level"]
            assert "hints" not in verdict_entry
            assert "unit" not in verdict_entry

            price_entry = concepts[f"{_DOMAIN}.Price"]
            # The unit inherited along `refines`; the hints are its base's own, not the refiner's.
            assert price_entry["unit"] == "EUR"
            assert "hints" not in price_entry
            assert "fields" not in price_entry

            text_entry = concepts["native.Text"]
            assert not {"hints", "unit", "fields"} & set(text_entry)

        # The run's graph and its rebuild carry the same registries, fact for fact.
        assert rebuilt.pipe_registry == graph_spec.pipe_registry
        assert rebuilt.concept_registry == graph_spec.concept_registry

    async def test_concept_hints_and_declared_unit_read_back(self, tmp_path: Path) -> None:
        """A concept's own hints, unknown words kept as written, and its declared unit, on a pipe that reads it."""
        bundle = _STATING_BUNDLE.replace('verdict = "DetailedVerdict"', 'verdict = "Verdict", amount = "Amount"').replace(
            "{{ verdict.summary }}", "{{ verdict.summary }} ({{ amount }})"
        )
        graph_spec, _ = await _run_and_rebuild(bundle=bundle, run_mode=PipeRunMode.DRY, traces_dir=tmp_path)

        verdict_entry = graph_spec.concept_registry[f"{_DOMAIN}.Verdict"]
        assert verdict_entry["hints"] == {"house_word": "kept as written", "part": "outcome"}
        assert verdict_entry["fields"] == _EXPECTED_VERDICT_FIELDS
        amount_entry = graph_spec.concept_registry[f"{_DOMAIN}.Amount"]
        assert amount_entry["hints"] == {"role": "measure"}
        assert amount_entry["unit"] == "EUR"

    @pytest.mark.parametrize("run_mode", [PipeRunMode.DRY, PipeRunMode.LIVE])
    async def test_a_method_stating_nothing_gains_no_member(self, tmp_path: Path, run_mode: PipeRunMode) -> None:
        """Absent, never null or empty: a method stating no fact keeps exactly the registry members it had."""
        graph_spec, rebuilt = await _run_and_rebuild(bundle=_SILENT_BUNDLE, run_mode=run_mode, traces_dir=tmp_path)

        for graph in (graph_spec, rebuilt):
            for concept_entry in graph.concept_registry.values():
                assert set(concept_entry) <= _EXISTING_CONCEPT_MEMBERS
            for pipe_entry in graph.pipe_registry.values():
                for slot_entry in pipe_entry["inputs"].values():
                    assert set(slot_entry) == _EXISTING_SLOT_MEMBERS
