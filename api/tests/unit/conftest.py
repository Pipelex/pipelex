import subprocess
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path

import pytest
from pipelex.config import get_config
from pipelex.methods.fetching import FetchedMethodPackage, ensure_package_within_bounds
from pipelex.methods.method_ref import MethodRef
from pipelex.methods.package_locator import locate_package_in_clone
from pipelex.pipe_run.caller_webhook_delivery import CALLER_WEBHOOK_SECRET_ENV
from pipelex.pipelex import Pipelex
from pipelex.system.caller_identity import CallerIdentity
from pipelex.system.runtime import IntegrationMode
from pipelex.test_extras.required_params_sweep import assert_problems_carried_required_params, spy_on_problem_warnings
from pipelex.test_extras.shared_pytest_plugins import needs_inference_in_pipelex
from pipelex.tools.storage.in_memory_storage_provider import InMemoryStorageProvider
from pytest import FixtureRequest
from pytest_mock import MockerFixture

from pipelex_api.api_config import get_api_config
from pipelex_api.run_webhooks import COMPLETION_CALLBACK_URL_ENV
from tests.unit._constants import STUB_METHOD_COMMIT_SHA, STUB_METHOD_MANIFEST


@pytest.fixture(autouse=True)
def problems_carry_their_required_params_fixture(request: FixtureRequest, mocker: MockerFixture) -> Generator[None, None, None]:
    """Fail a test during which a problem or an item was built without a parameter its code requires.

    The sweep of every code the runner emits (`pipelex.test_extras.required_params_sweep`), the library's unit tests
    running the same one: a test that builds such a problem on purpose says so with the
    `builds_problems_without_required_params` marker and its reason.
    """
    warn_spy = spy_on_problem_warnings(mocker=mocker)
    yield
    assert_problems_carried_required_params(warn_spy=warn_spy, keywords=request.keywords)


