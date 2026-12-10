"""A site's file fields share subtrees in memory, so neither the run's graph nor the transport form may expand them."""

import json

from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.file_format_fields import FileFormatField
from pipelex.core.pipes.stuff_spec.stuff_spec import STUFF_SPEC_GRAPH_CONTEXT, StuffSpec

_DEPTH = 12


def _shared_tree(*, depth: int) -> dict[str, FileFormatField]:
    """A concept whose two fields each hold the next one, `depth` times over, a PDF at the bottom: one node per level in
    memory, two to the power `depth` paths when written out as a tree.
    """
    node = FileFormatField(formats=["pdf"])
    for _ in range(depth):
        node = FileFormatField(fields={"left": node, "right": node})
    return {"folder": node}


def _spec(*, file_format_fields: dict[str, FileFormatField]) -> StuffSpec:
    concept = Concept(domain_code="claims", code="Case", description="A case", structure_class_name="claims__Case")
    return StuffSpec(concept=concept, file_format_fields=file_format_fields)


def _leaf_formats(*, fields: dict[str, FileFormatField], path: list[str]) -> list[str] | None:
    node = fields[path[0]]
    for segment in path[1:]:
        assert node.fields is not None
        node = node.fields[segment]
    return node.formats


class TestStuffSpecFileFormatFields:
    def test_the_graph_serialization_leaves_the_file_fields_out(self):
        """The run's graph states each field's formats in its concept registry: a spec serialized for it carries none."""
        spec = _spec(file_format_fields=_shared_tree(depth=_DEPTH))
        dumped = spec.model_dump(mode="json", serialize_as_any=True, context=STUFF_SPEC_GRAPH_CONTEXT)
        assert "file_format_fields" not in dumped

    def test_the_transport_form_writes_each_shared_node_once(self):
        """Serialized to cross a process boundary, a node many fields share is written once, so the form grows with the
        nodes in memory, never with the paths through them.
        """
        spec = _spec(file_format_fields=_shared_tree(depth=_DEPTH))
        dumped = spec.model_dump(mode="json", serialize_as_any=True)
        assert len(json.dumps(dumped["file_format_fields"])) < 100 * (_DEPTH + 2)

    def test_the_transport_form_round_trips_to_the_same_sites(self):
        fields = _shared_tree(depth=_DEPTH)
        spec = _spec(file_format_fields=fields)
        restored = StuffSpec.model_validate(json.loads(json.dumps(spec.model_dump(mode="json", serialize_as_any=True))))
        assert restored.file_format_fields == fields
        assert restored.file_format_fields is not None
        deepest_path = ["folder", *(["left", "right"] * (_DEPTH // 2))]
        assert _leaf_formats(fields=restored.file_format_fields, path=deepest_path) == ["pdf"]
        # Shared in memory again once read back, so a further crossing stays as small.
        folder = restored.file_format_fields["folder"]
        assert folder.fields is not None
        assert folder.fields["left"] is folder.fields["right"]

    def test_a_tree_given_whole_is_still_read(self):
        """A spec built from a written-out tree, as an older caller or a test writes it, validates as before."""
        restored = StuffSpec.model_validate(
            {
                "concept": {"domain_code": "claims", "code": "Case", "description": "A case", "structure_class_name": "claims__Case"},
                "file_format_fields": {"contract": {"formats": ["pdf"]}, "nodes": {"fields": {"root": {"formats": ["png"]}}}},
            }
        )
        assert restored.file_format_fields == {
            "contract": FileFormatField(formats=["pdf"]),
            "nodes": FileFormatField(fields={"root": FileFormatField(formats=["png"])}),
        }
