"""The checks a running pipe holds the files it receives to: its input slots' file formats (spec: mthds-format.md,
"File Formats").

The run's setup judges every file it reads against its entry slot and against the slot of every step certain to run that
receives it (`pipelex.pipeline.input_normalizer`). Two cases are left to the steps, and judged on the same precedence
(`deciding_media_type`), so a file's verdict never depends on when it is judged:

- **A file given by an http(s) address** is not fetched at setup. A pipe running live writes down what its slots hold such
  files to (`make_fetched_input_constraints`), puts it in force for its run (`checking_fetched_files`) and hands it down
  in the job's metadata. When the runtime fetches the file below it, for the table reader, an extractor, a converter or a
  prompt inlining it, the response is judged against the slots of that pipe and of every pipe enclosing it, on its
  `Content-Type`, else its first bytes, before anything parses it. A process that fetches for a pipe running in another
  puts the constraints of the metadata it received in force with the same call, so one judgment (`judge_fetched_file_on`)
  serves both. An address handed to a model provider unread is never fetched by the runtime, so it is never judged.
- **A file a step receives on a slot the setup did not judge**, the slot of a step reached through a condition, or one
  narrower than what produced its value, is judged when that step runs, on its first bytes
  (`pipelex.kernel.file_format_judgment`), by `PipeReadingStoredInputs`.

A refusal of a file the caller gave is `input.invalid`, naming the step's input and the dotted path to the file's
`mime_type`. A file an earlier step produced is not the caller's to change: its refusal is the method's,
`pipe.output_invalid`, naming the receiving step and the same path. Which files are the caller's is what the run's setup
recorded (`pipelex.system.entry_file_reads`).
"""

from contextlib import AbstractContextManager
from typing import NamedTuple

from pipelex.core.concepts.file_format_sites import FileFormatSite, deciding_media_type, input_file_format_sites
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.file_content import FileContent, file_name_of, iter_file_contents
from pipelex.language.file_formats import media_type_is_in_formats
from pipelex.pipeline.exceptions import PipelineInputFileFormatError, PipeReceivedFileFormatError
from pipelex.system.entry_file_reads import EntryFileReads, entry_file_url_digest
from pipelex.system.fetched_file_constraints import FetchedFileConstraint, FetchedFileConstraints
from pipelex.tools.misc.fetched_file_checks import judging_fetched_files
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


def make_fetched_input_constraints(
    *, pipe_code: str, input_specs: InputStuffSpecs, working_memory: WorkingMemory, entry_file_reads: EntryFileReads
) -> FetchedFileConstraints:
    """What the http(s) files the pipe's slots receive are held to when they are fetched, in slot order; empty with none.

    One constraint per file, slot and site with formats, a file a slot holds twice at one site counting once. A file is
    the caller's when the run's setup recorded its address as one the caller gave, the method's otherwise.
    """
    constraints = [
        FetchedFileConstraint(
            url_digest=entry_file_url_digest(url=received_file.content.url),
            pipe_code=pipe_code,
            slot_name=received_file.slot_name,
            mime_type_path=received_file.site.mime_type_path,
            formats=tuple(received_file.formats),
            declared_mime_type=received_file.content.mime_type,
            file_name=file_name_of(content=received_file.content),
            is_recording=isinstance(received_file.content, AudioContent),
            concept_ref=received_file.concept_ref,
            is_callers=entry_file_reads.is_callers(url=received_file.content.url),
        )
        for received_file in received_files(input_specs=input_specs, working_memory=working_memory)
        if is_http_file(content=received_file.content)
    ]
    return tuple(dict.fromkeys(constraints))


def checking_fetched_files(*, constraints: FetchedFileConstraints) -> AbstractContextManager[None]:
    """Hold every fetch the block makes to `constraints`, beside those already in force.

    A pipe calls it around its run. A host calls it in the process that fetches, around the whole call and with the
    constraints of the job's metadata the call carries (`JobMetadata.fetched_file_constraints`); a constraint already in
    force is not judged twice.

    Raises:
        PipelineInputFileFormatError: A file the caller gave, fetched in the block, is in none of a receiving slot's formats.
        PipeReceivedFileFormatError: A file an earlier step produced, fetched in the block, is in none of them.
    """
    return judging_fetched_files(constraints=constraints, judge=judge_fetched_file_on)


def judge_fetched_file_on(*, constraint: FetchedFileConstraint, head: bytes, media_type: str | None) -> None:
    """Judge a fetched file against the formats of one slot site that receives it.

    It is judged on the response's `Content-Type` when usable, else what its first bytes identify, else the value's
    declaration, else its name (`deciding_media_type`).

    Raises:
        PipelineInputFileFormatError: The file, which the caller gave, is in none of the site's formats.
        PipeReceivedFileFormatError: The file, which an earlier step produced, is in none of them.
    """
    deciding = deciding_media_type(
        is_recording=constraint.is_recording,
        head=head,
        read_media_type=media_type,
        declared_mime_type=constraint.declared_mime_type,
        file_name=constraint.file_name,
    )
    if media_type_is_in_formats(media_type=deciding, formats=constraint.formats):
        return
    raise refused_received_file(
        pipe_code=constraint.pipe_code,
        slot_name=constraint.slot_name,
        mime_type_path=constraint.mime_type_path,
        concept_ref=constraint.concept_ref,
        found=f"{constraint.mime_type_path}: {deciding or 'unknown type'} (takes {', '.join(constraint.formats)})",
        is_callers=constraint.is_callers,
    )


def refused_received_file(
    *, pipe_code: str, slot_name: str, mime_type_path: str, concept_ref: str, found: str, is_callers: bool
) -> PipelineInputFileFormatError | PipeReceivedFileFormatError:
    """The refusal of a file a step's slot receives in none of its formats, `found` saying what it is:
    `mime_type: image/png (takes pdf)`.

    `input.invalid` for a file the caller gave, which a different input fixes; `pipe.output_invalid` for a file an earlier
    step produced, which only the method can fix.
    """
    if is_callers:
        msg = f"Input '{slot_name}' of pipe '{pipe_code}' holds a file in none of the formats its slot takes: {found}"
        return PipelineInputFileFormatError(msg, input_name=slot_name, field=mime_type_path)
    msg = (
        f"Input '{slot_name}' of pipe '{pipe_code}' receives a file an earlier step produced as '{concept_ref}', "
        f"in none of the formats its slot takes: {found}. The method's steps disagree on the file's format."
    )
    return PipeReceivedFileFormatError(msg, pipe_code=pipe_code, output_concept=concept_ref, fields=[mime_type_path])
