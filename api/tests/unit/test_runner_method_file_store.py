"""The runner's method file store: this process's trees first, then, for a scoped read of a blob they do not hold, the scope's blobs."""

import pytest
from pipelex.core.method_trees.method_file_store import LOCAL_METHOD_FILES, MethodFileStoreProtocol
from pipelex.runtime_hub import get_method_file_store, get_runtime_hub
from pipelex.system.storage_scope import SINGLE_TENANT_USER_ID
from pytest_mock import MockerFixture
from typing_extensions import override

from pipelex_api.blob_store import RunnerBlobStore
from pipelex_api.runner_method_file_store import RunnerMethodFileStore, install_runner_method_file_store

_LOCAL_SHA = "a" * 64
_SCOPED_SHA = "b" * 64
_SCOPE = "org_acme"


class _FakeLocalStore(MethodFileStoreProtocol):
    """This process's trees, holding one blob and one listing."""

    @override
    async def read_tree_listing(self, *, tree_digest: str, read_scope: str | None) -> bytes | None:
        return b"listing" if tree_digest == "sha256:tree" else None

    @override
    async def read_blob(self, *, sha256: str, read_scope: str | None) -> bytes | None:
        return b"local" if sha256 == _LOCAL_SHA else None


class _FakeScopeBlobs:
    """The blob store of one scope, holding one blob, and remembering the scopes it was made for."""

    def __init__(self) -> None:
        self.scopes: list[str] = []

    def make_for_scope(self, *, scope: str) -> "_FakeScopeBlobs":
        self.scopes.append(scope)
        return self

    async def read_blob(self, *, sha256: str) -> bytes | None:
        return b"scoped" if sha256 == _SCOPED_SHA else None


@pytest.mark.asyncio(loop_scope="class")
class TestRunnerMethodFileStore:
    @pytest.mark.parametrize(
        ("sha256", "read_scope", "expected", "expected_scopes"),
        [
            pytest.param(_LOCAL_SHA, _SCOPE, b"local", [], id="held-locally"),
            pytest.param(_SCOPED_SHA, _SCOPE, b"scoped", [_SCOPE], id="in-the-scope"),
            pytest.param(_SCOPED_SHA, None, b"scoped", [SINGLE_TENANT_USER_ID], id="no-scope-reads-the-single-tenant-blobs"),
            pytest.param("c" * 64, _SCOPE, None, [_SCOPE], id="held-nowhere"),
        ],
    )
    async def test_a_blob_is_read_locally_then_from_the_runs_scope(
        self, mocker: MockerFixture, sha256: str, read_scope: str | None, expected: bytes | None, expected_scopes: list[str]
    ) -> None:
        scope_blobs = _FakeScopeBlobs()
        mocker.patch.object(RunnerBlobStore, "make_for_scope", side_effect=scope_blobs.make_for_scope)
        store = RunnerMethodFileStore(local_store=_FakeLocalStore())

        assert await store.read_blob(sha256=sha256, read_scope=read_scope) == expected
        assert scope_blobs.scopes == expected_scopes

    async def test_a_tree_listing_is_never_read_from_the_scope(self, mocker: MockerFixture) -> None:
        make_for_scope = mocker.patch.object(RunnerBlobStore, "make_for_scope")
        store = RunnerMethodFileStore(local_store=_FakeLocalStore())

        assert await store.read_tree_listing(tree_digest="sha256:tree", read_scope=_SCOPE) == b"listing"
        assert await store.read_tree_listing(tree_digest="sha256:other", read_scope=_SCOPE) is None
        make_for_scope.assert_not_called()

    async def test_installing_keeps_a_store_a_plugin_claimed(self, mocker: MockerFixture) -> None:
        set_store = mocker.patch.object(get_runtime_hub(), "set_method_file_store")
        claimed = _FakeLocalStore()
        mocker.patch("pipelex_api.runner_method_file_store.get_method_file_store", return_value=claimed)

        install_runner_method_file_store()

        set_store.assert_not_called()

    async def test_installing_replaces_the_local_store(self, mocker: MockerFixture) -> None:
        assert get_method_file_store() is LOCAL_METHOD_FILES
        set_store = mocker.patch.object(get_runtime_hub(), "set_method_file_store")

        install_runner_method_file_store()

        (call,) = set_store.call_args_list
        assert isinstance(call.kwargs["method_file_store"], RunnerMethodFileStore)
