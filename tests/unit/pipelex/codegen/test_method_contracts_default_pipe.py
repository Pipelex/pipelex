"""The default pipe of the contracts document: the manifest's `main_pipe` first, else the closure's single one.

The engine's entry lookup is stubbed, so each branch of the selection is pinned, including those a loaded and
validated library rarely reaches, such as a declared `main_pipe` the lookup cannot select.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from mthds.package.manifest.schema import DomainExports, MethodsManifest
from mthds.protocol.problem.registry import CoreCode

from pipelex.codegen.contracts import _default_pipe_ref  # pyright: ignore[reportPrivateUsage]
from pipelex.core.domains.domain_blueprint import DomainBlueprint
from pipelex.errors.problem import ProblemView
from pipelex.libraries.library_crate import LibraryCrate
from pipelex.libraries.pipe.exceptions import EntryPipeAmbiguousError, PipeNotFoundError
from pipelex.pipeline.exceptions import MethodEntryError

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

CONTRACTS = "pipelex.codegen.contracts"


def _crate(*, main_pipes: dict[str, str | None]) -> LibraryCrate:
    return LibraryCrate(
        domains={domain: DomainBlueprint(code=domain, description="d", main_pipe=main_pipe) for domain, main_pipe in main_pipes.items()}
    )


def _manifest(*, main_pipe: str) -> MethodsManifest:
    return MethodsManifest(
        address="github.com/example/probe",
        version="1.0.0",
        description="Probe",
        main_pipe=main_pipe,
        exports={"scoring": DomainExports(pipes=[main_pipe])},
    )


def _selecting(mocker: MockerFixture, *, pipe_ref: str) -> None:
    mocker.patch(f"{CONTRACTS}.get_required_entry_pipe").return_value.pipe_ref = pipe_ref


class TestDefaultPipeRef:
    def test_the_closure_s_single_main_pipe_without_a_manifest(self, mocker: MockerFixture) -> None:
        _selecting(mocker, pipe_ref="scoring.run_scoring")

        assert _default_pipe_ref(crate=_crate(main_pipes={"scoring": "run_scoring"}), manifest=None) == "scoring.run_scoring"

    def test_several_main_pipes_have_no_default(self, mocker: MockerFixture) -> None:
        lookup = mocker.patch(f"{CONTRACTS}.get_required_entry_pipe")

        assert _default_pipe_ref(crate=_crate(main_pipes={"a": "run_a", "b": "run_b"}), manifest=None) is None
        lookup.assert_not_called()

    def test_no_main_pipe_has_no_default(self) -> None:
        assert _default_pipe_ref(crate=_crate(main_pipes={"scoring": None}), manifest=None) is None

    @pytest.mark.parametrize("lookup_error", [PipeNotFoundError("gone"), EntryPipeAmbiguousError("twice")])
    def test_a_declared_main_pipe_that_selects_no_pipe_has_no_default(self, mocker: MockerFixture, lookup_error: Exception) -> None:
        mocker.patch(f"{CONTRACTS}.get_required_entry_pipe", side_effect=lookup_error)

        assert _default_pipe_ref(crate=_crate(main_pipes={"scoring": "run_scoring"}), manifest=None) is None

    def test_the_manifest_main_pipe_wins_over_the_closure_s(self, mocker: MockerFixture) -> None:
        lookup = mocker.patch(f"{CONTRACTS}.get_required_entry_pipe")
        lookup.return_value.pipe_ref = "scoring.draft"

        selected = _default_pipe_ref(crate=_crate(main_pipes={"scoring": "run_scoring"}), manifest=_manifest(main_pipe="draft"))

        assert selected == "scoring.draft"
        assert lookup.call_args.kwargs["pipe_code"] == "draft"

    def test_the_manifest_settles_several_main_pipes(self, mocker: MockerFixture) -> None:
        _selecting(mocker, pipe_ref="scoring.draft")

        assert _default_pipe_ref(crate=_crate(main_pipes={"a": "run_a", "b": "run_b"}), manifest=_manifest(main_pipe="draft")) == "scoring.draft"

    def test_a_manifest_main_pipe_selecting_no_pipe_is_refused_never_a_fall_through(self, mocker: MockerFixture) -> None:
        mocker.patch(f"{CONTRACTS}.get_required_entry_pipe", side_effect=PipeNotFoundError("gone"))
        mocker.patch(f"{CONTRACTS}.get_own_pipes", return_value=[])

        with pytest.raises(MethodEntryError) as exc_info:
            _default_pipe_ref(crate=_crate(main_pipes={"scoring": "run_scoring"}), manifest=_manifest(main_pipe="draft"))

        assert exc_info.value.to_problem(view=ProblemView.CALLER).code == CoreCode.METHOD_PIPE_UNRESOLVED

    def test_a_manifest_main_pipe_matching_several_domains_is_refused(self, mocker: MockerFixture) -> None:
        mocker.patch(
            f"{CONTRACTS}.get_required_entry_pipe",
            side_effect=EntryPipeAmbiguousError("twice").with_params(candidates=["a.draft", "b.draft"]),
        )

        with pytest.raises(MethodEntryError) as exc_info:
            _default_pipe_ref(crate=_crate(main_pipes={}), manifest=_manifest(main_pipe="draft"))

        assert exc_info.value.to_problem(view=ProblemView.CALLER).code == CoreCode.METHOD_REF_AMBIGUOUS
