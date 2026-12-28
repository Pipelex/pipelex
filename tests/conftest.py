import logging
from collections.abc import Callable, Generator
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import shortuuid
from pytest_mock import MockerFixture
from typing_extensions import override

from pipelex import log
from pipelex.graph.graph_tracer import INVOCATION_PATH_FAULT_MESSAGE
from pipelex.interpreter_hub import clear_current_library, get_current_library_id_or_none, get_library_manager, set_current_library
from pipelex.methods.fetch_on_miss import forget_failed_fetches
from pipelex.pipelex import Pipelex
from pipelex.system.environment import PIPELEX_HOME_ENV_KEY
from pipelex.system.job_metadata import JobMetadata, RunMetadata
from pipelex.system.runtime import IntegrationMode, runtime_manager
from pipelex.system.telemetry.telemetry_manager_abstract import TelemetryManagerAbstract
from pipelex.test_extras.usage_stats_isolation import turn_usage_stats_off_for_the_session, usage_stats_guarded
from tests.helpers.run_ids import run_id_for_test
from tests.helpers.slow_tests import add_slow_test_option, apply_slow_marker

if TYPE_CHECKING:
    from pipelex.system.telemetry.telemetry_manager import TelemetryManager

pytest_plugins = [
    "pipelex.test_extras.shared_pytest_plugins",
]

TEST_OUTPUTS_DIR = "temp/test_outputs"


