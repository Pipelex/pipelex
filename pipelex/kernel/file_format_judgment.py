"""The judgment of files against the file formats of the sites holding them, on their first bytes (spec: mthds-format.md,
"File Formats").

Two checks share it: a step's produced files against its output's formats (`pipelex.pipe_operators.produced_file_formats`),
and a step's received files against its input slots' formats when it runs (`PipeReadingStoredInputs`). Each file is read,
its first bytes only, and judged on the type that read decides (`deciding_media_type`): a data URL's header; else what
the bytes identify; else the type the file declares in its `mime_type`; else the type its storage provider recorded,
which whoever stored it wrote from a declaration, so it never outranks the bytes; else the type its name implies, the
name it carries or the one it is stored under; else unknown, which is in none of the formats. A file whose read failed,
a stored object that is not there, a local file that cannot be opened or a data URL whose payload does not decode, fails
too: it was never judged. A file an http(s) URL names is not read here: it is judged when a step fetches it
(`pipelex.tools.misc.fetched_file_checks`), and never refused on its declared type alone.

The judgment runs in a step, which on a host runtime is workflow code that does no I/O. A data URL carries its bytes, so
its head is decoded in place. A stored or local file is read by the content generator's `read_file_heads` leaf, which
authorizes every URL against the run's read scope before it reads any (`pipelex.tools.uri.file_heads`), so a scoped run
never reads a header outside its scope.
"""

from typing import NamedTuple

from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.core.concepts.file_format_sites import deciding_media_type
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.file_content import FileContent, file_name_of
from pipelex.language.file_formats import media_type_is_in_formats
from pipelex.runtime_hub import get_content_generator
from pipelex.system.entry_file_reads import EntryFileReads
from pipelex.system.job_metadata import JobMetadata
from pipelex.tools.misc.filetype_utils import reported_media_type
from pipelex.tools.uri.data_url_exceptions import DataUrlError
from pipelex.tools.uri.file_heads import data_url_head
from pipelex.tools.uri.resolved_uri import ResolvedBase64DataUrl, ResolvedHttpUrl, ResolvedLocalPath, ResolvedPipelexStorage
from pipelex.tools.uri.uri_read_scope import UriReference
from pipelex.tools.uri.uri_resolver import resolve_uri


class JudgedFile(NamedTuple):
    """A file at a site with formats, with what names it."""

    content: FileContent
    formats: list[str]
    """The site's effective file formats."""
    mime_type_path: str
    """The dotted path from the checked value to the file's `mime_type`, which a refusal names."""
    position: str
    """Where the file sits, which a read-scope refusal names: `the produced file 'mime_type'`."""


class FileVerdict(NamedTuple):
    """A file in none of its site's formats, with what was found."""

    judged_file: JudgedFile
    found: str
    """What the judgment found, for a message: `mime_type: image/png (takes pdf)`."""
    is_callers: bool
    """Whether the file is one the caller gave, as the run's setup recorded it, rather than one a step produced."""


class _ReadHead(NamedTuple):
    """What reading a file's first bytes gave: the bytes and the types the read answers, or why it failed."""

    head: bytes
    read_media_type: str | None
    recorded_media_type: str | None = None
    read_failure: str | None = None


