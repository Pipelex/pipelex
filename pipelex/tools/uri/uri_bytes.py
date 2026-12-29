"""Load the bytes behind any URI a value carries, with the media type its source gives them, fetching remote content as needed.

It sits beside `uri_base64` and apart from `uri_resolver` for the same reason: resolving a URI is a pure
function the kernel layer needs everywhere, while loading one reaches the network through the fetch helper,
which is kept out of the kernel's import closure. Loading does not check the run's read scope: a caller that
reads a value's URL authorizes it first (`uri_read_scope`).

The media type is the one the source gives, never a guess: the response's `Content-Type` for `https://`, the
type a `data:` URL declares, and the type the storage provider has for a `pipelex-storage://` key. A local
path has none, since a file system records no type. A caller that needs a type when the source gives none
guesses it itself, from the URI or the bytes, because only it knows what it needs the type for.

A reader's byte cap applies to every kind of URI, so that a file past it is never held whole: a stored object
is sized by its provider, a local file by the file system and a data URL by the length of its base64 text,
each before its bytes are read, and an http(s) body as the fetch streams it.
"""

import asyncio
import base64
import re
from pathlib import Path
from typing import Final, NamedTuple

from pipelex.system.read_stand_ins import ensure_reads_not_stood_in, reading_if_given
from pipelex.tools.misc.file_fetch_utils import fetch_file_and_content_type_from_url_httpx, fetching_for_input
from pipelex.tools.misc.file_utils import load_binary_async
from pipelex.tools.misc.filetype_utils import base_mime_type
from pipelex.tools.storage.exceptions import StorageNotConfiguredError
from pipelex.tools.storage.storage_provider_abstract import StorageProviderAbstract
from pipelex.tools.uri.exceptions import UriContentTooLargeError
from pipelex.tools.uri.resolved_uri import (
    ResolvedBase64DataUrl,
    ResolvedHttpUrl,
    ResolvedLocalPath,
    ResolvedPipelexStorage,
    ResolvedUri,
)
from pipelex.tools.uri.uri_resolver import resolve_uri

# How many URIs a reader of several loads at once: the stored values a prompt reads, the images and documents it holds.
# The reads overlap rather than costing a round trip each in sequence, and a list of many does not open as many at once.
MAX_CONCURRENT_URI_READS: Final[int] = 8

_NOT_BASE64_ALPHABET: Final[re.Pattern[str]] = re.compile(r"[^A-Za-z0-9+/]")


class UriBytes(NamedTuple):
    """The bytes a URI points at, and the media type its source gives them."""

    data: bytes
    mime_type: str | None = None


async def load_bytes_and_mime_type_from_any_uri(
    uri: str,
    *,
    storage_provider: StorageProviderAbstract | None = None,
    max_bytes: int | None = None,
    input_name: str | None = None,
) -> UriBytes:
    """Load the bytes a URI points at, whichever kind of URI it is, with the media type its source gives them.

    The type is lowercased and without its parameters (`text/css`, never `Text/CSS; charset=utf-8`), and it is
    `None` when the source gives none: an `https://` response without a `Content-Type`, a storage provider that
    has no type for the key, a `data:` URL declaring none, and every local path. A declared type is returned as
    declared, even a generic one such as `application/octet-stream`, and is not checked against the bytes.

    Args:
        uri: A URI string (http(s)://, a local path, a data: URL, or pipelex-storage://)
        storage_provider: The storage provider that resolves pipelex-storage:// URIs.
            Required when the URI is a pipelex-storage:// URI.
        max_bytes: The most bytes the caller reads, or ``None`` for no cap of its own. A local file or a data URL past
            it is refused by its size before it is read, and a stored object as far as its provider allows
            (`StorageProviderAbstract.load_with_metadata_capped`); an http(s) URL's body is fetched under it when it is
            smaller than ``runtime.network.max_fetch_bytes``, and under that cap alone otherwise.
        input_name: The input whose value the URI is, when the caller knows it, which a refusal names.

    Raises:
        StorageNotConfiguredError: If the URI is a pipelex-storage:// URI and no storage provider is given.
        UriContentTooLargeError: The stored object, the local file or the data URL is past ``max_bytes``, by its size or once read.
        RemoteFileTooLargeError: The URL's body, as declared or as read, is past the cap.
        RemoteFileFetchError: The server answered with an error status, refused the connection, or did not answer in time.
        SsrfBlockedError: The destination, or a redirect hop's, is a private, loopback, link-local or metadata address.
    """
    with reading_if_given(address=uri):
        return await _load_bytes_and_mime_type(uri=uri, storage_provider=storage_provider, max_bytes=max_bytes, input_name=input_name)


