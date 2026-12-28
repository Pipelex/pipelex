from pipelex.cogt.content_generation.assignment_models import ExtractAssignment
from pipelex.cogt.content_generation.dry_mock import dry_extract_page_contents
from pipelex.cogt.content_generation.generated_content_factory import GeneratedContentFactory
from pipelex.cogt.content_generation.read_authorization import authorize_assignment_reads
from pipelex.cogt.extract.extract_job_factory import ExtractJobFactory
from pipelex.cogt.extract.extract_output import ExtractOutput
from pipelex.core.pipes.declared_item_count import dry_leaf_limits
from pipelex.core.stuffs.page_content import PageContent
from pipelex.runtime_hub import get_extract_worker
from pipelex.system.caller_identity import CallerIdentity, scoped_caller_identity


async def extract_gen_pages(extract_assignment: ExtractAssignment) -> ExtractOutput:
    authorize_assignment_reads(job_metadata=extract_assignment.job_metadata, uri_references=extract_assignment.referenced_uris())
    extract_worker = get_extract_worker(extract_handle=extract_assignment.extract_handle)
    extract_job = ExtractJobFactory.make_extract_job(
        extract_input=extract_assignment.extract_input,
        extract_job_params=extract_assignment.extract_job_params,
        extract_job_config=extract_assignment.extract_job_config,
        job_metadata=extract_assignment.job_metadata,
    )
    return await extract_worker.extract_pages(extract_job=extract_job)


async def extract_gen_pages_and_store(
    extract_assignment: ExtractAssignment,
    *,
    generated_content_factory: GeneratedContentFactory,
) -> list[PageContent]:
    """Extract pages and store extracted images, returning PageContent with URLs (no raw binary data).

    The DRY branch sits at the ``*_and_store`` layer, above the raw provider leaf, so a dry run
    performs no storage IO — see the ``dry_mock`` module docstring (eng review D10). Do not
    "unify" it downward into the raw leaf. The read scope is authorized above that branch, so a dry
    run refuses what a live one would; the raw leaf authorizes again, for a caller that reaches it directly.
    """
    authorize_assignment_reads(job_metadata=extract_assignment.job_metadata, uri_references=extract_assignment.referenced_uris())
    if extract_assignment.cogt_run_params.run_mode.is_dry:
        # A worker's activity runs this leaf with no scope open: its run's limits come from its job's metadata.
        with dry_leaf_limits(run_max_declared_item_count=extract_assignment.job_metadata.run_metadata.max_declared_item_count):
            return dry_extract_page_contents(extract_assignment)
    # A worker's activity runs this leaf with no caller current: the work policy is asked for the run's.
    with scoped_caller_identity(caller_identity=CallerIdentity.make_from_run_metadata(run_metadata=extract_assignment.job_metadata.run_metadata)):
        extract_output = await extract_gen_pages(extract_assignment)
        return await generated_content_factory.make_page_contents(
            storage_scope=extract_assignment.job_metadata.run_metadata.storage_scope,
            extract_output=extract_output,
        )
