"""Reading the office template a run's host bound to the role a `PipeDocGen` step names, where IO is allowed.

The host names the file by its content hash (`pipelex.system.template_bindings`), so it is read through the method file
store, the seam every method file is read through, by `read_blob(sha256, read_scope)` under the run's read scope, and its
bytes are checked against the hash: a store serving other bytes is refused rather than trusted. Run setup reads it to
check it against each step naming the role, and the print stage reads it again to fill it, in an activity on a hosted
plane, where the store is the worker's.
"""

from mthds.method_tree.digest import sha256_hex

from pipelex.cogt.doc_gen.document_composition import BoundTemplateFile, bound_template_name
from pipelex.core.method_trees.exceptions import MethodFileUnavailableError
from pipelex.runtime_hub import get_method_file_store


async def read_bound_template(*, bound_file: BoundTemplateFile, read_scope: str | None) -> bytes:
    """The bytes of the file bound to a step's role, read through the method file store and checked against their hash.

    Raises:
        MethodFileUnavailableError: The store serves no bytes of that hash under the run's read scope, or other bytes.
    """
    data = await get_method_file_store().read_blob(sha256=bound_file.sha256, read_scope=read_scope)
    template_name = bound_template_name(role=bound_file.role)
    if data is None:
        msg = f"The method file store holds no file '{bound_file.sha256}' for this run, which the run binds as {template_name}."
        raise MethodFileUnavailableError(msg)
    if sha256_hex(data) != bound_file.sha256:
        msg = f"The bytes the method file store returned for {template_name} are not the file '{bound_file.sha256}'."
        raise MethodFileUnavailableError(msg)
    return data