def pytest_addoption(parser: pytest.Parser) -> None:
    add_slow_test_option(parser=parser)


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(  # kw-only: ignore — pytest hookimpl, invoked by pluggy as a framework entrypoint
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Mark `slow` the tests `.test_durations` records at or above `--slow-test-seconds` (tests/helpers/slow_tests.py).

    First among the collection hooks, so the marker is in place before pytest's own `-m` deselection and before
    pytest-split cuts the shards.
    """
    apply_slow_marker(config=config, items=items)


# Anonymous usage statistics: no test reports to Pipelex, and none touches this machine's shared state in `~/.mthds/`.
# Turned off in the environment when this conftest loads, before any test runs and before xdist starts its workers, so
# every process a test starts inherits it; `isolate_usage_stats` below guards this process and its workers.
USAGE_STATS_TEST_HOME = turn_usage_stats_off_for_the_session()


def _fast_telemetry_teardown(self: "TelemetryManager") -> None:
    """Skip expensive OTel/PostHog shutdown during tests (~0.49s per call).

    Preserves singleton clearing. Skips PostHog client.shutdown() which flushes
    queues and joins threads. The error trackers, which restore sys.excepthook,
    are reset by the boot's teardown before this runs.

    We still shutdown the TracerProvider to stop the BatchSpanProcessor
    background thread, otherwise it may try to export spans after the
    logging system has been torn down, causing RuntimeError.
    """
    if self._tracer_provider:  # pyright: ignore[reportPrivateUsage]
        try:
            self._tracer_provider.shutdown()  # pyright: ignore[reportPrivateUsage]
        except Exception:  # ruff: ignore[try-except-pass]
            pass  # Suppress all shutdown errors; logging may already be torn down
    TelemetryManagerAbstract.clear_instance()


@pytest.fixture(scope="session", autouse=True)
def cache_configs_for_session(session_mocker: MockerFixture):
    """Optimize teardown for the entire test session."""
    # Skip expensive telemetry shutdown (OTel + PostHog flush) during tests
    from pipelex.system.telemetry.telemetry_manager import TelemetryManager  # ruff: ignore[import-outside-top-level]

    session_mocker.patch.object(TelemetryManager, "teardown", _fast_telemetry_teardown)


@pytest.fixture(scope="session", autouse=True)
def isolate_usage_stats() -> Generator[None, None, None]:
    """Keep the shared statistics state in a temporary home, and fail any attempt to send to a host that is not loopback."""
    with usage_stats_guarded(home=USAGE_STATS_TEST_HOME):
        yield


class _InvocationPathFaultCollector(logging.Handler):
    """Collects the errors a tracer logs when it traces an invocation without its path."""

    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)
        self.records: list[logging.LogRecord] = []

    @override
    def emit(self, record: logging.LogRecord) -> None:
        # A configured caller prefix may precede the message, so the message is matched at the end of the line.
        if record.getMessage().endswith(INVOCATION_PATH_FAULT_MESSAGE):
            self.records.append(record)


@pytest.fixture(autouse=True)
def forget_failed_fetches_between_tests() -> None:
    """Start every test with no failed fetch remembered, so a test fetching a reference another test failed to fetch fetches it."""
    forget_failed_fetches()


@pytest.fixture(autouse=True)
def invocation_path_faults() -> Generator[list[logging.LogRecord], None, None]:
    """Fail any test during which a tracer traced an invocation without its invocation path.

    Tracing never fails a run, so a controller that hands a pipe no place only makes the tracer log the fault
    (`pipelex/graph/graph_tracer.py`): this is where the invariant that every invocation gets a path is enforced, over
    every test that runs a pipe. A test that provokes the fault on purpose requests this fixture by name, checks the
    records it holds, and empties the list.
    """
    collector = _InvocationPathFaultCollector()
    root_logger = logging.getLogger()
    root_logger.addHandler(collector)
    yield collector.records
    root_logger.removeHandler(collector)
    if collector.records:
        fields = [{"pipe_ref": getattr(record, "pipe_ref", None), "node_id": getattr(record, "node_id", None)} for record in collector.records]
        pytest.fail(f"An invocation was traced without its invocation path, which every invocation must have: {fields}")


def _get_test_integration_mode() -> IntegrationMode:
    """Return the appropriate integration mode for tests.

    Uses CI mode in CI environments, PYTEST mode for local development.
    """
    if runtime_manager.is_ci_testing:
        return IntegrationMode.CI
    else:
        return IntegrationMode.PYTEST


@pytest.fixture(scope="module", autouse=True)
def reset_pipelex_config_fixture():
    Pipelex.make(integration_mode=_get_test_integration_mode())
    yield
    Pipelex.teardown_if_needed()


@pytest.fixture
def no_pipelex_home(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unset `PIPELEX_HOME` for a test that stands in a home directory of its own.

    A test that fakes `Path.home()` or `HOME` is asserting about the default `~/.pipelex`, and a
    `PIPELEX_HOME` exported in the developer's shell would move the home configuration directory
    away from the one it faked. A module of such tests opts in with
    `pytestmark = pytest.mark.usefixtures("no_pipelex_home")`.
    """
    monkeypatch.delenv(PIPELEX_HOME_ENV_KEY, raising=False)


@pytest.fixture
def every_folder_trusted(monkeypatch: pytest.MonkeyPatch) -> None:
    """Trust every folder for a test that stands in a project of its own to check what its configuration does.

    A project's `.pipelex/` and `.env` apply only in a folder the person trusts, which a temporary one never is. A
    module of such tests opts in with `pytestmark = pytest.mark.usefixtures("every_folder_trusted")`. The rule itself is
    tested in `tests/unit/pipelex/system/folder_trust/`, which does not. A test that starts a process sets
    `PIPELEX_TRUSTED_FOLDERS` in its environment instead, which this fixture does not reach.
    """

    def trust_everything(*, folder: Path, home_dir: Path) -> bool:
        _ = folder, home_dir
        return True

    for module_name in (
        "pipelex.system.configuration.config_loader",
        "pipelex.system.usage_stats.usage_stats_switches",
        "pipelex.cli.commands.login.api_key_store",
    ):
        monkeypatch.setattr(f"{module_name}.is_folder_trusted", trust_everything)


@pytest.fixture(scope="class")
def load_test_library() -> Generator[Callable[[list[Path]], None], None, None]:
    library_id = None
    prev_library_id = None

    def _load(library_dirs: list[Path]) -> None:
        nonlocal library_id, prev_library_id
        library_manager = get_library_manager()
        if library_id is None:
            prev_library_id = get_current_library_id_or_none()
        library_id, _ = library_manager.open_library()
        set_current_library(library_id=library_id)

        library_manager.load_libraries(
            library_id=library_id,
            library_dirs=library_dirs,
        )

        log.verbose(f"Loaded libraries: {[str(p) for p in library_dirs]}")

    yield _load

    if library_id is not None:
        library_manager = get_library_manager()
        library_manager.teardown(library_id=library_id)
        # Restore the binding that existed before _load ran (same pattern as scoped_current_library),
        # so an outer scope's current library survives. prev was captured before open_library minted
        # the new id, so this can never resurrect the torn-down library.
        if prev_library_id is not None:
            set_current_library(library_id=prev_library_id)
        else:
            clear_current_library()
        log.verbose(f"Torn down library: {library_id}")


@pytest.fixture(scope="class")
def load_empty_library() -> Generator[Callable[[], str], None, None]:
    library_id = None
    prev_library_id = None

    def _load() -> str:
        nonlocal library_id, prev_library_id
        library_manager = get_library_manager()
        if library_id is None:
            prev_library_id = get_current_library_id_or_none()
        library_id, _ = library_manager.open_library()
        set_current_library(library_id=library_id)

        log.verbose(f"Opened empty library: {library_id}")
        return library_id

    yield _load

    if library_id is not None:
        library_manager = get_library_manager()
        library_manager.teardown(library_id=library_id)
        # Restore the binding that existed before _load ran (same pattern as scoped_current_library),
        # so an outer scope's current library survives. prev was captured before open_library minted
        # the new id, so this can never resurrect the torn-down library.
        if prev_library_id is not None:
            set_current_library(library_id=prev_library_id)
        else:
            clear_current_library()
        log.verbose(f"Torn down library: {library_id}")


@pytest.fixture
def job_metadata(request: pytest.FixtureRequest) -> JobMetadata:
    """Provide a JobMetadata instance with test-specific values.

    Names the run after the test's node id, within the run id rule, for better traceability in logs.
    """
    test_id = str(request.node.nodeid)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    random_code: str = shortuuid.uuid()[:5]
    pipeline_run_id: str = run_id_for_test(node_id=test_id, suffix=random_code)

    return JobMetadata(run_metadata=RunMetadata(storage_scope="test/scope", read_scope=None, user_id="pytest", pipeline_run_id=pipeline_run_id))
