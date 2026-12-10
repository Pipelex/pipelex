"""A GraphSpec carries a pipe's `action` on its node and a concept's effective file formats in its concept registry,
each absent when the method states nothing (docs/under-the-hood/execution-graph-tracing.md).
"""

from pipelex.core.concepts.concept_meaning_facts import ConceptFieldFacts, ConceptMeaningFacts
from pipelex.graph.graphspec import NodeKind, NodeSpec, NodeStatus


class TestGraphSpecActionAndFileFormats:
    def test_a_node_carries_its_pipe_s_action(self):
        node = NodeSpec(node_id="n1", kind=NodeKind.OPERATOR, status=NodeStatus.SUCCEEDED, activity="Reading the NDA", action="Read the NDA")
        dumped = node.model_dump(mode="json", by_alias=True)
        assert dumped["action"] == "Read the NDA"
        keys = list(dumped)
        assert keys.index("action") == keys.index("activity") + 1

    def test_a_node_whose_pipe_states_no_action_has_no_member(self):
        node = NodeSpec(node_id="n1", kind=NodeKind.OPERATOR, status=NodeStatus.SUCCEEDED)
        assert "action" not in node.model_dump(mode="json", by_alias=True)

    def test_the_concept_registry_carries_the_effective_file_formats(self):
        facts = ConceptMeaningFacts.make(
            hints=None,
            unit=None,
            file_formats=["pdf", "docx"],
            fields={"scan": ConceptFieldFacts.make(hints=None, unit=None, choices=None, file_formats=["png", "pdf"])},
        )
        assert facts is not None
        assert facts.registry_members() == {"file_formats": ["pdf", "docx"], "fields": {"scan": {"file_formats": ["png", "pdf"]}}}

    def test_a_concept_stating_no_formats_gains_no_member(self):
        assert ConceptMeaningFacts.make(hints=None, unit=None, fields=None, file_formats=None) is None
