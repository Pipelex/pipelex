from pathlib import Path

import pytest
from mthds.method_tree.digest import digest_of_contents
from mthds.method_tree.models import MethodTree

from pipelex.libraries.written_trees import WRITTEN_METHOD_TREES, write_method_tree
from pipelex.pipeline.bundle_validator import DryRunStatus
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.validate_bundle import validate_bundle
from pipelex.pipeline.validate_in_process import validate_bundles_in_process
from pipelex.pipeline.validation_report import PipelexValidationReport
from pipelex.validation_error_types import ValidationCoverageErrorType

_MANIFEST = """\
[package]
address = "github.com/pipelex-tests/coverage-exports"
version = "1.0.0"
description = "An invented package exporting pipes its main pipe never runs"
main_pipe = "greet_reader"

[exports.coverage_exports]
pipes = [{exported}]
"""

_BUNDLE = b"""\
domain      = "coverage_exports"
description = "An invented package: a main pipe, exported pipes it never runs, and a pipe nothing runs"
main_pipe   = "greet_reader"

[concept.Finding]
description = "One finding of a review"

[concept.Finding.structure]
name = { type = "text", description = "The finding's name", required = true }

[pipe.greet_reader]
type        = "PipeLLM"
description = "Greet the reader"
inputs      = { reader = "Text" }
output      = "Text"
prompt      = "Greet $reader"

[pipe.digest_news]
type = "PipeSequence"
description = "Summarize the news, then title the summary"
inputs = { news = "Text" }
output = "Text"
steps = [
  { pipe = "summarize_news", result = "summary" },
  { pipe = "title_summary", result = "title" },
]

[pipe.summarize_news]
type        = "PipeLLM"
description = "Summarize the news"
inputs      = { news = "Text" }
output      = "Text"
prompt      = "Summarize: $news"

[pipe.title_summary]
type        = "PipeLLM"
description = "Title a summary"
inputs      = { summary = "Text" }
output      = "Text"
prompt      = "Title: $summary"

[pipe.read_third_finding]
type        = "PipeLLM"
description = "Read the third finding, which its own dry run's two mocked findings lack"
inputs      = { findings = "Finding[]" }
output      = "Text"
prompt      = "Third finding: {{ findings[2].name }}"

[pipe.forgotten_note]
type        = "PipeLLM"
description = "A pipe nothing runs and nothing exports"
inputs      = { note = "Text" }
output      = "Text"
prompt      = "Note: $note"
"""


_SIDE_BUNDLE = b"""\
domain      = "coverage_exports_side"
description = "A second bundle of the package, whose main pipe the package's main pipe never runs"
main_pipe   = "read_third_item"

[concept.Item]
description = "One item of a list"

[concept.Item.structure]
name = { type = "text", description = "The item's name", required = true }

[pipe.read_third_item]
type        = "PipeLLM"
description = "Read the third item, which its own dry run's two mocked items lack"
inputs      = { items = "Item[]" }
output      = "Text"
prompt      = "Third item: {{ items[2].name }}"
"""


def _write_package(*, tmp_path: Path, exported: list[str], with_side_bundle: bool = False) -> MethodTree:
    manifest = _MANIFEST.format(exported=", ".join(f'"{pipe_code}"' for pipe_code in exported)).encode()
    contents = {"METHODS.toml": manifest, "coverage_exports.mthds": _BUNDLE}
    if with_side_bundle:
        contents["coverage_exports_side.mthds"] = _SIDE_BUNDLE
    return write_method_tree(contents=contents, destination=tmp_path / "tree", expected_digest=digest_of_contents(contents))


async def _validate_folder(*, tmp_path: Path, exported: list[str], with_side_bundle: bool = False) -> PipelexValidationReport:
    tree = _write_package(tmp_path=tmp_path, exported=exported, with_side_bundle=with_side_bundle)
    with WRITTEN_METHOD_TREES.holding(tree=tree):
        return await validate_bundles_in_process(method_dir=tmp_path / "tree", library_dirs_are_callers=True)


def _unused_pipe_codes(report: PipelexValidationReport) -> list[str | None]:
    return [warning.pipe_code for warning in report.warnings if warning.error_type == ValidationCoverageErrorType.UNUSED_PIPE]


@pytest.mark.asyncio(loop_scope="class")
class TestValidationCoverageExports:
    async def test_an_exported_pipe_the_main_pipe_never_runs_is_dry_run_with_what_it_reaches(self, tmp_path: Path) -> None:
        """The export and the steps it runs are validated; only the pipe neither the main pipe nor an export runs is unused."""
        report = await _validate_folder(tmp_path=tmp_path, exported=["greet_reader", "digest_news"])

        assert {entry["pipe_ref"]: entry["status"] for entry in report.validated_pipes} == {
            "coverage_exports.greet_reader": DryRunStatus.SUCCESS,
            "coverage_exports.digest_news": DryRunStatus.SUCCESS,
            "coverage_exports.summarize_news": DryRunStatus.SUCCESS,
            "coverage_exports.title_summary": DryRunStatus.SUCCESS,
            "coverage_exports.read_third_finding": DryRunStatus.SKIPPED,
            "coverage_exports.forgotten_note": DryRunStatus.SKIPPED,
        }
        assert sorted(code for code in _unused_pipe_codes(report) if code is not None) == ["forgotten_note", "read_third_finding"]

    async def test_a_failing_exported_pipe_the_main_pipe_never_runs_fails_the_validation_located_at_it(self, tmp_path: Path) -> None:
        with pytest.raises(ValidateBundleError) as exc_info:
            await _validate_folder(tmp_path=tmp_path, exported=["greet_reader", "read_third_finding"])

        assert [failure.pipe_code for failure in exc_info.value.dry_run_failures] == ["read_third_finding"]

    async def test_a_bundle_file_of_the_package_validates_its_exports_like_the_folder(self, tmp_path: Path) -> None:
        """Validating the package's bundle file alone dry-runs the exports its tree's manifest lists, as the folder does."""
        tree = _write_package(tmp_path=tmp_path, exported=["greet_reader", "read_third_finding"])

        with WRITTEN_METHOD_TREES.holding(tree=tree), pytest.raises(ValidateBundleError) as exc_info:
            await validate_bundle(mthds_file_path=tmp_path / "tree" / "coverage_exports.mthds")

        assert [failure.pipe_code for failure in exc_info.value.dry_run_failures] == ["read_third_finding"]

    async def test_another_bundle_s_main_pipe_is_an_entry_point_though_no_export_lists_it(self, tmp_path: Path) -> None:
        """MTHDS makes every bundle's `main_pipe` public, so a dependent package can run it: it is dry-run, never unused."""
        with pytest.raises(ValidateBundleError) as exc_info:
            await _validate_folder(tmp_path=tmp_path, exported=["greet_reader"], with_side_bundle=True)

        assert [failure.pipe_code for failure in exc_info.value.dry_run_failures] == ["read_third_item"]

    async def test_a_bundle_file_beside_another_bundle_judges_none_of_its_pipes_unused(self, tmp_path: Path) -> None:
        """A sibling bundle may call any pipe of the file, which the file's validation alone cannot see: each is dry-run."""
        tree = _write_package(tmp_path=tmp_path, exported=["greet_reader"], with_side_bundle=True)

        with WRITTEN_METHOD_TREES.holding(tree=tree), pytest.raises(ValidateBundleError) as exc_info:
            await validate_bundle(mthds_file_path=tmp_path / "tree" / "coverage_exports.mthds")

        assert [failure.pipe_code for failure in exc_info.value.dry_run_failures] == ["read_third_finding"]
