"""The worker's setup of a run handed over as a `PipeRunOrder`: the only place its method is loaded.

A fire-and-forget start loads nothing (`pipelex.pipeline.pipe_run_order`). The orchestrator's worker receives the order
and its own copy of the method, and calls `ordered_run_setup` in the first step of the run, which does what the start
did in the request until it only dispatched:

1. **Judges a written tree's `requirements.txt`** before anything loads, as `/execute` and `/validate` do, naming no
   path on this host (`ensure_served_method_requirements_met`): the tree is the caller's, written out on the worker.
2. **Validates the method when no stamp vouches for it.** An order whose `validated_runtime_version` is the version of
   the runtime running here names a method its host's validation stamp records as valid for this runtime: it is not
   validated again, and its only load is the one the run needs. Any other order, an unstamped method or one stamped by
   another runtime, is validated first, load and dry run, as `/validate` judges it (`validate_bundles_in_process`), under
   the run's own maximum declared item count and `/validate`'s budgets and deadline, and an invalid method is refused
   with the `ValidateBundleError` its validation gives, before anything of the run is registered.
3. **Selects the entry pipe** of a method tree when the caller named none, by the MTHDS protocol's rule, naming the
   method as its host named it, the request's or the package's address, and never by its folder on the worker.
4. **Sets the run up** (`pipeline_run_setup`): loads the method, its `requirements.txt` judged as the load judges it,
   resolves the pipe, shapes the raw inputs, opens the tracer and builds the `PipeJob`.

A method the worker cannot load fails as a run with the typed error the start answered when it loaded the method itself:
the method is the caller's own (`library_dirs_are_callers`), so a refusal is the `ValidateBundleError` verdict, coded
`method.invalid`, with its located items.

The setup is held for the body of the context manager, where the worker hands the job on (serialized for its workflow,
or run), then released on every exit (`release_run_setup`): its tracer, its entry in this process's run registry and its
library.
"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from importlib import metadata
from pathlib import Path

from pipelex.config import get_config
from pipelex.interpreter_hub import get_current_library_id_or_none
from pipelex.libraries.method_load_threads import run_method_load
from pipelex.libraries.method_requirements import ensure_served_method_requirements_met
from pipelex.libraries.method_tree_listing import MethodTreeListing
from pipelex.pipe_run.pipe_job import PipeJob
from pipelex.pipeline.method_entry import REQUEST_METHOD_LABEL, select_method_entry
from pipelex.pipeline.pipe_run_order import OrderedMethod, PipeRunOrder
from pipelex.pipeline.pipeline_run_setup import pipeline_run_setup, release_run_setup
from pipelex.pipeline.validate_bundle_translation import translate_to_validate_bundle_error
from pipelex.pipeline.validate_in_process import validate_bundles_in_process
from pipelex.system.caller_identity import CallerIdentity, scoped_caller_identity
from pipelex.system.configuration.configs import PipelineExecutionConfig


def running_runtime_version() -> str:
    """The version of the Pipelex runtime running in this process, which a validation stamp is compared with."""
    return metadata.version("pipelex")


def ordered_method_label(*, order: PipeRunOrder) -> str:
    """How the entry rule's messages name an ordered run's method: its package's quoted address, else as sent in the request."""
    if order.method_address is not None:
        return f"'{order.method_address}'"
    return REQUEST_METHOD_LABEL


def _select_tree_entry_pipe(*, method_dir: Path, tree_listing: MethodTreeListing, method_label: str) -> str:
    """The pipe a run of the method tree written at `method_dir` starts at, the caller having named none.

    Blocking work, run in the method-load pool: it lists the tree through the listing the run's load takes it from and
    reads every bundle's declarations.

    Raises:
        ValidateBundleError: The tree is refused, or a bundle's declarations cannot be read, as the invalid verdict.
        MethodEntryError: The method has no single pipe to start at, or its manifest cannot be read.
    """
    with translate_to_validate_bundle_error():
        tree = tree_listing.method_tree(handed_over=method_dir)
        return select_method_entry(tree=tree, method_label=method_label).pipe_ref