@pytest.fixture(autouse=True)
def no_webhook_settings_fixture(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start each test with no completion target and no caller-webhook secret, whatever the shell exports.

    A test that needs either sets it itself, so a developer's environment never decides whether `/start` notifies a
    completion target or whether a request carrying `callback_urls` is refused.
    """
    monkeypatch.delenv(COMPLETION_CALLBACK_URL_ENV, raising=False)
    monkeypatch.delenv(CALLER_WEBHOOK_SECRET_ENV, raising=False)


@pytest.fixture(autouse=True, name="blob_storage")
def blob_storage_fixture(mocker: MockerFixture) -> InMemoryStorageProvider:
    """Keep each test's blob store in memory: a request's trees are recorded there, and nothing is written to disk."""
    storage = InMemoryStorageProvider()
    mocker.patch("pipelex_api.blob_store.get_storage_provider", return_value=storage)
    return storage


@pytest.fixture(autouse=True)
def reset_api_config_fixture(request: FixtureRequest):
    # Code to run before each test
    print("\n[magenta] Api setup[/magenta]")
    # The base runner is orchestrator-agnostic: with no orchestrator plugin installed and no
    # `boot_orchestrator` set, every pipeline (incl. dry-run validation) runs DIRECT in-process,
    # which is exactly what the hermetic suite needs. The former `temporal_enabled=False` knob is
    # gone — Temporal is now an external plugin, absent from this repo's deps entirely.
    pipelex_instance = Pipelex.make(
        integration_mode=IntegrationMode.PYTEST,
        needs_inference=needs_inference_in_pipelex(request),
    )
    # Drop the process-cached `[api]` config so a test that patches its env / loader cannot leak a
    # mutated config into later tests through the `@cache`d `get_api_config()` (the suite otherwise
    # relies on the packaged `direct` default — e.g. the `POST /start` override-policy 403 test).
    get_api_config.cache_clear()
    yield
    # Code to run after each test
    print("\n[magenta] Api teardown[/magenta]")
    get_api_config.cache_clear()
    pipelex_instance.teardown()


@pytest.fixture(name="sandbox_hosted_mode")
def sandbox_hosted_mode_fixture() -> Generator[None, None, None]:
    """Select a non-`direct` PipeFunc execution mode, which is what makes a deployment sandbox-hosted.

    Flipping the config rather than patching a helper makes the route's gate and pipelex's loader read
    the same answer. The token is neutral: no sandbox plugin is installed, and nothing here runs a PipeFunc.
    """
    pipe_func_config = get_config().interpreter.pipe_func
    previous = pipe_func_config.execution_mode
    pipe_func_config.execution_mode = "sandbox"
    try:
        yield
    finally:
        pipe_func_config.execution_mode = previous


def commit_stub_clone(*, clone_root: Path) -> None:
    """Make a stub clone a git repository holding its files in one commit, as a fetched clone does."""
    git_identity = ["-c", "user.name=stub", "-c", "user.email=stub@example.com", "-c", "commit.gpgsign=false"]
    for args in (["init", "--quiet"], ["add", "--all"], [*git_identity, "commit", "--quiet", "--allow-empty", "-m", "stub"]):
        subprocess.run(["git", "-C", str(clone_root), *args], check=True, capture_output=True)  # noqa: S603, S607


class _StubCloneCache:
    """A method clone cache whose network fetch is replaced by a local directory tree.

    Only the fetch is stubbed: package location by manifest identity and the bounds check run
    for real against the stub clone, so route tests exercise the true not-found / ambiguity
    behavior (and their status mapping) without touching the network.
    """

    def __init__(self, *, clone_root: Path, commit_sha: str) -> None:
        self._clone_root = clone_root
        self._commit_sha = commit_sha
        self.caller_identities: list[CallerIdentity | None] = []

    @contextmanager
    def pinned_package(
        self,
        *,
        ref: MethodRef,
        clone_url: str | None = None,  # noqa: ARG002
        caller_identity: CallerIdentity | None = None,
    ) -> Generator[FetchedMethodPackage, None, None]:
        self.caller_identities.append(caller_identity)
        located = locate_package_in_clone(clone_root=self._clone_root, requested_address=ref.address)
        ensure_package_within_bounds(package_dir=located.package_dir, package_address=located.full_address)
        yield FetchedMethodPackage(
            ref=ref,
            full_address=located.full_address,
            commit_sha=self._commit_sha,
            clone_dir=self._clone_root,
            package_dir=located.package_dir,
            manifest=located.manifest,
        )


@pytest.fixture
def install_method_package(mocker: MockerFixture, tmp_path: Path) -> Callable[..., Path]:
    """Factory fixture: present a fake fetched method package to the `method_ref` routes.

    Writes the given `{relative_path: text}` files (plus `STUB_METHOD_MANIFEST` as
    `METHODS.toml`, overridable) into a stub clone in the library-repo layout
    (`methods/documents/`), and patches `pipelex_api.method_source.get_method_clone_cache` to serve
    it. Returns the package directory.
    """

    def _install(*, files: dict[str, str], manifest_toml: str = STUB_METHOD_MANIFEST, commit_sha: str = STUB_METHOD_COMMIT_SHA) -> Path:
        clone_root = tmp_path / "stub-clone"
        package_dir = clone_root / "methods" / "documents"
        package_dir.mkdir(parents=True, exist_ok=True)
        (package_dir / "METHODS.toml").write_text(manifest_toml, encoding="utf-8")
        for relative_path, content in files.items():
            target = package_dir / relative_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        # The runner reads a fetched package from its commit's git objects, so the stub clone is a repository with
        # its files committed, as a real clone is.
        commit_stub_clone(clone_root=clone_root)
        stub = _StubCloneCache(clone_root=clone_root, commit_sha=commit_sha)
        mocker.patch("pipelex_api.method_source.get_method_clone_cache", return_value=stub)
        return package_dir

    return _install
