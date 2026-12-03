"""The corpus generator's divergence gate sees every engine/projection difference.

The generator states one guarantee, in its module docstring and again in `DivergenceCollector`'s:
every difference between the reference projection and the engine's own renderer lands in a declared
class, and an undeclared one fails the command. Nothing in the committed corpus can check that — the
corpus is exactly the case where the projection is *right*. So each case here mutates one projected
value the way a real regression would, and states that the gate reports it rather than absorbing it
into a declared class that would then explain it away in `mthds-js` and `mthds-python` as contract
bytes. The controls beside them state the real divergences, which must keep their class.
"""

from __future__ import annotations

import pytest

from pipelex.cli.dev_cli.commands.generate_projection_corpus_cmd import (
    COMPACT_SHAPE,
    EXPLICIT_SHAPE,
    MOCK_URL_PREFIX,
    DivergenceCollector,
)
from pipelex.core.pipes.variable_multiplicity import PresenceMarker
from pipelex.pipeline.input_form import ListField, ObjectField, ObjectItem, PipeInputFormDescriptor, TextField, TextItem, UnknownField


def _list_slot_descriptor(*, name: str, item_count: int | None) -> PipeInputFormDescriptor:
    """A one-slot descriptor whose only field is a list, fixed-count (`[N]`) or variable (`[]`)."""
    return PipeInputFormDescriptor(
        fields=[
            ListField(
                name=name,
                required=True,
                presence=PresenceMarker.PLAIN,
                gating=item_count is not None,
                item=TextItem(required=True),
                item_count=item_count,
            )
        ]
    )


def _json_slots_descriptor() -> PipeInputFormDescriptor:
    """A descriptor with a `JSON` slot and a `JSON[]` slot, each node an object holding a required `json_obj`."""
    return PipeInputFormDescriptor(
        fields=[
            ObjectField(
                name="json_in",
                required=True,
                presence=PresenceMarker.PLAIN,
                gating=False,
                concept_ref="native.JSON",
                fields=[UnknownField(name="json_obj", required=True)],
            ),
            ListField(
                name="records",
                required=True,
                presence=PresenceMarker.PLAIN,
                gating=False,
                concept_ref="native.JSON",
                item=ObjectItem(required=True, concept_ref="native.JSON", fields=[UnknownField(name="json_obj", required=True)]),
                item_count=None,
            ),
        ]
    )


def _transcript_slot_descriptor() -> PipeInputFormDescriptor:
    """A descriptor with one `Transcript` slot: an object native, whose compact template keeps its envelope."""
    return PipeInputFormDescriptor(
        fields=[
            ObjectField(
                name="transcript_in",
                required=True,
                presence=PresenceMarker.PLAIN,
                gating=False,
                concept_ref="native.Transcript",
                fields=[TextField(name="text", required=True)],
            )
        ]
    )


