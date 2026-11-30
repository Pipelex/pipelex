"""The runner's method file store: the trees this process's libraries hold, and, for a scoped run, the blobs of its scope.

A run reads a method file through the method file store the runtime hub holds (`pipelex.core.method_trees.method_file_store`).
Unclaimed, that is `LOCAL_METHOD_FILES`, the trees this process's own libraries listed, which serves every file of a method
this runner loaded. A run may also read a file no method of this process holds: the office template its host binds to a
`PipeDocGen` step's template role (`pipelex.system.template_bindings`), named by its hash, which the host puts among the
blobs of the run's read scope, the blob store this runner keeps per caller (`pipelex_api.blob_store`), as the hosted
plane's platform and runner fill the organization's. Run setup reads it there to check it against the step, before any
step starts, and so does the print of a run this runner executes in its own process.

So a blob this process's libraries do not hold is read, for a run with a read scope, from that scope's blob store. A
tree's listing is never read there: a run's trees are the ones its library listed here, and an orchestrator copies them
to the store its workers read before it hands them a job. A run with no read scope, which only a deployment that
identifies no caller starts, reads the blobs of the single-tenant id, where that deployment's `/v1/blobs/missing` keeps
them. Every reader checks the bytes against the hash it asked for, so a store serving other bytes is refused.

The store is installed when the server boots, unless a plugin claimed the hub's slot, whose store then stands.
"""

from pipelex.core.method_trees.method_file_store import LOCAL_METHOD_FILES, MethodFileStoreProtocol
from pipelex.runtime_hub import get_method_file_store, get_runtime_hub
from pipelex.system.storage_scope import SINGLE_TENANT_USER_ID
from typing_extensions import override

from pipelex_api.blob_store import RunnerBlobStore


class RunnerMethodFileStore(MethodFileStoreProtocol):
    """This process's trees, and, for a scoped read of a blob they do not hold, the blob store of the run's read scope."""

    def __init__(self, *, local_store: MethodFileStoreProtocol = LOCAL_METHOD_FILES) -> None:
        self._local_store = local_store

    @override
    async def read_tree_listing(self, *, tree_digest: str, read_scope: str | None) -> bytes | None:
        return await self._local_store.read_tree_listing(tree_digest=tree_digest, read_scope=read_scope)

    @override
    async def read_blob(self, *, sha256: str, read_scope: str | None) -> bytes | None:
        held = await self._local_store.read_blob(sha256=sha256, read_scope=read_scope)
        if held is not None:
            return held
        # A run reads unscoped only on a deployment that identifies no caller, whose blobs `/v1/blobs/missing` keeps
        # under the single-tenant id (`resolve_blob_scope`), so that is where its bound files are.
        return await RunnerBlobStore.make_for_scope(scope=read_scope or SINGLE_TENANT_USER_ID).read_blob(sha256=sha256)


def install_runner_method_file_store() -> None:
    """Make the runner's store the hub's, unless a plugin claimed the slot at boot, whose store stands."""
    if get_method_file_store() is not LOCAL_METHOD_FILES:
        return
    get_runtime_hub().set_method_file_store(method_file_store=RunnerMethodFileStore())