async def _load_bytes_and_mime_type(
    *, uri: str, storage_provider: StorageProviderAbstract | None, max_bytes: int | None, input_name: str | None
) -> UriBytes:
    raw_bytes: bytes
    declared_mime_type: str | None
    resolved_uri = resolve_uri(uri)
    if not isinstance(resolved_uri, ResolvedBase64DataUrl):
        ensure_reads_not_stood_in(what="the bytes at an address")
    if max_bytes is not None:
        size = await _size_without_reading(resolved_uri=resolved_uri)
        if size is not None and size > max_bytes:
            raise _too_large_error(size=size, max_bytes=max_bytes, input_name=input_name)
    match resolved_uri:
        case ResolvedBase64DataUrl():
            raw_bytes = base64.b64decode(resolved_uri.base64_data)
            declared_mime_type = resolved_uri.mime_type
        case ResolvedHttpUrl():
            with fetching_for_input(input_name=input_name):
                raw_bytes, declared_mime_type = await fetch_file_and_content_type_from_url_httpx(resolved_uri.url, max_bytes=max_bytes)
        case ResolvedLocalPath():
            # Read to one byte past the cap at most: the size the file system reported is not always what the read gives.
            raw_bytes = await load_binary_async(path=Path(resolved_uri.path), nb_bytes=None if max_bytes is None else max_bytes + 1)
            if max_bytes is not None and len(raw_bytes) > max_bytes:
                raise _too_large_error(size=len(raw_bytes), max_bytes=max_bytes, input_name=input_name, is_size_exact=False)
            declared_mime_type = None
        case ResolvedPipelexStorage():
            storage = _required_storage(uri=uri, storage_provider=storage_provider)
            if max_bytes is None:
                raw_bytes, declared_mime_type = await storage.load_with_metadata(uri=resolved_uri.storage_uri)
            else:
                # The provider bounds the read as far as it can: sized unread, read to the cap, or read whole once.
                capped = await storage.load_with_metadata_capped(uri=resolved_uri.storage_uri, max_bytes=max_bytes)
                if capped.stored is None:
                    raise _too_large_error(size=capped.size, max_bytes=max_bytes, input_name=input_name, is_size_exact=capped.is_size_exact)
                raw_bytes, declared_mime_type = capped.stored
    # The size read beforehand can be less than what the read gave: the cap holds for what was read.
    if max_bytes is not None and len(raw_bytes) > max_bytes:
        raise _too_large_error(size=len(raw_bytes), max_bytes=max_bytes, input_name=input_name)
    mime_type = base_mime_type(mime_type=declared_mime_type) if declared_mime_type else None
    return UriBytes(data=raw_bytes, mime_type=mime_type or None)


async def load_bytes_from_any_uri(
    uri: str,
    *,
    storage_provider: StorageProviderAbstract | None = None,
    max_bytes: int | None = None,
    input_name: str | None = None,
) -> bytes:
    """Load the bytes a URI points at, whichever kind of URI it is, for a caller that has no use for their media type.

    ``max_bytes`` caps every kind of URI, and ``input_name`` names the input a refusal is about, as
    :func:`load_bytes_and_mime_type_from_any_uri` says.

    Raises:
        StorageNotConfiguredError: If the URI is a pipelex-storage:// URI and no storage provider is given.
        UriContentTooLargeError: The stored object, the local file or the data URL is past ``max_bytes``, by its size or once read.
        RemoteFileTooLargeError: The URL's body, as declared or as read, is past the cap.
        RemoteFileFetchError: The server answered with an error status, refused the connection, or did not answer in time.
        SsrfBlockedError: The destination, or a redirect hop's, is a private, loopback, link-local or metadata address.
    """
    loaded = await load_bytes_and_mime_type_from_any_uri(uri, storage_provider=storage_provider, max_bytes=max_bytes, input_name=input_name)
    return loaded.data


def _required_storage(*, uri: str, storage_provider: StorageProviderAbstract | None) -> StorageProviderAbstract:
    """The storage provider a pipelex-storage:// URI is read through, which the caller must have given.

    Raises:
        StorageNotConfiguredError: No storage provider was given.
    """
    if storage_provider is None:
        msg = f"Cannot load a pipelex-storage:// URI without a storage provider: {uri}"
        raise StorageNotConfiguredError(msg)
    return storage_provider


def _too_large_error(*, size: int, max_bytes: int, input_name: str | None, is_size_exact: bool = True) -> UriContentTooLargeError:
    """The refusal of a file past its reader's cap, found by its size before the read, or by its length once read.

    ``is_size_exact`` is false when the read stopped one byte past the cap, so only a lower bound of the size is known.
    """
    described_input = f"The input '{input_name}'" if input_name is not None else "The file"
    described_size = f"{size:,} bytes" if is_size_exact else f"more than {max_bytes:,} bytes"
    msg = f"{described_input} is {described_size}, past the {max_bytes:,} bytes its reader takes."
    return UriContentTooLargeError(msg, limit=max_bytes, size=size, input_name=input_name)


async def _size_without_reading(*, resolved_uri: ResolvedUri) -> int | None:
    """The size in bytes of what a URI points at, read without its bytes, or ``None`` when only the read can tell.

    A data URL's size is its decoded length, which its base64 text tells exactly. An http(s) body is bounded by the
    fetch as it streams, a stored object by its provider as it is read, and a local file the file system cannot size is
    left to the load, which says why it cannot be read.
    """
    match resolved_uri:
        case ResolvedPipelexStorage():
            # The provider bounds its own read, as far as it can (`StorageProviderAbstract.load_with_metadata_capped`).
            return None
        case ResolvedLocalPath():
            try:
                return (await asyncio.to_thread(Path(resolved_uri.path).stat)).st_size
            except OSError:
                return None
        case ResolvedBase64DataUrl():
            # The decoder skips what is not of the base64 alphabet, such as the line breaks of wrapped base64, and
            # each four of its characters decode to three bytes, the padding being outside the alphabet too.
            return len(_NOT_BASE64_ALPHABET.sub("", resolved_uri.base64_data)) * 3 // 4
        case ResolvedHttpUrl():
            return None