class TestTheDivergenceGateSeesEveryDifference:
    def test_a_key_only_the_engine_renders_refuses_the_record(self) -> None:
        """A field the projection stopped rendering: the dict walk iterates the projected keys."""
        collector = DivergenceCollector()

        collector.compare(
            engine_value={"title": "title_value", "stamp": "stamp_value"},
            projected_value={"title": "title_value"},
            path=["probe.dossier", COMPACT_SHAPE],
        )

        assert collector.counts.get("engine-only-field") == 1
        # Undeclared on purpose: no bundle reaches it today, so a capture that does must write the
        # declaration rather than inherit one nobody reviewed.
        with pytest.raises(ValueError, match="Undeclared divergence class"):
            collector.declared()

    def test_a_regressed_file_leaf_url_is_not_absorbed_by_its_own_class(self) -> None:
        """The file-leaf arm returned without ever comparing the one key both sides carry."""
        collector = DivergenceCollector()

        collector.compare(
            engine_value={"url": f"{MOCK_URL_PREFIX}url", "width": 100, "mime_type": "image/png"},
            projected_value={"url": "WRONG"},
            path=["probe.probe_native_inputs", COMPACT_SHAPE, "icon"],
        )

        assert collector.counts.get("file-leaf-not-expanded") == 1
        # Nor re-absorbed one arm further down: plain recursion would hand the regressed placeholder
        # to `text-named-url`, whose only test is that the *engine* value is a mock URL.
        assert "text-named-url" not in collector.counts
        assert any("icon.url" in site for site in collector.unclassified), collector.unclassified

    def test_an_intact_file_leaf_stays_one_declared_divergence(self) -> None:
        """The control: the expansion is the declared difference, and it stands alone."""
        collector = DivergenceCollector()

        collector.compare(
            engine_value={"url": f"{MOCK_URL_PREFIX}url", "width": 100, "mime_type": "image/png"},
            projected_value={"url": f"{MOCK_URL_PREFIX}url"},
            path=["probe.probe_native_inputs", COMPACT_SHAPE, "icon"],
        )

        assert collector.counts == {"file-leaf-not-expanded": 1}
        assert not collector.unclassified

    def test_a_wrong_element_count_at_a_fixed_slot_is_not_absorbed(self) -> None:
        """`fixed-count-honoured` means the declared count, not merely more than one element."""
        collector = DivergenceCollector()
        collector.register_fixed_counts(pipe_ref="probe.probe_markers", descriptor=_list_slot_descriptor(name="two", item_count=2))

        collector.compare(
            engine_value=["gadget"],
            projected_value=["gadget", "gadget", "gadget", "gadget"],
            path=["probe.probe_markers", COMPACT_SHAPE, "two"],
        )

        assert "fixed-count-honoured" not in collector.counts
        assert collector.unclassified

    def test_a_duplicated_variable_list_is_not_misattributed(self) -> None:
        """A `Concept[]` slot declares no count, so a second element there is nobody's declared divergence."""
        collector = DivergenceCollector()
        collector.register_fixed_counts(pipe_ref="probe.probe_markers", descriptor=_list_slot_descriptor(name="many", item_count=None))

        collector.compare(
            engine_value=["widget"],
            projected_value=["widget", "widget"],
            path=["probe.probe_markers", COMPACT_SHAPE, "many"],
        )

        assert "fixed-count-honoured" not in collector.counts
        assert collector.unclassified

    def test_an_honoured_fixed_count_keeps_its_class(self) -> None:
        """The control: the engine emits one element whatever the count, and that is the declared difference."""
        collector = DivergenceCollector()
        collector.register_fixed_counts(pipe_ref="probe.probe_markers", descriptor=_list_slot_descriptor(name="two", item_count=2))

        collector.compare(
            engine_value=["gadget"],
            projected_value=["gadget", "gadget"],
            path=["probe.probe_markers", COMPACT_SHAPE, "two"],
        )

        assert collector.counts == {"fixed-count-honoured": 1}
        assert not collector.unclassified

    def test_a_structured_object_collapsed_to_nothing_is_not_absorbed(self) -> None:
        """`unknown-empty-object` means the engine's placeholder for a dict, not any object gone empty."""
        collector = DivergenceCollector()

        collector.compare(
            engine_value={"title": "title_value", "stamp": "stamp_value"},
            projected_value={},
            path=["scaffold.scaffold_nesting", COMPACT_SHAPE, "dossier"],
        )

        assert "unknown-empty-object" not in collector.counts
        # It falls through to the dict walk, where every key the projection stopped rendering is
        # `engine-only-field` — undeclared on purpose, so the whole capture refuses.
        assert collector.counts.get("engine-only-field") == 2
        with pytest.raises(ValueError, match="Undeclared divergence class"):
            collector.declared()

    def test_an_unknown_node_keeps_its_class(self) -> None:
        """The control: the engine's dict placeholder against the empty object the descriptor states."""
        collector = DivergenceCollector()

        collector.compare(
            engine_value={"json_obj_key": "json_obj_value"},
            projected_value={},
            path=["scaffold.scaffold_open_natives", EXPLICIT_SHAPE, "json_in", "content", "json_obj"],
        )

        assert collector.counts == {"unknown-empty-object": 1}
        assert not collector.unclassified

    def test_an_unwrapped_json_slot_keeps_its_class(self) -> None:
        """The compact shape unwraps `json_obj`, so the placeholder sits at the slot, and at each item of a list."""
        collector = DivergenceCollector()
        collector.register_json_unwraps(pipe_ref="scaffold.scaffold_open_natives", descriptor=_json_slots_descriptor())

        collector.compare(
            engine_value={"json_obj_key": "json_obj_value"},
            projected_value={},
            path=["scaffold.scaffold_open_natives", COMPACT_SHAPE, "json_in"],
        )
        collector.compare(
            engine_value={"json_obj_key": "json_obj_value"},
            projected_value={},
            path=["scaffold.scaffold_open_natives", COMPACT_SHAPE, "records", "0"],
        )

        assert collector.counts == {"unknown-empty-object": 2}
        assert not collector.unclassified

    def test_an_unregistered_json_slot_is_not_absorbed(self) -> None:
        """Without the descriptor's word, a slot-level placeholder keyed `json_obj` is a difference the capture refuses."""
        collector = DivergenceCollector()

        collector.compare(
            engine_value={"json_obj_key": "json_obj_value"},
            projected_value={},
            path=["scaffold.scaffold_open_natives", COMPACT_SHAPE, "json_in"],
        )

        assert "unknown-empty-object" not in collector.counts
        with pytest.raises(ValueError, match="Undeclared divergence class"):
            collector.declared()

    def test_a_kept_envelope_beside_the_engines_bare_object_keeps_its_class(self) -> None:
        """An object native's compact slot: the engine unwraps it, the projection keeps the envelope, and the content inside is compared."""
        collector = DivergenceCollector()
        collector.register_kept_envelopes(pipe_ref="scaffold.scaffold_recording_natives", descriptor=_transcript_slot_descriptor())

        collector.compare(
            engine_value={"text": "text_value"},
            projected_value={"concept": "native.Transcript", "content": {"text": "text_value", "language": "language_value"}},
            path=["scaffold.scaffold_recording_natives", COMPACT_SHAPE, "transcript_in"],
        )

        assert collector.counts == {"object-native-keeps-envelope": 1, "optional-field-included": 1}
        assert collector.examples["optional-field-included"][0].path == "transcript_in.content.language"
        assert not collector.unclassified

    def test_a_wrong_value_inside_a_kept_envelope_is_not_absorbed(self) -> None:
        """The envelope is the declared difference, not the content: a regressed value inside it is still unclassified."""
        collector = DivergenceCollector()
        collector.register_kept_envelopes(pipe_ref="scaffold.scaffold_recording_natives", descriptor=_transcript_slot_descriptor())

        collector.compare(
            engine_value={"text": "text_value"},
            projected_value={"concept": "native.Transcript", "content": {"text": "WRONG"}},
            path=["scaffold.scaffold_recording_natives", COMPACT_SHAPE, "transcript_in"],
        )

        assert collector.counts == {"object-native-keeps-envelope": 1}
        assert any("transcript_in.content.text" in site for site in collector.unclassified), collector.unclassified

    def test_an_unregistered_envelope_is_not_absorbed(self) -> None:
        """Without the descriptor's word, two keys named like the envelope are fields the engine never rendered."""
        collector = DivergenceCollector()

        collector.compare(
            engine_value={"text": "text_value"},
            projected_value={"concept": "native.Transcript", "content": {"text": "text_value"}},
            path=["scaffold.scaffold_recording_natives", COMPACT_SHAPE, "transcript_in"],
        )

        assert "object-native-keeps-envelope" not in collector.counts
        with pytest.raises(ValueError, match="Undeclared divergence class"):
            collector.declared()
