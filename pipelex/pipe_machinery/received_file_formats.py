"""The checks a running pipe holds the files it receives to: its input slots' file formats (spec: mthds-format.md,
"File Formats").

The run's setup judges every file it reads against its entry slot and against the slot of every step certain to run that
receives it (`pipelex.pipeline.input_normalizer`). Two cases are left to the steps, and judged on the same precedence
(`deciding_media_type`), so a file's verdict never depends on when it is judged:

- **A file given by an http(s) address** is not fetched at setup. A pipe running live puts a check in force for its run
  (`make_fetched_input_check`), and when the runtime fetches the file below it, for the table reader, an extractor, a
  converter or a prompt inlining it, the response is judged against the slots of that pipe and of every pipe enclosing
  it, on its `Content-Type`, else its first bytes, before anything parses it. An address handed to a model provider
  unread is never fetched by the runtime, so it is never judged.
- **A file a step receives on a slot the setup did not judge**, the slot of a step reached through a condition, or one
  narrower than what produced its value, is judged when that step runs, on its first bytes
  (`pipelex.kernel.file_format_judgment`), by `PipeReadingStoredInputs`.

A refusal of a file the caller gave is `input.invalid`, naming the step's input and the dotted path to the file's
`mime_type`. A file an earlier step produced is not the caller's to change: its refusal is the method's,
`pipe.output_invalid`, naming the receiving step and the same path. Which files are the caller's is what the run's setup
recorded (`pipelex.system.entry_file_reads`).
"""

from typing import NamedTuple

from pipelex.core.concepts.file_format_sites import FileFormatSite, deciding_media_type, input_file_format_sites
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.stuffs.file_content import FileContent, file_name_of, iter_file_contents
from pipelex.language.file_formats import media_type_is_in_formats
from pipelex.pipeline.exceptions import PipelineInputFileFormatError, PipeReceivedFileFormatError
from pipelex.system.entry_file_reads import EntryFileReads
from pipelex.tools.misc.fetched_file_checks import FetchedFileCheck
from pipelex.tools.uri.data_url_exceptions import DataUrlError
from pipelex.tools.uri.resolved_uri import ResolvedHttpUrl
from pipelex.tools.uri.uri_resolver import resolve_uri


class ReceivedFile(NamedTuple):
    """A file an input slot of a pipe receives, at a site with formats."""

    slot_name: str
    content: FileContent
    site: FileFormatSite
    formats: list[str]
    concept_ref: str
    """The concept of the value the slot receives, which a refusal of a file a step produced names."""


def received_files(*, input_specs: InputStuffSpecs, working_memory: WorkingMemory) -> list[ReceivedFile]:
    """Every file the pipe's input slots hold at a site with formats, in slot order."""
    found: list[ReceivedFile] = []
    for slot_name, sites in input_file_format_sites(input_specs=input_specs).items():
        stuff = working_memory.get_optional_stuff(slot_name)
        if stuff is None:
            continue
        for path, file_content in iter_file_contents(value=stuff.content, path=()):
            site = sites.site_at(path=path)
            if site.formats is not None:
                found.append(
                    ReceivedFile(slot_name=slot_name, content=file_content, site=site, formats=site.formats, concept_ref=stuff.concept.concept_ref)
                )
    return found


def is_http_file(*, content: FileContent) -> bool:
    """Whether the file is given by an http(s) address, which the runtime reads only when a step fetches it."""
    try:
        return isinstance(resolve_uri(content.url), ResolvedHttpUrl)
    except DataUrlError:
        return False


def make_fetched_input_check(
    *, pipe_code: str, input_specs: InputStuffSpecs, working_memory: WorkingMemory, entry_file_reads: EntryFileReads
) -> FetchedFileCheck | None:
    """The check of the http(s) files the pipe's slots receive, for the fetches made while it runs; `None` when it has none.

    The check judges a fetched response against the formats of every slot site holding its URL, on the response's
    `Content-Type` when usable, else what its first bytes identify, else the value's declaration, else its name. A
    refusal is the caller's when the run's setup recorded the address as one the caller gave, the method's otherwise.
    """
    http_files: dict[str, list[ReceivedFile]] = {}
    for received_file in received_files(input_specs=input_specs, working_memory=working_memory):
        if is_http_file(content=received_file.content):
            http_files.setdefault(received_file.content.url, []).append(received_file)
    if not http_files:
        return None

    def check(url: str, head: bytes, media_type: str | None) -> None:  # kw-only: ignore (called positionally by the fetch)
        for received_file in http_files.get(url, ()):
            deciding = deciding_media_type(
                content=received_file.content,
                head=head,
                read_media_type=media_type,
                declared_mime_type=received_file.content.mime_type,
                file_name=file_name_of(content=received_file.content),
            )
            if media_type_is_in_formats(media_type=deciding, formats=received_file.formats):
                continue
            found = f"{received_file.site.mime_type_path}: {deciding or 'unknown type'} (takes {', '.join(received_file.formats)})"
            raise refused_received_file(
                pipe_code=pipe_code, received_file=received_file, found=found, is_callers=entry_file_reads.is_callers(url=url)
            )

    return check


def refused_received_file(
    *, pipe_code: str, received_file: ReceivedFile, found: str, is_callers: bool
) -> PipelineInputFileFormatError | PipeReceivedFileFormatError:
    """The refusal of a file a step's slot receives in none of its formats, `found` saying what it is:
    `mime_type: image/png (takes pdf)`.

    `input.invalid` for a file the caller gave, which a different input fixes; `pipe.output_invalid` for a file an earlier
    step produced, which only the method can fix.
    """
    if is_callers:
        msg = f"Input '{received_file.slot_name}' of pipe '{pipe_code}' holds a file in none of the formats its slot takes: {found}"
        return PipelineInputFileFormatError(msg, input_name=received_file.slot_name, field=received_file.site.mime_type_path)
    msg = (
        f"Input '{received_file.slot_name}' of pipe '{pipe_code}' receives a file an earlier step produced as '{received_file.concept_ref}', "
        f"in none of the formats its slot takes: {found}. The method's steps disagree on the file's format."
    )
    return PipeReceivedFileFormatError(msg, pipe_code=pipe_code, output_concept=received_file.concept_ref, fields=[received_file.site.mime_type_path])
