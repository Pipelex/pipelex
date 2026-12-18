"""The default pipe of the contracts document: the entry rule's choice over the bundles the closure loaded.

The rule itself is pinned by `tests/unit/pipelex/pipeline/test_method_entry.py`; these tests pin what the document hands
it, the loaded bundles and the manifest, and that a refusal is a `None` default.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from mthds.package.manifest.schema import DomainExports, MethodsManifest

from pipelex.codegen.contracts import _default_pipe_ref  # pyright: ignore[reportPrivateUsage]
from pipelex.pipeline.method_entry import EntryCandidate

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

CONTRACTS = "pipelex.codegen.contracts"


def _candidate(*, domain: str, pipe_codes: list[str], main_pipe: str | None = None) -> EntryCandidate:
    return EntryCandidate(tree_path=f"{domain}.mthds", domain=domain, main_pipe=main_pipe, pipe_codes=frozenset(pipe_codes))


def _manifest(*, main_pipe: str | None, exporting_domains: list[str]) -> MethodsManifest:
    return MethodsManifest(
        address="github.com/example/probe",
        version="1.0.0",
        description="Probe",
        main_pipe=main_pipe,
        exports={domain: DomainExports(pipes=["draft"]) for domain in exporting_domains},
    )


class TestDefaultPipeRef:
    @pytest.mark.parametrize(
        ("candidates", "manifest", "expected"),
        [
            pytest.param([_candidate(domain="a", pipe_codes=["run_a"], main_pipe="run_a")], None, "a.run_a", id="one-main-pipe"),
            pytest.param([_candidate(domain="a", pipe_codes=["run_a"])], None, None, id="no-main-pipe"),
            pytest.param(
                [_candidate(domain="a", pipe_codes=["run_a"], main_pipe="run_a"), _candidate(domain="b", pipe_codes=["run_b"], main_pipe="run_b")],
                None,
                None,
                id="several-main-pipes",
            ),
            pytest.param(
                [_candidate(domain="a", pipe_codes=["run_a", "draft"], main_pipe="run_a")],
                _manifest(main_pipe="draft", exporting_domains=["a"]),
                "a.draft",
                id="the-manifest-wins-over-the-bundle",
            ),
            pytest.param(
                [_candidate(domain="a", pipe_codes=["run_a"], main_pipe="run_a")],
                _manifest(main_pipe="draft", exporting_domains=["a"]),
                None,
                id="the-manifest-never-falls-through",
            ),
            pytest.param(
                [_candidate(domain="a", pipe_codes=["draft"], main_pipe="draft")],
                _manifest(main_pipe=None, exporting_domains=["a"]),
                None,
                id="a-manifest-without-main-pipe-never-falls-through",
            ),
            pytest.param([], None, None, id="no-bundle"),
        ],
    )
    def test_the_default_is_the_entry_rule_s_choice(
        self, mocker: MockerFixture, candidates: list[EntryCandidate], manifest: MethodsManifest | None, expected: str | None
    ) -> None:
        mocker.patch(f"{CONTRACTS}.get_current_library", return_value="library")
        mocker.patch(f"{CONTRACTS}.get_library_manager")
        mocker.patch(f"{CONTRACTS}.loaded_entry_candidates", return_value=candidates)

        assert _default_pipe_ref(library_dirs=[], manifest=manifest) == expected
