"""The check of the files an operator produced against its output's file formats (spec: mthds-format.md, "File Formats").

An output whose concept, or whose structure's fields, state file formats takes only files in them. Each file the operator
produced is read, its first bytes only, and judged on the type that read decides: the type the read reports, a data URL's
header or a stored object's recorded type; else what the bytes identify; else the type the file declares in its
`mime_type`; else the type its name implies; else unknown, which is in none of the formats. A file whose bytes this
runtime does not read here, one an http(s) URL names, is left to whoever reads it: it is never refused on its declared
type alone.

The check runs in the step, which on a host runtime is workflow code that does no I/O. A data URL carries its bytes, so
its head is decoded in place. A stored or local file is read by the content generator's `read_file_heads` leaf, which
authorizes every URL against the run's read scope before it reads any (`pipelex.tools.uri.file_heads`), so a scoped
run never reads a header outside its scope.
"""

from typing import NamedTuple

from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.core.concepts.file_format_sites import FileFormatSites, deciding_media_type
from pipelex.core.stuffs.file_content import FileContent, FileValuePath, iter_file_contents
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.language.file_formats import media_type_is_in_formats
from pipelex.pipe_operators.exceptions import PipeOutputFileFormatError
from pipelex.runtime_hub import get_content_generator
from pipelex.system.job_metadata import JobMetadata
from pipelex.tools.misc.filetype_utils import reported_media_type
from pipelex.tools.uri.data_url_exceptions import DataUrlError
from pipelex.tools.uri.file_heads import data_url_head
from pipelex.tools.uri.resolved_uri import ResolvedBase64DataUrl, ResolvedHttpUrl, ResolvedLocalPath, ResolvedPipelexStorage
from pipelex.tools.uri.uri_read_scope import UriReference
from pipelex.tools.uri.uri_resolver import resolve_uri


class _ReadHead(NamedTuple):
    """What reading a produced file's first bytes gave: the bytes, and the type the read itself reports."""

    head: bytes
    read_media_type: str | None


class _CheckedFile(NamedTuple):
    """A produced file at a site with formats, with its site."""

    path: FileValuePath
    content: FileContent
    formats: list[str]
    mime_type_path: str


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
        UriReadRefusedError: A produced file's URL is a storage key outside the run's read scope, or a local path, on a
            scoped run, refused before anything is read.
        PipeOutputFileFormatError: A produced file is in none of its site's formats, naming every such file's path.
    """
    if sites.is_empty:
        return
    checked_files: list[_CheckedFile] = []
    for path, file_content in iter_file_contents(value=content, path=()):
        site = sites.site_at(path=path)
        if site.formats is not None:
            checked_files.append(_CheckedFile(path=path, content=file_content, formats=site.formats, mime_type_path=site.mime_type_path))
    if not checked_files:
        return
    reads = await _read_heads(checked_files=checked_files, job_metadata=job_metadata, cogt_run_params=cogt_run_params)
    failing_paths: list[str] = []
    found_types: list[str] = []
    for checked_file, read in zip(checked_files, reads, strict=True):
        if read is None:
            continue
        media_type = deciding_media_type(
            content=checked_file.content,
            head=read.head,
            read_media_type=read.read_media_type,
            declared_mime_type=checked_file.content.mime_type,
            file_name=checked_file.content.filename,
        )
        if media_type_is_in_formats(media_type=media_type, formats=checked_file.formats):
            continue
        if checked_file.mime_type_path not in failing_paths:
            failing_paths.append(checked_file.mime_type_path)
            found_types.append(f"{checked_file.mime_type_path}: {media_type or 'unknown type'} (takes {', '.join(checked_file.formats)})")
    if not failing_paths:
        return
    msg = f"Pipe '{pipe_code}' produced a file in none of the formats its output '{output_concept_ref}' takes: {'; '.join(found_types)}"
    raise PipeOutputFileFormatError(msg, pipe_code=pipe_code, output_concept=output_concept_ref, fields=failing_paths)


async def _read_heads(*, checked_files: list[_CheckedFile], job_metadata: JobMetadata, cogt_run_params: CogtRunParams) -> list[_ReadHead | None]:
    """The head of each checked file, `None` for one this runtime does not read here or cannot.

    A data URL is decoded in place; the stored and local files are read together by the leaf, which authorizes them all
    before it reads any.
    """
    reads: list[_ReadHead | None] = [None] * len(checked_files)
    leaf_indexes: list[int] = []
    leaf_references: list[UriReference] = []
    for index_file, checked_file in enumerate(checked_files):
        url = checked_file.content.url
        try:
            resolved_uri = resolve_uri(url)
        except DataUrlError:
            # A data URL no reader takes: there are no bytes to judge here.
            continue
        match resolved_uri:
            case ResolvedHttpUrl():
                continue
            case ResolvedBase64DataUrl():
                reads[index_file] = _data_url_read(header_mime_type=resolved_uri.mime_type, base64_data=resolved_uri.base64_data)
            case ResolvedPipelexStorage() | ResolvedLocalPath():
                leaf_indexes.append(index_file)
                leaf_references.append(UriReference(uri=url, position=f"the produced file '{checked_file.mime_type_path}'"))
    if leaf_references:
        heads = await get_content_generator().read_file_heads(
            job_metadata=job_metadata, cogt_run_params=cogt_run_params, uri_references=leaf_references
        )
        for index_file, file_head in zip(leaf_indexes, heads, strict=True):
            if file_head is not None:
                reads[index_file] = _ReadHead(head=file_head.head, read_media_type=file_head.reported_media_type)
    return reads


def _data_url_read(*, header_mime_type: str | None, base64_data: str) -> _ReadHead | None:
    """A data URL's head, decoded from its leading characters only, and the type its header reports."""
    try:
        head = data_url_head(base64_data=base64_data)
    except ValueError:
        # Leading characters that are not base64: there are no bytes to judge here.
        return None
    return _ReadHead(head=head, read_media_type=reported_media_type(media_type=header_mime_type))
