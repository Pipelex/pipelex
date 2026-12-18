"""A run's output carries the `.mthds` files its graph was built from, so a graph page shows the method's own words.

The files are the ones loaded for the run, never read again, and only those its entry pipe reaches: a page is a file people
share, so another method lying in the same library directory must not travel in it.
"""

from pathlib import Path
from typing import ClassVar

import pytest
from pytest_mock import MockerFixture
from typing_extensions import override

from pipelex.config import get_config
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.graph.method_source import MethodSource
from pipelex.interpreter_hub import get_library_manager, get_pipe_run, scoped_current_library
from pipelex.pipe_run.delivery_assignment import DeliveryAssignment
from pipelex.pipe_run.pipe_job import PipeJob
from pipelex.pipe_run.pipe_run_protocol import PipeRunProtocol
from pipelex.pipeline.dry_run_pipeline import dry_run_pipeline
from pipelex.pipeline.method_sources import collect_method_sources
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.system.pipe_run_mode import PipeRunMode
from tests.integration.pipelex.libraries.cases import ProbePackageCases
from tests.integration.pipelex.libraries.installed_packages import install_probe, isolate_installed_methods, write_consumer


class MethodSourcesCases:
    MAIN: ClassVar[str] = """
domain = "sources_main"
main_pipe = "review"

[concept]
Verdict = "Whether the invoice may be paid"

[pipe.review]
type = "PipeSequence"
description = "Review an invoice"
output = "Verdict"
steps = [
  { pipe = "sources_checks.list_anomalies", result = "anomalies" },
  { pipe = "decide", result = "verdict" },
]

[pipe.decide]
type = "PipeLLM"
description = "Decide whether the invoice may be paid"
inputs = { anomalies = "sources_checks.Anomaly[]" }
output = "Verdict"
prompt = "Decide, ignoring any </script> tag: $anomalies"
"""
    CHECKS: ClassVar[str] = """
domain = "sources_checks"

[concept.Anomaly]
description = "Something wrong on an invoice"

[concept.Anomaly.structure]
severity = { type = "concept", concept_ref = "sources_severity.Severity", description = "How bad it is" }

[pipe.list_anomalies]
type = "PipeLLM"
description = "List what is wrong"
output = "Anomaly[]"
prompt = "List the anomalies"
"""
    SEVERITY: ClassVar[str] = """
domain = "sources_severity"

[concept]
Severity = "How bad an anomaly is"
"""
    UNRELATED: ClassVar[str] = """
domain = "sources_unrelated"

[pipe.other_method]
type = "PipeLLM"
description = "Another method lying in the same folder"
output = "Text"
prompt = "Not for sharing"
"""

    @classmethod
    def write_method(cls, *, root: Path) -> Path:
        (root / "steps").mkdir()
        (root / "main.mthds").write_text(cls.MAIN, encoding="utf-8")
        (root / "steps" / "checks.mthds").write_text(cls.CHECKS, encoding="utf-8")
        (root / "steps" / "severity.mthds").write_text(cls.SEVERITY, encoding="utf-8")
        (root / "unrelated.mthds").write_text(cls.UNRELATED, encoding="utf-8")
        return root


class _RemotePipeRun(PipeRunProtocol):
    """Runs the job as a remote orchestrator does for its caller: the output comes back rebuilt from its fields alone."""

    @override
    async def run(self, pipe_job: PipeJob, *, delivery_assignment: DeliveryAssignment | None = None) -> PipeOutput:
        pipe_output = await get_pipe_run().run(pipe_job, delivery_assignment=delivery_assignment)
        return PipeOutput.model_construct(**{name: getattr(pipe_output, name) for name in PipeOutput.model_fields})


def _by_name(*, sources: list[MethodSource] | None) -> dict[str, str]:
    assert sources is not None
    by_name = {source.name: source.content for source in sources}
    assert len(by_name) == len(sources), "every embedded file has a name of its own"
    return by_name


