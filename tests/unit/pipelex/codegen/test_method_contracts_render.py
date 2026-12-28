"""`MethodContracts.render`: the contracts document's byte discipline, with no library loaded."""

from __future__ import annotations

import json

from mthds.protocol.pipe_io_contracts import (
    IOMultiplicity,
    OutputPresenceMarker,
    PipeInputContract,
    PipeIOContract,
    PipeOutputContract,
    PresenceMarker,
)

from pipelex.codegen.contracts import MethodContracts


def _contracts(*, pipe_io_contracts: dict[str, PipeIOContract] | None = None) -> MethodContracts:
    return MethodContracts(
        engine_version="1.2.3",
        crate_fingerprint="deadbeef",
        default_pipe_ref=None,
        pending_signatures=["scoring.draft"],
        is_runnable=False,
        is_runnable_by_pipe={"scoring.draft": False},
        pipe_io_contracts=pipe_io_contracts or {},
        input_form={},
        output_form={},
    )


class TestMethodContractsRender:
    def test_fields_render_in_their_declared_order_with_the_corpus_byte_discipline(self) -> None:
        text = _contracts().render()

        assert text.endswith("}\n")
        assert not text.endswith("\n\n")
        assert text.startswith('{\n  "engine_version": "1.2.3",\n')
        assert list(json.loads(text)) == [
            "engine_version",
            "crate_fingerprint",
            "default_pipe_ref",
            "pending_signatures",
            "is_runnable",
            "is_runnable_by_pipe",
            "pipe_io_contracts",
            "input_form",
            "output_form",
        ]

    def test_a_null_member_is_kept_never_stripped(self) -> None:
        """Dumped as `/v1/pipe-io` dumps its valid arm: `default_pipe_ref` and a contract's `item_count` stay `null`."""
        contract = PipeIOContract(
            inputs={
                "topic": PipeInputContract(
                    concept_ref="native.Text",
                    presence=PresenceMarker.PLAIN,
                    multiplicity=IOMultiplicity.SINGLE,
                    item_count=None,
                    json_schema={"type": "object"},
                ),
            },
            output=PipeOutputContract(
                concept_ref="native.Text",
                multiplicity=IOMultiplicity.SINGLE,
                item_count=None,
                presence=OutputPresenceMarker.PLAIN,
                optional=False,
                json_schema={"type": "object"},
            ),
        )
        document = json.loads(_contracts(pipe_io_contracts={"scoring.draft": contract}).render())

        assert document["default_pipe_ref"] is None
        assert document["pipe_io_contracts"]["scoring.draft"]["inputs"]["topic"]["item_count"] is None

    def test_non_ascii_text_is_written_as_is(self) -> None:
        text = _contracts().model_copy(update={"default_pipe_ref": "résumé.rédiger"}).render()

        assert '"résumé.rédiger"' in text
