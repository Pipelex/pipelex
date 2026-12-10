"""A pipe's `action` and own `hints`, and the effective `file_formats` of slots, concepts and fields, reach the run's
GraphSpec and its rebuild from trace events alike, each absent when the method states nothing.
"""

from pathlib import Path

import pytest

from pipelex.config import get_config
from pipelex.graph.graphspec import GraphSpec
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.runtime_hub import scoped_event_log
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tracing.graphspec_assembler import GraphSpecAssembler
from pipelex.tracing.ndjson_event_log import NdjsonEventLog

_DOMAIN = "graphspec_step_and_file_facts"
_BUNDLE = f"""
domain = "{_DOMAIN}"
description = "A method stating what its step does and the formats of its files"
main_pipe = "frame"

[concept.Lease]
description  = "A residential lease"
refines      = "Document"
file_formats = ["pdf", "docx"]

[concept.SignedLease]
description = "A signed lease"
refines     = "Lease"

[concept.Claim]
description = "A claim on a lease"

[concept.Claim.structure]
claimant = {{ type = "text", description = "Who makes the claim", required = true }}
lease    = {{ type = "concept", concept_ref = "Lease", description = "The lease", required = true, file_formats = ["pdf"] }}

[pipe.frame]
type        = "PipeCompose"
description = "Frame the claim"
activity    = "Framing the claim"
action      = "Frame the claim"
hints       = {{ task = "summarization", stage = "delivery" }}
inputs      = {{ signed = "SignedLease", draft = {{ concept = "Lease", file_formats = ["docx"] }}, claim = "Claim" }}
output      = "Text"
template    = "{{{{ claim.claimant }}}} {{{{ signed }}}} {{{{ draft }}}}"
"""


async def _run_and_rebuild(*, run_mode: PipeRunMode, traces_dir: Path) -> tuple[GraphSpec, GraphSpec]:
    execution_config = get_config().interpreter.pipeline_execution.with_execution_overrides(generate_graph=True, mock_inputs=True)
    runner = PipelexMTHDSProtocol(pipe_run_mode=run_mode, execution_config=execution_config)
    event_log = NdjsonEventLog(traces_dir=str(traces_dir))
    with scoped_event_log(event_log):
        response = await runner.execute(mthds_contents=[_BUNDLE])
    graph_spec = response.pipe_output.graph_spec
    assert graph_spec is not None
    events = event_log.read_events(response.pipe_output.pipeline_run_id)
    return graph_spec, GraphSpecAssembler.assemble(events, graph_id="rebuilt")


@pytest.mark.asyncio(loop_scope="class")
class TestGraphspecActionAndFileFormats:
    async def test_step_and_file_facts_read_back_from_the_graph(self, tmp_path: Path) -> None:
        graph_spec, rebuilt = await _run_and_rebuild(run_mode=PipeRunMode.DRY, traces_dir=tmp_path)

        for graph in (graph_spec, rebuilt):
            frame_nodes = [node for node in graph.nodes if node.pipe_code == "frame"]
            assert frame_nodes
            assert {node.action for node in frame_nodes} == {"Frame the claim"}

            entry = graph.pipe_registry[f"{_DOMAIN}.frame"]
            assert entry["action"] == "Frame the claim"
            assert entry["hints"] == {"stage": "delivery", "task": "summarization"}
            inputs = entry["inputs"]
            # A slot's own list wins; a slot with none takes its concept's effective list, inherited along `refines`.
            assert inputs["draft"]["file_formats"] == ["docx"]
            assert inputs["signed"]["file_formats"] == ["pdf", "docx"]
            assert "file_formats" not in inputs["claim"]

            concepts = graph.concept_registry
            assert concepts[f"{_DOMAIN}.SignedLease"]["file_formats"] == ["pdf", "docx"]
            assert concepts[f"{_DOMAIN}.Claim"]["fields"] == {"lease": {"file_formats": ["pdf"]}}
            assert "file_formats" not in concepts["native.Text"]

        assert rebuilt.pipe_registry == graph_spec.pipe_registry
        assert rebuilt.concept_registry == graph_spec.concept_registry
