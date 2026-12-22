"""`generate_method_contracts`, the in-process entry point behind `pipelex codegen contracts`, on a real library.

It pins what a host embedding Pipelex relies on: the three artifacts equal what `build_pipe_io_artifacts` (the
builder `/v1/pipe-io` calls) derives for the same pipes, every pipe the closure declares is described, the default
pipe and the runnability facts are right, the rendering is byte-stable, and the call leaves the caller's library
state as it found it.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from mthds.method_tree.lister import list_method_tree
from mthds.protocol.problem.registry import CoreCode

from pipelex.cli.exceptions import BundleClosureEmptyError
from pipelex.codegen.contracts import generate_method_contracts
from pipelex.config import get_config
from pipelex.errors.problem import ProblemView
from pipelex.interpreter_hub import clear_current_library, get_current_library_id_or_none, get_library_manager, get_own_pipes
from pipelex.libraries.crate_normalization import normalize_crate
from pipelex.pipeline.build_pipe_io_artifacts import build_pipe_io_artifacts
from pipelex.pipeline.exceptions import MethodEntryError
from pipelex.pipeline.execution_seams import load_libraries_and_activate
from pipelex.pipeline.method_entry import select_method_entry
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


# A manifest naming the concrete step as the method's main pipe, where the bundle declares the sequence.
MANIFEST_TOML = """\
[package]
address     = "github.com/example/contracts-probe"
version     = "1.0.0"
description = "Contracts probe"
main_pipe   = "{main_pipe}"

[exports.contracts_probe]
pipes = ["{main_pipe}"]
"""

# The same manifest declaring no main pipe, so the method has no entry whatever its bundles declare.
ENTRYLESS_MANIFEST_TOML = """\
[package]
address     = "github.com/example/contracts-probe"
version     = "1.0.0"
description = "Contracts probe"

[exports.contracts_probe]
pipes = ["process_doc"]
"""

# A second domain declaring its own main pipe, so the closure declares two.
OTHER_DOMAIN_MTHDS = """\
domain    = "contracts_other"
main_pipe = "shorten"

