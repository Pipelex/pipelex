"""Unit tests for bundle-level graph generation dispatch."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from pipelex.graph.graph_rendering import GraphFormat
from pipelex.graph.method_source import MethodSource
from pipelex.pipeline.bundle_graph_rendering import generate_graph_for_bundle
from pipelex.pipeline.dry_run_pipeline import DryRunPipelineResult
from pipelex.tools.misc.chart_utils import FlowchartDirection
from tests.helpers.pipe_io_artifacts import make_pipe_io_artifacts

if TYPE_CHECKING:
    from pathlib import Path

    from pytest_mock import MockerFixture

BUNDLE_GRAPH_RENDERING_MODULE = "pipelex.pipeline.bundle_graph_rendering"

BUNDLE_CONTENT = 'domain = "test_domain"\nmain_pipe = "test_pipe"\n'
METHOD_SOURCES = [MethodSource(name="bundle.mthds", content=BUNDLE_CONTENT)]
PIPE_IO_ARTIFACTS = make_pipe_io_artifacts()


class _FolderMaker:
    """Hands back one folder, whatever pipe the graph draws, and records the pipes it was asked to make a folder for."""

    def __init__(self, *, folder: Path) -> None:
        self.folder = folder
        self.pipes_drawn: list[str] = []

    def __call__(self, *, pipe_code: str) -> Path:
        self.pipes_drawn.append(pipe_code)
        return self.folder


@pytest.mark.asyncio(loop_scope="class")
class TestGenerateGraphForBundle:
    """Tests for generate_graph_for_bundle format dispatch, rename branch, and return shape."""

    def _setup_mocks(
        self,
        mocker: MockerFixture,
        tmp_path: Path,
        saved_files: dict[str, Path],
    ) -> dict[str, Any]:
        """Create the bundle file and patch the bundle_graph_rendering collaborators.

        The renderer and the saver are patched as a whole: `render_graph_outputs` lives in the
        kernel-layer `pipelex.graph.graph_rendering` and `save_graph_outputs_to_dir` in
        `pipelex.graph.graph_factory`, both this module's collaborators, not its internals. How the
        renderer maps the inclusion flags onto the graph config is its own test's business
        (`tests/unit/pipelex/graph/test_graph_rendering.py`); what belongs here is the dispatch.
        """
        bundle_path = tmp_path / "bundle.mthds"
        bundle_path.write_text(BUNDLE_CONTENT, encoding="utf-8")

        graph_spec_mock = mocker.MagicMock()
        mock_dry_run = mocker.patch(
            f"{BUNDLE_GRAPH_RENDERING_MODULE}.dry_run_pipeline",
            new_callable=mocker.AsyncMock,
            return_value=DryRunPipelineResult(
                graph_spec=graph_spec_mock, pipe_ref="pipe_code", method_sources=METHOD_SOURCES, pipe_io_artifacts=PIPE_IO_ARTIFACTS
            ),
        )

        execution_config_mock = mocker.MagicMock()
        config_mock = mocker.MagicMock()
        config_mock.interpreter.pipeline_execution.with_execution_overrides.return_value = execution_config_mock
        mocker.patch(f"{BUNDLE_GRAPH_RENDERING_MODULE}.get_config", return_value=config_mock)

        graph_outputs_mock = mocker.MagicMock()
        mock_render = mocker.patch(
            f"{BUNDLE_GRAPH_RENDERING_MODULE}.render_graph_outputs",
            new_callable=mocker.AsyncMock,
            return_value=graph_outputs_mock,
        )
        mock_save = mocker.patch(f"{BUNDLE_GRAPH_RENDERING_MODULE}.save_graph_outputs_to_dir", return_value=saved_files)

        return {
            "bundle_path": bundle_path,
            "graph_spec_mock": graph_spec_mock,
            "mock_dry_run": mock_dry_run,
            "config_mock": config_mock,
            "execution_config_mock": execution_config_mock,
            "mock_render": mock_render,
            "graph_outputs_mock": graph_outputs_mock,
            "mock_save": mock_save,
        }

    @pytest.mark.parametrize(
        ("graph_format", "expected_mermaidflow", "expected_reactflow"),
        [
            (GraphFormat.MERMAIDFLOW, True, False),
            (GraphFormat.REACTFLOW, False, True),
            (GraphFormat.BOTH, True, True),
        ],
    )
    async def test_format_dispatch_sets_inclusion_flags(
        self,
        mocker: MockerFixture,
        tmp_path: Path,
        graph_format: GraphFormat,
        expected_mermaidflow: bool,
        expected_reactflow: bool,
    ) -> None:
        """Each graph format should map to the matching mermaidflow/reactflow inclusion flags."""
        mocks = self._setup_mocks(mocker, tmp_path, saved_files={})

        await generate_graph_for_bundle(
            bundle_path=mocks["bundle_path"],
            graph_format=graph_format,
            make_output_folder=_FolderMaker(folder=tmp_path),
        )

        render_kwargs = mocks["mock_render"].call_args.kwargs
        assert render_kwargs["include_mermaidflow"] is expected_mermaidflow
        assert render_kwargs["include_reactflow"] is expected_reactflow
        assert render_kwargs["method_sources"] == METHOD_SOURCES
        assert render_kwargs["pipe_io_artifacts"] is PIPE_IO_ARTIFACTS
        assert render_kwargs["graph_config"] is mocks["execution_config_mock"].graph
        overrides_kwargs = mocks["config_mock"].interpreter.pipeline_execution.with_execution_overrides.call_args.kwargs
        assert overrides_kwargs == {"generate_graph": True, "mock_inputs": True}

    async def test_rename_branch_sanitizes_traversal_name(
        self,
        mocker: MockerFixture,
        tmp_path: Path,
    ) -> None:
        """A traversal-laden graph_name should be renamed to a safe filename in the same dir."""
        original_path = tmp_path / "reactflow.html"
        original_path.write_text("<html></html>", encoding="utf-8")
        mocks = self._setup_mocks(mocker, tmp_path, saved_files={"reactflow_html": original_path})

        result = await generate_graph_for_bundle(
            bundle_path=mocks["bundle_path"],
            graph_format=GraphFormat.REACTFLOW,
            make_output_folder=_FolderMaker(folder=tmp_path),
            graph_name="../../evil.html",
        )

        renamed_path = tmp_path / "evil.html"
        assert renamed_path.is_file()
        assert not original_path.exists()
        assert result["graph_files"] == {"reactflow_html": str(renamed_path)}

    async def test_no_reactflow_key_skips_rename(
        self,
        mocker: MockerFixture,
        tmp_path: Path,
    ) -> None:
        """Without a reactflow_html entry, saved files pass through as strings with no rename."""
        mermaid_path = tmp_path / "mermaid.html"
        mermaid_path.write_text("<html></html>", encoding="utf-8")
        mocks = self._setup_mocks(mocker, tmp_path, saved_files={"mermaidflow_html": mermaid_path})

        result = await generate_graph_for_bundle(
            bundle_path=mocks["bundle_path"],
            graph_format=GraphFormat.MERMAIDFLOW,
            make_output_folder=_FolderMaker(folder=tmp_path),
            graph_name="renamed.html",
        )

        assert mermaid_path.is_file()
        assert not (tmp_path / "renamed.html").exists()
        assert result["graph_files"] == {"mermaidflow_html": str(mermaid_path)}

    @pytest.mark.parametrize(
        ("direction", "expected_direction"),
        [
            (None, None),
            (FlowchartDirection.LEFT_TO_RIGHT, str(FlowchartDirection.LEFT_TO_RIGHT)),
        ],
    )
    async def test_return_shape(
        self,
        mocker: MockerFixture,
        tmp_path: Path,
        direction: FlowchartDirection | None,
        expected_direction: str | None,
    ) -> None:
        """The result should carry the folder the graph was written to, dry-run pipe_code, and stringified direction."""
        mocks = self._setup_mocks(mocker, tmp_path, saved_files={})
        graph_folder = tmp_path / "results" / "pipe_code_output_01"

        result = await generate_graph_for_bundle(
            bundle_path=mocks["bundle_path"],
            graph_format=GraphFormat.BOTH,
            make_output_folder=_FolderMaker(folder=graph_folder),
            direction=direction,
        )

        assert result["graph_output_dir"] == str(graph_folder)
        assert result["pipe_code"] == "pipe_code"
        assert result["direction"] == expected_direction

    async def test_pipe_code_override_passed_to_dry_run(
        self,
        mocker: MockerFixture,
        tmp_path: Path,
    ) -> None:
        """An explicit graph target should be passed to the pipeline dry-run helper."""
        mocks = self._setup_mocks(mocker, tmp_path, saved_files={})

        await generate_graph_for_bundle(
            bundle_path=mocks["bundle_path"],
            graph_format=GraphFormat.REACTFLOW,
            make_output_folder=_FolderMaker(folder=tmp_path),
            pipe_code="other_pipe",
        )

        mocks["mock_dry_run"].assert_awaited_once()
        assert mocks["mock_dry_run"].call_args.kwargs["pipe_code"] == "other_pipe"

    async def test_the_graph_is_written_to_the_folder_made_for_the_pipe_drawn(
        self,
        mocker: MockerFixture,
        tmp_path: Path,
    ) -> None:
        """The folder is made once the dry run has settled the pipe, never the bundle's own folder, and the renderer writes there."""
        mocks = self._setup_mocks(mocker, tmp_path, saved_files={})
        folder_maker = _FolderMaker(folder=tmp_path / "elsewhere")

        await generate_graph_for_bundle(
            bundle_path=mocks["bundle_path"],
            graph_format=GraphFormat.REACTFLOW,
            make_output_folder=folder_maker,
        )

        assert folder_maker.pipes_drawn == ["pipe_code"]
        assert mocks["mock_save"].call_args.kwargs == {"graph_outputs": mocks["graph_outputs_mock"], "output_dir": tmp_path / "elsewhere"}

    async def test_a_render_that_fails_makes_no_folder(
        self,
        mocker: MockerFixture,
        tmp_path: Path,
    ) -> None:
        """The folder is made only once the graph has rendered, so a failed render spends no folder number and leaves nothing."""
        mocks = self._setup_mocks(mocker, tmp_path, saved_files={})
        render_error = RuntimeError("the renderer broke")
        mocks["mock_render"].side_effect = render_error
        folder_maker = _FolderMaker(folder=tmp_path / "elsewhere")

        with pytest.raises(RuntimeError) as exc_info:
            await generate_graph_for_bundle(
                bundle_path=mocks["bundle_path"],
                graph_format=GraphFormat.REACTFLOW,
                make_output_folder=folder_maker,
            )

        assert exc_info.value is render_error
        assert folder_maker.pipes_drawn == []
        mocks["mock_save"].assert_not_called()