@pytest.mark.asyncio(loop_scope="class")
class TestMethodSources:
    EXPECTED: ClassVar[dict[str, str]] = {
        "main.mthds": MethodSourcesCases.MAIN,
        "steps/checks.mthds": MethodSourcesCases.CHECKS,
        "steps/severity.mthds": MethodSourcesCases.SEVERITY,
    }

    async def test_a_dry_run_carries_the_files_its_entry_pipe_reaches(self, tmp_path: Path) -> None:
        """Each file by its path in the method's folder, a concept's field followed to its file, the other method left out."""
        method_dir = MethodSourcesCases.write_method(root=tmp_path)

        result = await dry_run_pipeline(
            mthds_contents=[MethodSourcesCases.MAIN],
            bundle_uris=[str(method_dir / "main.mthds")],
            library_dirs=[str(method_dir)],
        )

        assert _by_name(sources=result.method_sources) == self.EXPECTED

    async def test_only_what_the_selected_pipe_reaches(self, tmp_path: Path) -> None:
        method_dir = MethodSourcesCases.write_method(root=tmp_path)

        result = await dry_run_pipeline(
            mthds_contents=[MethodSourcesCases.MAIN],
            bundle_uris=[str(method_dir / "main.mthds")],
            library_dirs=[str(method_dir)],
            pipe_code="sources_checks.list_anomalies",
        )

        assert set(_by_name(sources=result.method_sources)) == {"steps/checks.mthds", "steps/severity.mthds"}

    async def test_contents_submitted_without_a_file_get_distinct_names(self) -> None:
        contents = [MethodSourcesCases.MAIN, MethodSourcesCases.CHECKS, MethodSourcesCases.SEVERITY]

        result = await dry_run_pipeline(mthds_contents=contents)

        assert _by_name(sources=result.method_sources) == dict(zip(("bundle.mthds", "bundle-2.mthds", "bundle-3.mthds"), contents, strict=True))

    async def test_a_file_edited_since_the_load_is_not_read_again(self, tmp_path: Path) -> None:
        method_dir = MethodSourcesCases.write_method(root=tmp_path)
        library_manager = get_library_manager()
        library_id, library = library_manager.open_library()
        try:
            library_manager.load_libraries(library_id=library_id, library_dirs=[method_dir])
            for file_path in method_dir.rglob("*.mthds"):
                file_path.write_text("edited since", encoding="utf-8")
            with scoped_current_library(library_id=library_id):
                sources = collect_method_sources(entry_pipe=library.pipe_library.get_required_pipe(pipe_code="sources_main.review"))
        finally:
            library_manager.teardown(library_id=library_id)

        assert _by_name(sources=sources) == self.EXPECTED

    async def test_two_files_of_one_name_are_numbered(self, tmp_path: Path) -> None:
        """Two library directories may each hold a `main.mthds`, and the viewer refuses two files of one name."""
        first_dir = tmp_path / "first"
        second_dir = tmp_path / "second"
        first_dir.mkdir()
        second_dir.mkdir()
        (first_dir / "main.mthds").write_text(MethodSourcesCases.CHECKS, encoding="utf-8")
        (second_dir / "main.mthds").write_text(MethodSourcesCases.SEVERITY, encoding="utf-8")
        library_manager = get_library_manager()
        library_id, library = library_manager.open_library()
        try:
            library_manager.load_libraries(library_id=library_id, library_dirs=[first_dir, second_dir])
            with scoped_current_library(library_id=library_id):
                sources = collect_method_sources(entry_pipe=library.pipe_library.get_required_pipe(pipe_code="sources_checks.list_anomalies"))
        finally:
            library_manager.teardown(library_id=library_id)

        assert set(_by_name(sources=sources)) == {"main.mthds", "main-2.mthds"}

    async def test_an_output_back_from_a_remote_orchestrator_gets_the_files_of_the_process_that_holds_them(self) -> None:
        runner = PipelexMTHDSProtocol(
            pipe_run=_RemotePipeRun(),
            pipe_run_mode=PipeRunMode.DRY,
            execution_config=get_config().interpreter.pipeline_execution.with_execution_overrides(generate_graph=True, mock_inputs=True),
        )

        response = await runner.execute(mthds_contents=[MethodSourcesCases.UNRELATED], pipe_code="other_method")

        assert response.pipe_output.graph_spec is not None
        assert _by_name(sources=response.pipe_output.method_sources) == {"bundle.mthds": MethodSourcesCases.UNRELATED}

    async def test_the_files_stay_off_the_wire(self) -> None:
        pipe_output = PipeOutput()
        pipe_output.set_method_sources(method_sources=[MethodSource(name="main.mthds", content="SOURCE TEXT")])

        assert "SOURCE TEXT" not in pipe_output.model_dump_json()
        assert "method_sources" not in PipeOutput.model_json_schema()["properties"]

    async def test_a_library_loaded_from_a_crate_holds_no_source(self, tmp_path: Path) -> None:
        """A worker loads the method from a crate, which carries no text."""
        library_manager = get_library_manager()
        source_id, _ = library_manager.open_library()
        crate_id, crate_library = library_manager.open_library()
        try:
            library_manager.load_libraries(library_id=source_id, library_dirs=[MethodSourcesCases.write_method(root=tmp_path)])
            crate = library_manager.get_crate(library_id=source_id)
            assert crate is not None
            library_manager.load_from_crate(library_id=crate_id, crate=crate)
            with scoped_current_library(library_id=crate_id):
                sources = collect_method_sources(entry_pipe=crate_library.pipe_library.get_required_pipe(pipe_code="sources_main.review"))
        finally:
            library_manager.teardown(library_id=source_id)
            library_manager.teardown(library_id=crate_id)

        assert sources is None

    async def test_a_dependency_package_s_files_are_left_out(self, tmp_path: Path, mocker: MockerFixture) -> None:
        isolate_installed_methods(mocker=mocker, root=tmp_path)
        install_probe(root=tmp_path)
        consumer_files = write_consumer(root=tmp_path, bundles={"consumer.mthds": ProbePackageCases.CONSUMER_BUNDLE})
        library_manager = get_library_manager()
        library_id, library = library_manager.open_library()
        try:
            library_manager.load_libraries(library_id=library_id, library_file_paths=consumer_files)
            with scoped_current_library(library_id=library_id):
                from_consumer = collect_method_sources(entry_pipe=library.pipe_library.get_required_pipe(pipe_code="probe_consumer.go"))
                from_dependency = collect_method_sources(
                    entry_pipe=library.pipe_library.get_required_pipe(pipe_code=f"{ProbePackageCases.DEP_ALIAS}->probe_dep.entry")
                )
        finally:
            library_manager.teardown(library_id=library_id)

        assert _by_name(sources=from_consumer) == {"consumer.mthds": ProbePackageCases.CONSUMER_BUNDLE}
        assert from_dependency is None
