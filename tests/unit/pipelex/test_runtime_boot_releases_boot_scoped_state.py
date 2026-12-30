"""Boot-scoped hub state must not outlive the boot that set it.

`is_dry_run_forced` and `boot_orchestrator` are boot *arguments* parked on the hub, not configuration:
nothing reloads them, and `setup()` writes both unconditionally on the way up. So the only thing that
can clear them is teardown — and teardown does not discard the hub itself (`set_runtime_hub` overwrites
a `ClassVar` with no reset counterpart, so `get_runtime_hub()` keeps handing out the torn-down hub).
Without an explicit release, a process that has torn down still answers `is_dry_run_forced()` with the
previous boot's keyless verdict and `get_boot_orchestrator()` with the previous boot's orchestrator,
while no boot is active at all.

The isolated-execution probe is the third piece of that state and the one written *conditionally* —
only a boot-orchestrator plugin claiming `HubSlot.ISOLATED_EXECUTION_PROBE` installs one — so a boot
that claims nothing inherits rather than overwrites, and only the release stands between a torn-down
Temporal worker's replay/activity split and the next thing to ask `is_in_isolated_execution()`.
"""

from types import SimpleNamespace
from typing import cast

import pytest
from pytest_mock import MockerFixture

from pipelex.core.method_trees.method_file_store import LOCAL_METHOD_FILES, LocalMethodFileStore
from pipelex.pipe_operators.doc_gen.template_file_stage import DocGenTemplateFileStage
from pipelex.pipelex import Pipelex
from pipelex.plugins.contract import PLUGIN_API_VERSION
from pipelex.plugins.plugin_group import PluginGroup
from pipelex.plugins.registrar import PluginRegistrar
from pipelex.runtime_hub import (
    get_boot_orchestrator,
    get_method_file_store,
    get_runtime_hub,
    get_template_file_stage,
    is_dry_run_forced,
    is_in_isolated_execution,
)
from pipelex.system.process_memory import ProcessMemoryCap, ProcessMemoryRequest, process_memory_slot
from pipelex.system.runtime import IntegrationMode, runtime_manager
from pipelex.system.telemetry.workflow_execution import WorkflowExecutionProtocol, get_workflow_execution, workflow_execution_slot
from pipelex.system.work_policy import WorkRefusal, WorkRequest, work_policy_slot


