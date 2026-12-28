"""The check of the files an operator produced against its output's file formats (spec: mthds-format.md, "File Formats").

An output whose concept, or whose structure's fields, state file formats takes only files in them. Each file the operator
produced is judged on its first bytes (`pipelex.kernel.file_format_judgment`): a file in none of the formats, of a type
still unknown, or whose read failed fails the step as `pipe.output_invalid`. A file an http(s) URL names is judged too:
nothing else would read it before it leaves the step, so its head is fetched, through the guarded fetch every address
goes through, and judged on the `Content-Type` it answers with, else its bytes; an address that cannot be fetched fails
the step as a file whose read failed, never passed on its declared type alone. A dry run's produced files are mocks and
are never checked (`PipeOperator._dry_run_pipe`), the one path on which a produced file is not verified.
"""

from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.core.concepts.file_format_sites import FileFormatSites
from pipelex.core.stuffs.file_content import iter_file_contents
from pipelex.core.stuffs.repeated_values import ensure_repeats_within_limits
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.kernel.file_format_judgment import JudgedFile, find_files_outside_their_formats
from pipelex.pipe_operators.exceptions import PipeOutputFileFormatError
from pipelex.system.job_metadata import JobMetadata


async def ensure_produced_files_in_formats(
    *,
    pipe_code: str,
    output_concept_ref: str,
    sites: FileFormatSites,
    content: StuffContent,
    job_metadata: JobMetadata,
    cogt_run_params: CogtRunParams,
) -> None:
    """Refuse an output holding a file in none of the formats its site's `file_formats` list, as `pipe.output_invalid`.

    Args:
        pipe_code: The operator that produced the output.
        output_concept_ref: The concept of the produced value, which the refusal names.
        sites: The file-format sites of the produced value: its concept's effective formats and file fields.
        content: What the operator produced.
        job_metadata: The step's metadata, whose run's read scope the leaf authorizes each read against.
        cogt_run_params: The run's execution mode.

    Raises:
        RepeatedValuesOverLimitError: Writing the output out would repeat more of its shared parts than the limits allow.
        UriReadRefusedError: A produced file's URL is a storage key outside the run's read scope, or a local path, on a
            scoped run, refused before anything is read.
        SsrfBlockedError: A produced file's address, or one of its redirects, is not a globally routable destination.
        PipeOutputFileFormatError: A produced file is in none of its site's formats, is of unknown type, or could not be
            read, naming every such file's path.
    """
    if sites.is_empty:
        return
    # Before the walk below, which meets a shared part again at every place that holds it.
    ensure_repeats_within_limits(value=content, slot=f"the output of the pipe '{pipe_code}'")
    judged_files: list[JudgedFile] = []
    # A file held in several places of one site meets the same verdict there, so it is judged once.
    judged_sites: set[tuple[int, str]] = set()
    for path, file_content in iter_file_contents(value=content, path=()):
        site = sites.site_at(path=path)
        if site.formats is not None and (id(file_content), site.mime_type_path) not in judged_sites:
            judged_sites.add((id(file_content), site.mime_type_path))
            judged_files.append(
                JudgedFile(
                    content=file_content,
                    formats=site.formats,
                    mime_type_path=site.mime_type_path,
                    position=f"the produced file '{site.mime_type_path}'",
                )
            )
    verdicts = await find_files_outside_their_formats(
        judged_files=judged_files, job_metadata=job_metadata, cogt_run_params=cogt_run_params, is_reading_addresses=True
    )
    if not verdicts:
        return
    found = "; ".join(verdict.found for verdict in verdicts)
    msg = f"Pipe '{pipe_code}' produced a file in none of the formats its output '{output_concept_ref}' takes: {found}"
    raise PipeOutputFileFormatError(
        msg, pipe_code=pipe_code, output_concept=output_concept_ref, fields=[verdict.judged_file.mime_type_path for verdict in verdicts]
    )
