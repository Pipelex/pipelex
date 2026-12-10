"""The first bytes of stored and local files, read under a run's read scope, for a check that judges a file by its head.

A file's format is judged on what reading its first bytes learns (spec: mthds-format.md, "File Formats"): the type the
read learns, then what the bytes identify, then what the value declares. A stored object's read answers the type its
provider recorded for it, which whoever stored the object wrote from a declaration, so it ranks as one; a local file's
answers none. Reading is I/O, which a host runtime's workflow code must not do, so the read runs in the content
generator's `read_file_heads` leaf, as the reads of stored texts do (`pipelex.kernel.stored_value_ops`). Every URL is
authorized against the run's read scope before anything is read, so a storage key outside the scope or a local path on a
scoped run is refused before any I/O, naming its position.

An http(s) address is read too, its head only, through the same SSRF guard and redirect handling as every fetch
(`pipelex.tools.misc.file_fetch_utils.fetch_file_head_from_url_httpx`), and its response's `Content-Type` is the type
the read learns. A caller passes an address only where nothing else would read it before the run ends, such as a file
an operator produced at an http(s) URL; a file a step receives by address is judged when that step fetches it
(`pipelex.tools.misc.fetched_file_checks`).

A read either learns a head or fails, and a failure says why: a stored object that is not there, a storage URI that does
not parse, a storage URI with no storage provider to read it, a local file that cannot be opened, an address that cannot
be fetched. A check refuses a file whose read failed rather than let it through unjudged. A data URL, whose bytes travel
in the URL itself, answers no head at all: a caller decodes its head itself, without I/O.
"""

import base64
from collections.abc import Sequence
from pathlib import Path

import aiofiles

from pipelex.tools.misc.exceptions import RemoteFileFetchError
from pipelex.tools.misc.file_fetch_utils import fetch_file_head_from_url_httpx
from pipelex.tools.misc.filetype_utils import FILE_HEAD_NB_BYTES, reported_media_type
from pipelex.tools.storage.exceptions import StorageFileNotFoundError, StorageInvalidUriError
from pipelex.tools.storage.storage_provider_abstract import StorageProviderAbstract
from pipelex.tools.uri.data_url_exceptions import DataUrlError
from pipelex.tools.uri.file_head import FileHead
from pipelex.tools.uri.resolved_uri import ResolvedBase64DataUrl, ResolvedHttpUrl, ResolvedLocalPath, ResolvedPipelexStorage
from pipelex.tools.uri.uri_read_scope import UriReference, authorize_uri_read
from pipelex.tools.uri.uri_resolver import resolve_uri


async def read_file_heads(
    *, uri_references: Sequence[UriReference], read_scope: str | None, storage_provider: StorageProviderAbstract | None
) -> list[FileHead | None]:
    """Read the first bytes of each referenced file, every reference authorized before anything is read.

    Args:
        uri_references: The files to read, with where each sits.
        read_scope: The run's read scope, `None` for an unscoped run.
        storage_provider: The storage provider that resolves a storage URI; a storage URI is read as no file without one.

    Returns:
        The head of each reference, in their order: `None` for a data URL, which this reader does not read, and a head
        carrying its `read_failure` for one it could not read.

    Raises:
        UriReadRefusedError: A URL is a storage key outside the run's read scope, or a local path, on a scoped run.
        SsrfBlockedError: An address, or one of its redirects, is not a globally routable destination: a security
            refusal, which no read failure absorbs.
    """
    for uri_reference in uri_references:
        authorize_uri_read(uri=uri_reference.uri, read_scope=read_scope, position=uri_reference.position, input_name=uri_reference.input_name)
    return [await _read_file_head(uri=uri_reference.uri, storage_provider=storage_provider) for uri_reference in uri_references]


async def _read_file_head(*, uri: str, storage_provider: StorageProviderAbstract | None) -> FileHead | None:
    try:
        resolved_uri = resolve_uri(uri)
    except DataUrlError:
        return None
    match resolved_uri:
        case ResolvedBase64DataUrl():
            return None
        case ResolvedHttpUrl():
            try:
                head, read_media_type = await fetch_file_head_from_url_httpx(url=uri)
            except RemoteFileFetchError:
                return FileHead.make_failed(read_failure="its address cannot be fetched")
            return FileHead.make(head=head, recorded_media_type=None, read_media_type=read_media_type)
        case ResolvedPipelexStorage():
            if storage_provider is None:
                return FileHead.make_failed(read_failure="no storage provider reads it")
            try:
                stored_head = await storage_provider.load_head_with_metadata(uri=resolved_uri.storage_uri, nb_bytes=FILE_HEAD_NB_BYTES)
            except StorageFileNotFoundError:
                return FileHead.make_failed(read_failure="it names no stored file")
            except StorageInvalidUriError:
                return FileHead.make_failed(read_failure="its storage reference cannot be read")
            return FileHead.make(head=stored_head.data, recorded_media_type=reported_media_type(media_type=stored_head.mime_type))
        case ResolvedLocalPath():
            try:
                async with aiofiles.open(Path(resolved_uri.path), "rb") as file_handle:  # pyright: ignore[reportUnknownMemberType]
                    head = await file_handle.read(FILE_HEAD_NB_BYTES)
            except (OSError, ValueError):
                return FileHead.make_failed(read_failure="the local file cannot be read")
            return FileHead.make(head=head, recorded_media_type=None)


def data_url_head(*, base64_data: str) -> bytes:
    """The first bytes of a base64 data URL's payload, decoding only the leading characters they need.

    The characters are counted among the base64 alphabet only: the decoder skips the whitespace of a payload wrapped over
    several lines, so the leading slice is taken over that many characters of the alphabet, whatever whitespace falls
    between them.

    Raises:
        ValueError: The leading characters are not valid base64 (`binascii.Error` is a `ValueError`).
    """
    # Four base64 characters carry three bytes, so the head's bytes need this many leading characters, a whole number of
    # quads, which decode on their own.
    nb_chars = -(-FILE_HEAD_NB_BYTES // 3) * 4
    leading_chars: list[str] = []
    for char in base64_data:
        if char.isspace():
            continue
        leading_chars.append(char)
        if len(leading_chars) == nb_chars:
            break
    return base64.b64decode("".join(leading_chars))[:FILE_HEAD_NB_BYTES]
