"""`generate_method_contracts`, the in-process entry point behind `pipelex codegen contracts`, on a real library.

It pins what a host embedding Pipelex relies on: the three artifacts equal what `build_pipe_io_artifacts` (the
builder `/v1/pipe-io` calls) derives for the same pipes, every pipe the closure declares is described, the default
pipe and the runnability facts are right, the rendering is byte-stable, and the call leaves the caller's library
state as it found it.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from pipelex.cli.exceptions import BundleClosureEmptyError
from pipelex.codegen.contracts import generate_method_contracts
from pipelex.config import get_config
from pipelex.interpreter_hub import clear_current_library, get_current_library_id_or_none, get_library_manager, get_own_pipes
from pipelex.pipeline.build_pipe_io_artifacts import build_pipe_io_artifacts
from pipelex.pipeline.execution_seams import load_libraries_and_activate
from pipelex.tools.misc.package_utils import get_package_version

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pytest_mock import MockerFixture

# A main pipe that reaches a signature through its second step, beside a concrete step that runs on its own.
MIXED_MTHDS = """\
domain    = "contracts_probe"
main_pipe = "process_doc"

[concept]
ProbeSummary = "A summary."

[pipe.extract_doc]
type        = "PipeLLM"
description = "Extract text."
inputs      = { doc = "Text" }
output      = "Text"
prompt      = "Extract text from $doc."

[pipe.summarize_extracted]
description = "Summarize extracted text (contract only)."
inputs      = { extracted = "Text" }
output      = "ProbeSummary"

[pipe.process_doc]
type        = "PipeSequence"
description = "Extract then summarize."
inputs      = { doc = "Text" }
output      = "ProbeSummary"
steps = [
  { pipe = "extract_doc", result = "extracted" },
  { pipe = "summarize_extracted", result = "summary" },
]
"""

EXPECTED_PIPE_REFS = ["contracts_probe.extract_doc", "contracts_probe.process_doc", "contracts_probe.summarize_extracted"]

# Two pipes declared against their pipe-ref order, so the load order and the sorted order differ.
REVERSED_MTHDS = """\
domain = "order_probe"

[pipe.zeta]
type        = "PipeLLM"
description = "Rewrite text."
inputs      = { text = "Text" }
output      = "Text"
prompt      = "Rewrite $text."

[pipe.alpha]
type        = "PipeLLM"
description = "Shorten text."
inputs      = { text = "Text" }
output      = "Text"
prompt      = "Shorten $text."
"""


class TestGenerateMethodContracts:
    def test_describes_every_pipe_with_the_pipe_io_builder_s_artifacts(self, tmp_path: Path) -> None:
        bundle = tmp_path / "probe.mthds"
        bundle.write_text(MIXED_MTHDS, encoding="utf-8")

        contracts = generate_method_contracts(library_dirs=[bundle])

        assert contracts.engine_version == get_package_version()
        assert contracts.crate_fingerprint
        assert contracts.default_pipe_ref == "contracts_probe.process_doc"
        assert contracts.pending_signatures == ["contracts_probe.summarize_extracted"]
        assert contracts.is_runnable is False
        assert contracts.is_runnable_by_pipe == {
            "contracts_probe.extract_doc": True,
            "contracts_probe.process_doc": False,
            "contracts_probe.summarize_extracted": False,
        }
        # The maps are ordered by pipe ref, whatever order the bundle declares its pipes in.
        assert list(contracts.pipe_io_contracts) == EXPECTED_PIPE_REFS
        assert list(contracts.input_form) == EXPECTED_PIPE_REFS
        assert list(contracts.output_form) == EXPECTED_PIPE_REFS

        # The same artifacts the builder `/v1/pipe-io` calls derives for the closure's own pipes.
        library_id = load_libraries_and_activate([bundle])
        try:
            expected = build_pipe_io_artifacts(get_own_pipes())
        finally:
            clear_current_library()
            get_library_manager().teardown(library_id=library_id)
        assert contracts.pipe_io_contracts == expected.pipe_io_contracts
        assert contracts.input_form == expected.input_form
        assert contracts.output_form == expected.output_form

    def test_past_the_description_budget_the_forms_still_equal_the_route_s(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """The forms are derived in load order, as `/v1/pipe-io` derives them, and only the maps are sorted afterwards."""
        bundle = tmp_path / "order.mthds"
        bundle.write_text(REVERSED_MTHDS, encoding="utf-8")
        mocker.patch.object(get_config().interpreter.method_limits, "max_shape_description_nodes", 1)

        contracts = generate_method_contracts(library_dirs=[bundle])

        assert list(contracts.input_form) == ["order_probe.alpha", "order_probe.zeta"]
        library_id = load_libraries_and_activate([bundle])
        try:
            expected = build_pipe_io_artifacts(get_own_pipes())
        finally:
            clear_current_library()
            get_library_manager().teardown(library_id=library_id)
        assert contracts.input_form == expected.input_form
        assert contracts.output_form == expected.output_form

    def test_a_file_and_its_directory_render_the_same_bytes_every_time(self, tmp_path: Path) -> None:
        bundle = tmp_path / "probe.mthds"
        bundle.write_text(MIXED_MTHDS, encoding="utf-8")

        first = generate_method_contracts(library_dirs=[bundle]).render()

        assert generate_method_contracts(library_dirs=[tmp_path]).render() == first
        assert generate_method_contracts(library_dirs=[bundle]).render() == first
        assert json.loads(first)["default_pipe_ref"] == "contracts_probe.process_doc"

    def test_no_default_pipe_when_the_closure_declares_none(self, tmp_path: Path) -> None:
        bundle = tmp_path / "probe.mthds"
        bundle.write_text(MIXED_MTHDS.replace('main_pipe = "process_doc"\n', ""), encoding="utf-8")

        assert generate_method_contracts(library_dirs=[bundle]).default_pipe_ref is None

    def test_restores_the_caller_s_current_library(self, tmp_path: Path, load_empty_library: Callable[[], str]) -> None:
        bundle = tmp_path / "probe.mthds"
        bundle.write_text(MIXED_MTHDS, encoding="utf-8")
        outer_library_id = load_empty_library()

        generate_method_contracts(library_dirs=[bundle])

        assert get_current_library_id_or_none() == outer_library_id

    def test_an_empty_closure_is_refused_and_leaves_no_current_library(self, tmp_path: Path) -> None:
        previous_library_id = get_current_library_id_or_none()

        with pytest.raises(BundleClosureEmptyError):
            generate_method_contracts(library_dirs=[tmp_path])

        assert get_current_library_id_or_none() == previous_library_id