async def validate_ordered_method(*, order: PipeRunOrder, method: OrderedMethod, tree_listing: MethodTreeListing) -> None:
    """Validate an ordered run's method, load and dry run, as `/validate` judges it, attributed to the run's caller.

    The validation is `/validate`'s own (`validate_bundles_in_process`), so it is held to the same limits: the run's own
    maximum declared item count, the one budget of mock items and mock text for the whole pass, and the deadline on its
    dry runs. Its library is torn down and the caller's current library restored once the verdict is in: only the
    verdict matters here, and the run loads the method into a library of its own.

    Raises:
        ValidateBundleError: The method is invalid: the verdict, with its located items.
    """
    caller_identity = CallerIdentity.make_from_host(user_id=order.user_id, extras=order.extras)
    if method.method_dir is not None:
        await validate_bundles_in_process(
            method_dir=method.method_dir,
            methods_dirs=method.methods_dirs,
            caller_identity=caller_identity,
            tree_listing=tree_listing,
            request_id=order.request_id,
            max_declared_item_count=order.max_declared_item_count,
            read_scope=order.read_scope,
            log_context="ordered-run",
        )
    else:
        await validate_bundles_in_process(
            mthds_contents=method.mthds_contents,
            submitted_files=method.submitted_files,
            caller_identity=caller_identity,
            tree_listing=tree_listing,
            request_id=order.request_id,
            max_declared_item_count=order.max_declared_item_count,
            read_scope=order.read_scope,
            log_context="ordered-run",
        )


@asynccontextmanager
async def ordered_run_setup(
    *,
    order: PipeRunOrder,
    method: OrderedMethod,
    execution_config: PipelineExecutionConfig | None = None,
) -> AsyncGenerator[PipeJob, None]:
    """Set up the run `order` names, from the method `method` locates in this process, and hold it for the body.

    Args:
        order: The run as its host handed it over.
        method: The worker's own copy of the method: the tree it wrote out and holds as written, with its methods
            directories, or the content strings and the files submitted beside them.
        execution_config: The run's graph and usage settings, the deployment's when None.

    Yields:
        The run's `PipeJob`, valid while the body runs: its library, its tracer and its registry entry are released
        when the body exits, however it exits.

    Raises:
        ValidateBundleError: The method is invalid, by its requirements, by its validation when no stamp vouches for it,
            or by its load.
        MethodEntryError: The caller named no pipe and the method has no single pipe to start at.
        PipelexError: Any refusal of the run's setup, such as inputs that do not shape, with its own code.
    """
    # One listing for the run: the validation, the entry's selection and the load read each tree once.
    tree_listing = MethodTreeListing()
    # Closed before the body runs: the run's setup opens the caller's scope again for itself.
    with scoped_caller_identity(caller_identity=CallerIdentity.make_from_host(user_id=order.user_id, extras=order.extras)):
        if method.method_dir is not None:
            # In the method-load pool: the check lists and hashes the tree, which the listing keeps for the load.
            with translate_to_validate_bundle_error():
                await run_method_load(ensure_served_method_requirements_met, library_dirs=[method.method_dir], tree_listing=tree_listing)
        if not order.is_validated_for(runtime_version=running_runtime_version()):
            await validate_ordered_method(order=order, method=method, tree_listing=tree_listing)

        pipe_code = order.pipe_code
        if pipe_code is None and method.method_dir is not None:
            pipe_code = await run_method_load(
                _select_tree_entry_pipe, method_dir=method.method_dir, tree_listing=tree_listing, method_label=ordered_method_label(order=order)
            )

    prev_library_id = get_current_library_id_or_none()
    pipe_job, _pipeline_run_id, library_id = await pipeline_run_setup(
        execution_config=execution_config or get_config().interpreter.pipeline_execution,
        library_dirs=[str(method.method_dir)] if method.method_dir is not None else None,
        # A method tree a host wrote out for a request is the caller's own: a refusal while loading it is the caller's verdict.
        library_dirs_are_callers=method.method_dir is not None,
        methods_dirs=method.methods_dirs,
        mthds_contents=method.mthds_contents,
        submitted_files=method.submitted_files,
        pipe_code=pipe_code,
        inputs=order.inputs,
        output_name=order.output_name,
        output_multiplicity=order.output_multiplicity,
        dynamic_output_concept_ref=order.dynamic_output_concept_ref,
        pipe_run_mode=order.pipe_run_mode,
        user_id=order.user_id,
        storage_scope=order.storage_scope,
        read_scope=order.read_scope,
        extras=order.extras,
        method_id=order.method_id,
        method_address=order.method_address,
        capture_pipe_codes=order.capture_pipe_codes,
        max_declared_item_count=order.max_declared_item_count,
        max_loop_turns=order.max_loop_turns,
        template_bindings=order.template_bindings,
        pipeline_run_id=order.pipeline_run_id,
        request_id=order.request_id,
        tree_listing=tree_listing,
    )
    try:
        yield pipe_job
    finally:
        release_run_setup(pipe_job=pipe_job, library_id=library_id, prev_library_id=prev_library_id)
