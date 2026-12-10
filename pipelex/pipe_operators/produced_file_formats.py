"""The check of the files an operator produced against its output's file formats (spec: mthds-format.md, "File Formats").

An output whose concept, or whose structure's fields, state file formats takes only files in them. Each file the operator
produced is read, its first bytes only, and judged on the type that read decides: what the bytes identify, else the type
the file declares in its `mime_type`, else unknown, which is in none of the formats. A file whose bytes this runtime does not
read here, one an http(s) URL names, is left to whoever reads it: it is never refused on its declared type alone.
"""

import base64
from pathlib import Path
from typing import NamedTuple

import aiofiles

from pipelex.core.concepts.file_format_sites import ConceptLookup, FileFormatSites, deciding_media_type
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.stuffs.file_content import FileContent, iter_file_contents
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.language.file_formats import media_type_is_in_formats
from pipelex.pipe_operators.exceptions import PipeOutputFileFormatError
from pipelex.runtime_hub import get_storage_provider
from pipelex.tools.misc.filetype_utils import FILE_HEAD_NB_BYTES
from pipelex.tools.storage.exceptions import StorageFileNotFoundError, StorageInvalidUriError
from pipelex.tools.uri.data_url import parse_base64_data_url
from pipelex.tools.uri.data_url_exceptions import DataUrlError
from pipelex.tools.uri.resolved_uri import ResolvedBase64DataUrl, ResolvedHttpUrl, ResolvedLocalPath, ResolvedPipelexStorage
from pipelex.tools.uri.uri_resolver import resolve_uri


class _ReadHead(NamedTuple):
    """What reading a produced file's first bytes gave: the bytes, and the type the read itself reports."""

    head: bytes
    read_media_type: str | None


async def ensure_produced_files_in_formats(*, pipe_code: str, output_spec: StuffSpec, content: StuffContent, lookup: ConceptLookup) -> None:
    """Refuse an output holding a file in none of the formats its site's `file_formats` list, as `pipe.output_invalid`.

    Args:
        pipe_code: The operator that produced the output.
        output_spec: The operator's output, its effective file formats and its concept.
        content: What the operator produced.
        lookup: How a concept a field names is read from the run's library.

    Raises:
        PipeOutputFileFormatError: A produced file is in none of its site's formats, naming every such file's path.
    """
    sites = FileFormatSites(root_formats=output_spec.file_formats, root_concept=output_spec.concept, lookup=lookup)
    failing_paths: list[str] = []
    found_types: list[str] = []
    for path, file_content in iter_file_contents(value=content, path=()):
        site = sites.site_at(path=path)
        if site.formats is None:
            continue
        read = await _read_head(content=file_content)
        if read is None:
            continue
        media_type = deciding_media_type(
            content=file_content,
            head=read.head,
            read_media_type=read.read_media_type,
            declared_mime_type=file_content.mime_type,
            file_name=file_content.filename,
        )
        if media_type_is_in_formats(media_type=media_type, formats=site.formats):
            continue
        if site.mime_type_path not in failing_paths:
            failing_paths.append(site.mime_type_path)
            found_types.append(f"{site.mime_type_path}: {media_type or 'unknown type'} (takes {', '.join(site.formats)})")
    if not failing_paths:
        return
    output_concept = output_spec.concept.concept_ref
    msg = f"Pipe '{pipe_code}' produced a file in none of the formats its output '{output_concept}' takes: {'; '.join(found_types)}"
    raise PipeOutputFileFormatError(msg, pipe_code=pipe_code, output_concept=output_concept, fields=failing_paths)


async def _read_head(*, content: FileContent) -> _ReadHead | None:
    """The first bytes of a produced file, `None` when this runtime does not read the file here or cannot."""
    match resolve_uri(content.url):
        case ResolvedHttpUrl():
            return None
        case ResolvedPipelexStorage() as resolved_storage:
            try:
                head = await get_storage_provider().load_head(uri=resolved_storage.storage_uri, nb_bytes=FILE_HEAD_NB_BYTES)
            except (StorageFileNotFoundError, StorageInvalidUriError):
                return None
            return _ReadHead(head=head, read_media_type=None)
        case ResolvedBase64DataUrl() as resolved_data_url:
            try:
                parsed = parse_base64_data_url(uri=content.url)
                head = base64.b64decode(resolved_data_url.base64_data)[:FILE_HEAD_NB_BYTES]
            except (DataUrlError, ValueError):
                return None
            return _ReadHead(head=head, read_media_type=parsed.media_type)
        case ResolvedLocalPath() as resolved_path:
            try:
                async with aiofiles.open(Path(resolved_path.path), "rb") as file_handle:  # pyright: ignore[reportUnknownMemberType]
                    head = await file_handle.read(FILE_HEAD_NB_BYTES)
            except (OSError, ValueError):
                return None
            return _ReadHead(head=head, read_media_type=None)