[pipe.shorten]
type        = "PipeLLM"
description = "Shorten text."
inputs      = { text = "Text" }
output      = "Text"
prompt      = "Shorten $text."
"""


def _method_folder(*, tmp_path: Path, manifest_main_pipe: str | None = None) -> Path:
    """A method folder holding the mixed bundle, with a manifest naming `manifest_main_pipe` when given.

    A `.git` entry beside it stops the manifest discovery there, so no manifest above the test's folder is read.
    """
    method_dir = tmp_path / "method"
    method_dir.mkdir()
    (method_dir / ".git").mkdir()
    (method_dir / "probe.mthds").write_text(MIXED_MTHDS, encoding="utf-8")
    if manifest_main_pipe is not None:
        (method_dir / "METHODS.toml").write_text(MANIFEST_TOML.format(main_pipe=manifest_main_pipe), encoding="utf-8")
    return method_dir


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
        method_dir = _method_folder(tmp_path=tmp_path)
        bundle = method_dir / "probe.mthds"

        first = generate_method_contracts(library_dirs=[bundle]).render()

        assert generate_method_contracts(library_dirs=[method_dir]).render() == first
        assert generate_method_contracts(library_dirs=[bundle]).render() == first
        assert json.loads(first)["default_pipe_ref"] == "contracts_probe.process_doc"

    def test_no_default_pipe_when_the_closure_declares_none(self, tmp_path: Path) -> None:
        method_dir = _method_folder(tmp_path=tmp_path)
        (method_dir / "probe.mthds").write_text(MIXED_MTHDS.replace('main_pipe = "process_doc"\n', ""), encoding="utf-8")

        assert generate_method_contracts(library_dirs=[method_dir]).default_pipe_ref is None

    def test_no_default_pipe_when_the_closure_declares_several(self, tmp_path: Path) -> None:
        method_dir = _method_folder(tmp_path=tmp_path)
        (method_dir / "other.mthds").write_text(OTHER_DOMAIN_MTHDS, encoding="utf-8")

        assert generate_method_contracts(library_dirs=[method_dir]).default_pipe_ref is None

    @pytest.mark.parametrize(
        ("first_folder_mthds", "expected"),
        [
            pytest.param(REVERSED_MTHDS, "contracts_other.shorten", id="one-folder-declares-one"),
            pytest.param(f'main_pipe = "zeta"\n{REVERSED_MTHDS}', None, id="each-folder-declares-one"),
        ],
    )
    def test_a_closure_of_two_folders_starts_at_the_one_main_pipe_they_declare(
        self, tmp_path: Path, first_folder_mthds: str, expected: str | None
    ) -> None:
        """A closure naming several folders is no single method, so every bundle loaded has its say, whichever folder holds it."""
        first_dir = tmp_path / "order_probe"
        second_dir = tmp_path / "contracts_other"
        for folder, content in ((first_dir, first_folder_mthds), (second_dir, OTHER_DOMAIN_MTHDS)):
            folder.mkdir()
            (folder / "main.mthds").write_text(content, encoding="utf-8")

        assert generate_method_contracts(library_dirs=[first_dir, second_dir]).default_pipe_ref == expected

    def test_a_closure_naming_no_path_is_refused_as_empty(self) -> None:
        """No path given and no default library directory: the closure names no folder, so no manifest is looked for."""
        with pytest.raises(BundleClosureEmptyError):
            generate_method_contracts(library_dirs=[])

    def test_the_manifest_of_a_folder_above_the_one_given_is_read(self, tmp_path: Path) -> None:
        """A folder is rooted at the nearest `METHODS.toml` at or above it, as `pipelex run` roots it."""
        method_dir = _method_folder(tmp_path=tmp_path, manifest_main_pipe="extract_doc")
        steps_dir = method_dir / "steps"
        steps_dir.mkdir()
        (method_dir / "probe.mthds").rename(steps_dir / "probe.mthds")

        assert generate_method_contracts(library_dirs=[method_dir / "steps"]).default_pipe_ref == "contracts_probe.extract_doc"

    def test_a_method_folder_named_twice_is_one_method(self, tmp_path: Path) -> None:
        """A folder given both as a path and as a `-L` directory loads once, so its manifest still decides."""
        method_dir = _method_folder(tmp_path=tmp_path, manifest_main_pipe="extract_doc")

        contracts = generate_method_contracts(library_dirs=[method_dir, method_dir.parent / "." / "method"])

        assert contracts.default_pipe_ref == "contracts_probe.extract_doc"

    def test_a_lone_bundle_file_named_in_another_letter_case_keeps_its_main_pipe(self, tmp_path: Path) -> None:
        method_dir = _method_folder(tmp_path=tmp_path)
        other_case = method_dir / "PROBE.mthds"
        if not other_case.exists():
            pytest.skip("this file system tells letter case apart, so the other spelling names no file")

        assert generate_method_contracts(library_dirs=[other_case]).default_pipe_ref == "contracts_probe.process_doc"

    def test_a_sibling_removed_after_the_load_leaves_the_lone_file_s_main_pipe(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """A sibling bundle deleted between the load and the derivation, by another process, is no match rather than a crash."""
        method_dir = _method_folder(tmp_path=tmp_path, manifest_main_pipe="extract_doc")
        sibling = method_dir / "other.mthds"
        sibling.write_text(OTHER_DOMAIN_MTHDS, encoding="utf-8")
        real_normalize_crate = normalize_crate

        def removing_the_sibling_first(*args: Any, **kwargs: Any) -> Any:
            sibling.unlink()
            return real_normalize_crate(*args, **kwargs)

        mocker.patch("pipelex.codegen.contracts.normalize_crate", side_effect=removing_the_sibling_first)

        assert generate_method_contracts(library_dirs=[method_dir / "probe.mthds"]).default_pipe_ref == "contracts_probe.process_doc"

    def test_a_lone_bundle_file_starts_at_its_own_main_pipe_beside_a_sibling_s(self, tmp_path: Path) -> None:
        """A file inside a package loads with its sibling bundles, whose `main_pipe` never decides the file's default, and neither
        does the manifest beside it.
        """
        method_dir = _method_folder(tmp_path=tmp_path, manifest_main_pipe="extract_doc")
        (method_dir / "other.mthds").write_text(OTHER_DOMAIN_MTHDS, encoding="utf-8")

        contracts = generate_method_contracts(library_dirs=[method_dir / "probe.mthds"])

        # The sibling did load, so the closure declares two main pipes.
        assert "contracts_other.shorten" in contracts.pipe_io_contracts
        assert contracts.default_pipe_ref == "contracts_probe.process_doc"

    def test_a_lone_bundle_file_declaring_no_main_pipe_never_takes_a_sibling_s(self, tmp_path: Path) -> None:
        method_dir = _method_folder(tmp_path=tmp_path, manifest_main_pipe="extract_doc")
        bundle = method_dir / "probe.mthds"
        bundle.write_text(MIXED_MTHDS.replace('main_pipe = "process_doc"\n', ""), encoding="utf-8")
        (method_dir / "other.mthds").write_text(OTHER_DOMAIN_MTHDS, encoding="utf-8")

        contracts = generate_method_contracts(library_dirs=[bundle])

        assert "contracts_other.shorten" in contracts.pipe_io_contracts
        assert contracts.default_pipe_ref is None

    def test_a_manifest_main_pipe_naming_no_pipe_of_the_closure_leaves_no_default(self, tmp_path: Path) -> None:
        """As `/v1/pipe-io` answers under `all_pipes`: every pipe described, no default, the bundle's own `main_pipe` not taken."""
        method_dir = _method_folder(tmp_path=tmp_path, manifest_main_pipe="ghost_pipe")

        contracts = generate_method_contracts(library_dirs=[method_dir])

        assert contracts.default_pipe_ref is None
        assert list(contracts.pipe_io_contracts) == EXPECTED_PIPE_REFS

    @pytest.mark.parametrize(
        ("exporting_domains", "expected"),
        [
            (["contracts_probe"], "contracts_probe.extract_doc"),
            (["contracts_other"], "contracts_other.extract_doc"),
            (["contracts_probe", "contracts_other"], None),
            (["contracts_absent"], None),
        ],
        ids=["exported-by-one", "exported-by-the-other", "exported-by-both", "exported-by-a-domain-no-bundle-declares"],
    )
    def test_a_manifest_main_pipe_is_read_through_its_exports(self, tmp_path: Path, exporting_domains: list[str], expected: str | None) -> None:
        """Two domains define the manifest's `main_pipe`: the default is the pipe of the one exporting it, as a run takes it."""
        method_dir = _method_folder(tmp_path=tmp_path, manifest_main_pipe="extract_doc")
        (method_dir / "other.mthds").write_text(OTHER_DOMAIN_MTHDS.replace("shorten", "extract_doc"), encoding="utf-8")
        package_table = MANIFEST_TOML.format(main_pipe="extract_doc").partition("[exports")[0]
        exports = "".join(f'[exports.{domain}]\npipes = ["extract_doc"]\n' for domain in exporting_domains)
        (method_dir / "METHODS.toml").write_text(package_table + exports, encoding="utf-8")

        assert generate_method_contracts(library_dirs=[method_dir]).default_pipe_ref == expected
        # The default is what a run of the folder starts at, by the same rule over the folder's tree.
        tree = list_method_tree(method_dir)
        if expected is None:
            with pytest.raises(MethodEntryError):
                select_method_entry(tree=tree)
        else:
            assert select_method_entry(tree=tree).pipe_ref == expected

    @pytest.mark.parametrize(
        ("manifest", "expected"),
        [
            (None, "contracts_probe.process_doc"),
            (MANIFEST_TOML.format(main_pipe="shorten").replace("contracts_probe", "contracts_other"), None),
        ],
        ids=["the-nested-package-declares-a-main-pipe-too", "only-the-nested-package-defines-the-manifest-s"],
    )
    def test_a_package_nested_in_the_folder_is_never_where_it_starts(self, tmp_path: Path, manifest: str | None, expected: str | None) -> None:
        """A nested package loads with the folder, so its pipes are described, but it is not the folder's method."""
        method_dir = _method_folder(tmp_path=tmp_path)
        if manifest is not None:
            (method_dir / "METHODS.toml").write_text(manifest, encoding="utf-8")
        nested_dir = method_dir / "nested"
        nested_dir.mkdir()
        nested_manifest = MANIFEST_TOML.format(main_pipe="shorten").replace("contracts_probe", "contracts_other").replace("contracts-probe", "nested")
        (nested_dir / "METHODS.toml").write_text(nested_manifest, encoding="utf-8")
        (nested_dir / "other.mthds").write_text(OTHER_DOMAIN_MTHDS, encoding="utf-8")

        contracts = generate_method_contracts(library_dirs=[method_dir])

        assert contracts.default_pipe_ref == expected
        assert "contracts_other.shorten" in contracts.pipe_io_contracts

    def test_a_manifest_without_main_pipe_leaves_no_default(self, tmp_path: Path) -> None:
        """The manifest says the method has no entry, so the bundle's own `main_pipe` is not read in its place."""
        method_dir = _method_folder(tmp_path=tmp_path)
        (method_dir / "METHODS.toml").write_text(ENTRYLESS_MANIFEST_TOML, encoding="utf-8")

        contracts = generate_method_contracts(library_dirs=[method_dir])

        assert contracts.default_pipe_ref is None
        assert list(contracts.pipe_io_contracts) == EXPECTED_PIPE_REFS

    @pytest.mark.parametrize("manifest_bytes", [b"[package\n", b'[package]\naddress = "\xff"\n'])
    def test_an_unreadable_manifest_is_the_method_s_fault(self, tmp_path: Path, manifest_bytes: bytes) -> None:
        method_dir = _method_folder(tmp_path=tmp_path)
        (method_dir / "METHODS.toml").write_bytes(manifest_bytes)
        previous_library_id = get_current_library_id_or_none()

        with pytest.raises(MethodEntryError) as exc_info:
            generate_method_contracts(library_dirs=[method_dir])

        assert exc_info.value.to_problem(view=ProblemView.CALLER).code == CoreCode.METHOD_PACKAGE_INVALID
        assert get_current_library_id_or_none() == previous_library_id

    def test_restores_the_caller_s_current_library(self, tmp_path: Path, load_empty_library: Callable[[], str]) -> None:
        bundle = tmp_path / "probe.mthds"
        bundle.write_text(MIXED_MTHDS, encoding="utf-8")
        outer_library_id = load_empty_library()

        generate_method_contracts(library_dirs=[bundle])

        assert get_current_library_id_or_none() == outer_library_id

    def test_an_empty_closure_is_refused_and_leaves_no_current_library(self, tmp_path: Path) -> None:
        previous_library_id = get_current_library_id_or_none()
        (tmp_path / ".git").mkdir()

        with pytest.raises(BundleClosureEmptyError):
            generate_method_contracts(library_dirs=[tmp_path])

        assert get_current_library_id_or_none() == previous_library_id