async def find_files_outside_their_formats(
    *, judged_files: list[JudgedFile], job_metadata: JobMetadata, cogt_run_params: CogtRunParams, is_reading_addresses: bool = False
) -> list[FileVerdict]:
    """The files in none of their site's formats, of a type still unknown, or that could not be read, one per path.

    Raises:
        UriReadRefusedError: A file's URL is a storage key outside the run's read scope, or a local path, on a scoped run,
            refused before anything is read.
    """
    with job_metadata.log_context():
        if not judged_files:
            return []
        entry_file_reads = EntryFileReads(reads=job_metadata.run_metadata.entry_file_reads)
        # A file the caller gave and the run's setup read is judged on the type that read decided, without reading it
        # again: the setup may have relocated it, and its bytes alone could decide another type than the read did, a data
        # URL's header outranking them, so a second judgment could reverse the first.
        setup_reads = [entry_file_reads.read_of(url=judged_file.content.url) for judged_file in judged_files]
        files_to_read = [
            judged_file for judged_file, setup_read in zip(judged_files, setup_reads, strict=True) if setup_read is None or not setup_read.is_read
        ]
        new_reads = iter(
            await _read_heads(
                judged_files=files_to_read, job_metadata=job_metadata, cogt_run_params=cogt_run_params, is_reading_addresses=is_reading_addresses
            )
        )
        verdicts: list[FileVerdict] = []
        failing_paths: set[str] = set()
        for judged_file, setup_read in zip(judged_files, setup_reads, strict=True):
            takes = ", ".join(judged_file.formats)
            found: str
            if setup_read is not None and setup_read.is_read:
                if media_type_is_in_formats(media_type=setup_read.media_type, formats=judged_file.formats):
                    continue
                found = f"{judged_file.mime_type_path}: {setup_read.media_type or 'unknown type'} (takes {takes})"
            else:
                read = next(new_reads)
                if read is None:
                    # An address: the step that fetches it judges it.
                    continue
                if read.read_failure is not None:
                    found = f"{judged_file.mime_type_path}: unread, {read.read_failure} (takes {takes})"
                else:
                    media_type = deciding_media_type(
                        is_recording=isinstance(judged_file.content, AudioContent),
                        head=read.head,
                        read_media_type=read.read_media_type,
                        declared_mime_type=judged_file.content.mime_type,
                        recorded_media_type=read.recorded_media_type,
                        file_name=file_name_of(content=judged_file.content),
                    )
                    if media_type_is_in_formats(media_type=media_type, formats=judged_file.formats):
                        continue
                    found = f"{judged_file.mime_type_path}: {media_type or 'unknown type'} (takes {takes})"
            if judged_file.mime_type_path in failing_paths:
                continue
            failing_paths.add(judged_file.mime_type_path)
            verdicts.append(FileVerdict(judged_file=judged_file, found=found, is_callers=entry_file_reads.is_callers(url=judged_file.content.url)))
        return verdicts


async def _read_heads(
    *, judged_files: list[JudgedFile], job_metadata: JobMetadata, cogt_run_params: CogtRunParams, is_reading_addresses: bool
) -> list[_ReadHead | None]:
    """The head of each judged file, `None` for an address this judgment leaves to the step that fetches it.

    A data URL is decoded in place; the stored and local files are read together by the leaf, which authorizes them all
    before it reads any, and so are the addresses when `is_reading_addresses` asks for them, the leaf fetching each one's
    head only. A read that fails says why.
    """
    with job_metadata.log_context():
        reads: list[_ReadHead | None] = [None] * len(judged_files)
        leaf_indexes: list[int] = []
        leaf_references: list[UriReference] = []
        for index_file, judged_file in enumerate(judged_files):
            url = judged_file.content.url
            try:
                resolved_uri = resolve_uri(url)
            except DataUrlError:
                # A data URL no reader takes: its bytes are in the value, and they cannot be read.
                reads[index_file] = _ReadHead(head=b"", read_media_type=None, read_failure="its data URL cannot be read")
                continue
            match resolved_uri:
                case ResolvedHttpUrl():
                    if is_reading_addresses:
                        leaf_indexes.append(index_file)
                        leaf_references.append(UriReference(uri=url, position=judged_file.position))
                case ResolvedBase64DataUrl():
                    reads[index_file] = _data_url_read(header_mime_type=resolved_uri.mime_type, base64_data=resolved_uri.base64_data)
                case ResolvedPipelexStorage() | ResolvedLocalPath():
                    leaf_indexes.append(index_file)
                    leaf_references.append(UriReference(uri=url, position=judged_file.position))
        if leaf_references:
            heads = await get_content_generator().read_file_heads(
                job_metadata=job_metadata, cogt_run_params=cogt_run_params, uri_references=leaf_references
            )
            for index_file, file_head in zip(leaf_indexes, heads, strict=True):
                if file_head is not None:
                    reads[index_file] = _ReadHead(
                        head=file_head.head,
                        read_media_type=file_head.read_media_type,
                        recorded_media_type=file_head.recorded_media_type,
                        read_failure=file_head.read_failure,
                    )
        return reads


def _data_url_read(*, header_mime_type: str | None, base64_data: str) -> _ReadHead:
    """A data URL's head, decoded from its leading characters only, and the type its header reports."""
    try:
        head = data_url_head(base64_data=base64_data)
    except ValueError:
        # Leading characters that are not base64: the file cannot be read.
        return _ReadHead(head=b"", read_media_type=None, read_failure="its data URL's payload is not base64")
    return _ReadHead(head=head, read_media_type=reported_media_type(media_type=header_mime_type))