class TestTeardownReleasesBootScopedHubState:
    def test_teardown_clears_the_flags_a_boot_set(self) -> None:
        Pipelex.teardown_if_needed()
        try:
            Pipelex.make(
                integration_mode=IntegrationMode.CI if runtime_manager.is_ci_testing else IntegrationMode.PYTEST,
                needs_inference=False,
            )
            # A keyless boot is what sets `is_dry_run_forced`. The orchestrator is set by hand rather
            # than through `make(boot_orchestrator=...)`, which would need that plugin installed to get
            # past the unknown-name guard; what is under test is the release, not the guard.
            get_runtime_hub().set_boot_orchestrator(boot_orchestrator="temporal")
            assert is_dry_run_forced() is True, "the keyless boot did not force dry run — the premise is gone"

            Pipelex.teardown_if_needed()

            assert is_dry_run_forced() is False, (
                "teardown left `is_dry_run_forced` set — anything asking before the next boot re-establishes "
                "it is told every run is forced to DRY by a boot that no longer exists"
            )
            assert get_boot_orchestrator() is None, (
                "teardown left the orchestrator name on the hub — run-time code asking whether it owns the process would be answered by a dead boot"
            )
        finally:
            Pipelex.teardown_if_needed()

    def test_teardown_releases_the_isolated_execution_probe(self) -> None:
        """The probe a plugin installs is boot-scoped too, and it is installed conditionally.

        Set by hand rather than by claiming the slot, which would need the plugin installed; what is
        under test is the release, not the claim. `ReportingManager` reads the module-level accessor
        to decide whether a usage emission goes to the per-process log instead of the registered
        buffer, so a probe surviving its boot mis-routes usage attribution for whatever asks next.
        """
        Pipelex.teardown_if_needed()
        try:
            Pipelex.make(
                integration_mode=IntegrationMode.CI if runtime_manager.is_ci_testing else IntegrationMode.PYTEST,
                needs_inference=False,
            )
            get_runtime_hub().set_isolated_execution_probe(lambda: True)
            assert is_in_isolated_execution() is True, "the probe was not installed — the premise is gone"

            Pipelex.teardown_if_needed()

            assert is_in_isolated_execution() is False, (
                "teardown left the plugin's probe on the hub — a later caller is told it runs inside an "
                "isolated sub-execution of a boot that no longer exists"
            )
        finally:
            Pipelex.teardown_if_needed()

    def test_teardown_releases_the_workflow_execution_probe(self) -> None:
        """The probe a boot-orchestrator plugin claims is installed conditionally too, and a span must never read a dead boot's workflow.

        Installed by hand rather than by claiming the slot, which would need the plugin installed; what is under test
        is the release. A probe surviving its boot would give a later span a workflow's ids and clock, or drop its end
        as a replay.
        """
        Pipelex.teardown_if_needed()
        try:
            Pipelex.make(
                integration_mode=IntegrationMode.CI if runtime_manager.is_ci_testing else IntegrationMode.PYTEST,
                needs_inference=False,
            )
            stand_in = cast("WorkflowExecutionProtocol", object())
            workflow_execution_slot.install(probe=lambda: stand_in)
            assert get_workflow_execution() is stand_in, "the probe was not installed — the premise is gone"

            Pipelex.teardown_if_needed()

            assert get_workflow_execution() is None, (
                "teardown left the plugin's probe in its slot — a later span is told it runs in the workflow code of a boot that no longer exists"
            )
        finally:
            workflow_execution_slot.reset()
            Pipelex.teardown_if_needed()

    def test_a_boot_installs_the_claimed_work_policy_and_process_memory_and_teardown_releases_them(self, mocker: MockerFixture) -> None:
        """An installed kernel-group plugin answers the work policy, and the memory a process may hold, from boot to teardown."""

        def pass_everything(_request: WorkRequest, /) -> WorkRefusal | None:
            return None

        def cap_nothing(_request: ProcessMemoryRequest, /) -> ProcessMemoryCap | None:
            return None

        class WorkPolicyPlugin:
            name = "work_policy_stand_in"
            targets_api = PLUGIN_API_VERSION

            def register(self, registrar: PluginRegistrar) -> None:
                registrar.claim_work_policy(lambda: pass_everything)
                registrar.claim_process_memory(lambda: cap_nothing)

        entry_point = SimpleNamespace(name=WorkPolicyPlugin.name, load=WorkPolicyPlugin)

        def installed_entry_points(*, group: str) -> list[SimpleNamespace]:
            return [entry_point] if group == PluginGroup.KERNEL else []

        Pipelex.teardown_if_needed()
        try:
            mocker.patch("importlib.metadata.entry_points", side_effect=installed_entry_points)
            Pipelex.make(
                integration_mode=IntegrationMode.CI if runtime_manager.is_ci_testing else IntegrationMode.PYTEST,
                needs_inference=False,
            )
            assert work_policy_slot.current() is pass_everything
            assert process_memory_slot.current() is cap_nothing

            Pipelex.teardown_if_needed()

            assert work_policy_slot.current() is None
            assert process_memory_slot.current() is None
        finally:
            work_policy_slot.reset()
            process_memory_slot.reset()
            Pipelex.teardown_if_needed()


class TestMethodFileSeams:
    def test_a_boot_installs_the_local_store_and_the_template_file_stage_and_teardown_releases_them(self) -> None:
        """Unclaimed, the method file store is the local one; the interpreter's boot installs the template file stage, and teardown removes it."""
        Pipelex.teardown_if_needed()
        try:
            Pipelex.make(
                integration_mode=IntegrationMode.CI if runtime_manager.is_ci_testing else IntegrationMode.PYTEST,
                needs_inference=False,
            )
            assert get_method_file_store() is LOCAL_METHOD_FILES
            assert isinstance(get_template_file_stage(), DocGenTemplateFileStage)
            get_runtime_hub().set_method_file_store(method_file_store=LocalMethodFileStore())

            Pipelex.teardown_if_needed()

            assert get_method_file_store() is LOCAL_METHOD_FILES, "teardown left a store a plugin installed for a boot that no longer exists"
            with pytest.raises(RuntimeError, match="template file stage is not installed"):
                get_template_file_stage()
        finally:
            Pipelex.teardown_if_needed()
