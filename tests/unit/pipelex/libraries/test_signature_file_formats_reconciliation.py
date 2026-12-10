"""Every signature of a pipe binds its implementation's `file_formats`, whatever order the bundles load in, and the
declaration that wins a pipe keeps its own bundle's tree, result line and elaboration, even when the crate carries a copy of
its blueprint holding its signatures' lists.
"""

from itertools import permutations
from typing import Any

import pytest

from pipelex.core.method_trees.method_file_store import HeldFile, tree_of_held_files
from pipelex.core.method_trees.tree_bundle import TreeBundle
from pipelex.libraries.library_crate_factory import LibraryCrateFactory
from pipelex.libraries.pipe.exceptions import PipeLibraryError
from pipelex.mthds_parsing.pipelex_bundle_blueprint import MainPipeResultLine, PipelexBundleBlueprint


def _bundle(*, name: str, read: dict[str, Any]) -> PipelexBundleBlueprint:
    return PipelexBundleBlueprint.model_validate(
        {"source": f"/fake/{name}.mthds", "domain": "reconcile", "description": "Reconciliation domain", "pipe": {"read": read}}
    )


def _signature(*, name: str, doc_slot: str | dict[str, Any]) -> PipelexBundleBlueprint:
    return _bundle(name=name, read={"description": "Read a contract", "inputs": {"doc": doc_slot}, "output": "Text"})


def _implementation(*, doc_slot: str | dict[str, Any]) -> PipelexBundleBlueprint:
    return _bundle(
        name="implementation",
        read={"type": "PipeLLM", "description": "Read a contract", "inputs": {"doc": doc_slot}, "output": "Text", "prompt": "Read $doc."},
    )


def _orders(*blueprints: PipelexBundleBlueprint) -> list[list[PipelexBundleBlueprint]]:
    return [list(order) for order in permutations(blueprints)]


def _doc_formats(*, blueprints: list[PipelexBundleBlueprint]) -> list[str] | None:
    crate = LibraryCrateFactory.make_from_blueprints(blueprints=[blueprint.model_copy(deep=True) for blueprint in blueprints])
    winner = crate.pipes["reconcile.read"]
    assert winner.inputs is not None
    slot = winner.inputs["doc"]
    return None if isinstance(slot, str) else slot.file_formats


class TestSignatureFileFormatsReconciliation:
    @pytest.mark.parametrize("is_implemented", [True, False], ids=["with-implementation", "signatures-only"])
    def test_signatures_listing_different_formats_for_a_slot_are_refused_in_every_order(self, is_implemented: bool):
        signatures = [
            _signature(name="wide", doc_slot={"concept": "Document", "file_formats": ["pdf", "docx"]}),
            _signature(name="narrow", doc_slot={"concept": "Document", "file_formats": ["pdf"]}),
        ]
        blueprints = [*signatures, _implementation(doc_slot="Document")] if is_implemented else signatures
        for order in _orders(*blueprints):
            with pytest.raises(PipeLibraryError, match=r"file formats") as raised:
                LibraryCrateFactory.make_from_blueprints(blueprints=[blueprint.model_copy(deep=True) for blueprint in order])
            assert raised.value.own_error_code == "method.signature_mismatch"

    def test_an_implementation_widening_any_signature_is_refused_in_every_order(self):
        """A signature listing no formats beside one listing `pdf` does not lift the `pdf` promise."""
        blueprints = (
            _signature(name="listing", doc_slot={"concept": "Document", "file_formats": ["pdf"]}),
            _signature(name="unlisted", doc_slot="Document"),
            _implementation(doc_slot={"concept": "Document", "file_formats": ["docx"]}),
        )
        for order in _orders(*blueprints):
            with pytest.raises(PipeLibraryError, match=r"widens the file formats") as raised:
                LibraryCrateFactory.make_from_blueprints(blueprints=[blueprint.model_copy(deep=True) for blueprint in order])
            assert raised.value.own_error_code == "method.signature_mismatch"

    @pytest.mark.parametrize("is_implemented", [True, False], ids=["with-implementation", "signatures-only"])
    def test_a_slot_unlisted_by_the_winner_takes_the_list_a_signature_states_in_every_order(self, is_implemented: bool):
        signatures = [
            _signature(name="listing", doc_slot={"concept": "Document", "file_formats": ["pdf"]}),
            _signature(name="unlisted", doc_slot="Document"),
        ]
        blueprints = [*signatures, _implementation(doc_slot="Document")] if is_implemented else signatures
        for order in _orders(*blueprints):
            assert _doc_formats(blueprints=order) == ["pdf"]


def _placed(*, blueprint: PipelexBundleBlueprint, tree_marker: bytes) -> PipelexBundleBlueprint:
    tree = tree_of_held_files(
        files={"main.mthds": HeldFile.of_bytes(data=b'domain = "reconcile"\n'), "marker.txt": HeldFile.of_bytes(data=tree_marker)}
    )
    blueprint.place_in_tree(tree_bundle=TreeBundle(tree=tree, tree_path="main.mthds"))
    return blueprint


class TestWinningDeclarationBinding:
    @pytest.mark.parametrize("is_signature_first", [True, False], ids=["signature-first", "implementation-first"])
    def test_an_implementation_carrying_its_signature_s_formats_keeps_its_own_bundle(self, is_signature_first: bool):
        """The implementation leaves its slot unlisted, so the crate holds a copy of it carrying the signature's list: the
        tree its steps resolve files in, its source and its manifest's result line are still its own bundle's.
        """
        signature = _placed(
            blueprint=_signature(name="signature", doc_slot={"concept": "Document", "file_formats": ["pdf"]}), tree_marker=b"signature"
        )
        implementation = _placed(blueprint=_implementation(doc_slot="Document"), tree_marker=b"implementation")
        implementation.attach_main_pipe_result_line(main_pipe_result_line=MainPipeResultLine(pipe_code="read", result_line="Read {{ output.text }}"))
        expected_tree = implementation.tree_bundle
        assert expected_tree is not None
        blueprints = [signature, implementation] if is_signature_first else [implementation, signature]

        crate = LibraryCrateFactory.make_from_blueprints(blueprints=blueprints)

        winner = crate.pipes["reconcile.read"]
        assert winner.is_signature is False
        assert winner.inputs is not None
        slot = winner.inputs["doc"]
        assert not isinstance(slot, str)
        assert slot.file_formats == ["pdf"]
        assert crate.source_map["reconcile.read"] == "/fake/implementation.mthds"
        assert crate.tree_bundles["reconcile.read"] == expected_tree.make_ref()
        assert crate.result_lines == {"reconcile.read": "Read {{ output.text }}"}
