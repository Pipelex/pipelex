"""Utilities for preparing prompt documents for LLM APIs.

This module provides functions to convert PromptDocument instances into
PreparedFile instances that can be consumed by LLM provider APIs.
"""

import base64
from functools import partial
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from pipelex.cogt.document.prompt_document import (
    PromptDocument,
    PromptDocumentBase64,
    PromptDocumentBinary,
    PromptDocumentUri,
)
from pipelex.config import prompt_media_max_bytes
from pipelex.runtime_hub import get_storage_provider
from pipelex.tools.misc.async_utils import gather_bounded
from pipelex.tools.misc.file_fetch_utils import fetch_file_from_url_httpx, fetching_for_input
from pipelex.tools.misc.file_utils import load_binary_async
from pipelex.tools.misc.filetype_utils import (
    FILE_HEAD_NB_BYTES,
    FileType,
    detect_file_type_from_base64,
    detect_file_type_from_bytes,
    identify_mime_type,
    mime_type_to_extension,
)
from pipelex.tools.uri.prepared_file import PreparedFile, PreparedFileBase64, PreparedFileHttpUrl, PreparedFileStorageUri
from pipelex.tools.uri.prompt_media_budget import charge_prompt_file, scoped_prompt_media_budget
from pipelex.tools.uri.resolved_uri import (
    ResolvedBase64DataUrl,
    ResolvedHttpUrl,
    ResolvedLocalPath,
    ResolvedPipelexStorage,
)
from pipelex.tools.uri.uri_bytes import MAX_CONCURRENT_URI_READS

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable


def _known_file_type(*, sniffed: FileType, known_mime_type: str | None) -> FileType:
    """The file type a prepared document is sent as: what its bytes show, unless they show only a zip it is known not to be.

    The byte sniffer recognises an Office file only when its identifying entry comes early in the zip, so a valid
    Word, PowerPoint or Excel file repacked by a generic zip tool sniffs as a bare zip. The format check reads the type
    the document is known to have, which a declared type or the file's name refines (`identify_mime_type`), and the
    file is sent as that type, so a model that reads the format is never handed it as `application/zip`.
    """
    if known_mime_type is None or known_mime_type == sniffed.mime:
        return sniffed
    return FileType(extension=mime_type_to_extension(known_mime_type), mime=known_mime_type)


def _loaded_file_type(*, raw_bytes: bytes, declared_mime_type: str | None, file_name: str | None) -> FileType:
    """The file type of a document loaded from its URI, refined by the type run setup stamped on it and by its name."""
    known_mime_type = identify_mime_type(head=raw_bytes[:FILE_HEAD_NB_BYTES], declared_mime_type=declared_mime_type, file_name=file_name)
    return _known_file_type(sniffed=detect_file_type_from_bytes(raw_bytes), known_mime_type=known_mime_type)


def _base64_file_type(*, prompt_document: PromptDocumentBase64 | PromptDocumentBinary) -> FileType:
    """The file type of a document held as base64 or bytes, refined by the type it declares."""
    return _known_file_type(sniffed=prompt_document.get_file_type(), known_mime_type=prompt_document.known_mime_type())


def _url_file_name(*, url: str) -> str | None:
    """The last segment of an HTTP URL's path, which may name the file's format, or `None` when the path has none."""
    return PurePosixPath(urlsplit(url).path).name or None


def _storage_file_name(*, storage_uri: str) -> str | None:
    """The last segment of a storage key, which may name the file's format, read the way run setup reads it.

    A storage key is a raw path, not a URL: `urlsplit` would take a single-segment key for a host and cut a `#` or a
    `?` out of a name as a fragment or a query.
    """
    return PurePosixPath(storage_uri).name or None


def _charge_loaded_document(*, raw_bytes: bytes, prompt_document: PromptDocumentUri) -> None:
    """Count a document loaded to send it inline against the inference call's `max_prompt_media_bytes`.

    Raises:
        PromptMediaBudgetError: The call's images and documents, this one included, pass the budget.
    """
    input_name = prompt_document.input_name
    position = f"a document of '{input_name}'" if input_name else "a document"
    charge_prompt_file(nb_bytes=len(raw_bytes), budget=prompt_media_max_bytes(), position=position, input_name=input_name)


async def prepare_prompt_document(
    prompt_document: PromptDocument,
    *,
    is_http_url_enabled: bool,
    is_storage_uri_enabled: bool = False,
) -> PreparedFile:
    """Prepare a single prompt document for LLM API consumption.

    Args:
        prompt_document: The input prompt document (URI, base64, or binary)
        is_http_url_enabled: Whether to pass HTTP URLs directly to the LLM
        is_storage_uri_enabled: Whether to keep a `pipelex-storage://` URI as it is, without reading the
            object, for a backend that reads the storage itself. Off, the object is loaded and sent as base64.

    Returns:
        A PreparedFile (HttpUrl, StorageUri or Base64) ready for the LLM API
    """
    prepared: PreparedFile
    match prompt_document:
        case PromptDocumentBase64():
            prepared = PreparedFileBase64(
                base64_data=prompt_document.base64_data,
                file_type=_base64_file_type(prompt_document=prompt_document),
            )

        case PromptDocumentBinary():
            base64_data = base64.b64encode(prompt_document.raw_bytes).decode("ascii")
            prepared = PreparedFileBase64(
                base64_data=base64_data,
                file_type=_base64_file_type(prompt_document=prompt_document),
            )

        case PromptDocumentUri():
            match prompt_document.resolved:
                case ResolvedHttpUrl() as resolved_uri:
                    if is_http_url_enabled:
                        prepared = PreparedFileHttpUrl(url=resolved_uri.url)
                    else:
                        with fetching_for_input(input_name=prompt_document.input_name):
                            raw_bytes = await fetch_file_from_url_httpx(url=resolved_uri.url)
                        _charge_loaded_document(raw_bytes=raw_bytes, prompt_document=prompt_document)
                        prepared = PreparedFileBase64(
                            base64_data=base64.b64encode(raw_bytes).decode("ascii"),
                            file_type=_loaded_file_type(
                                raw_bytes=raw_bytes, declared_mime_type=prompt_document.mime_type, file_name=_url_file_name(url=resolved_uri.url)
                            ),
                        )

                case ResolvedLocalPath() as resolved_uri:
                    raw_bytes = await load_binary_async(Path(resolved_uri.path))
                    _charge_loaded_document(raw_bytes=raw_bytes, prompt_document=prompt_document)
                    prepared = PreparedFileBase64(
                        base64_data=base64.b64encode(raw_bytes).decode("ascii"),
                        file_type=_loaded_file_type(
                            raw_bytes=raw_bytes, declared_mime_type=prompt_document.mime_type, file_name=Path(resolved_uri.path).name
                        ),
                    )

                case ResolvedPipelexStorage() as resolved_uri:
                    if is_storage_uri_enabled:
                        prepared = PreparedFileStorageUri(storage_uri=resolved_uri.storage_uri)
                    else:
                        storage = get_storage_provider()
                        raw_bytes = await storage.load(uri=resolved_uri.storage_uri)
                        _charge_loaded_document(raw_bytes=raw_bytes, prompt_document=prompt_document)
                        prepared = PreparedFileBase64(
                            base64_data=base64.b64encode(raw_bytes).decode("ascii"),
                            file_type=_loaded_file_type(
                                raw_bytes=raw_bytes,
                                declared_mime_type=prompt_document.mime_type,
                                file_name=_storage_file_name(storage_uri=resolved_uri.storage_uri),
                            ),
                        )

                case ResolvedBase64DataUrl() as resolved_uri:
                    base64_data = resolved_uri.base64_data
                    prepared = PreparedFileBase64(
                        base64_data=base64_data,
                        file_type=detect_file_type_from_base64(base64_data),
                    )

    return prepared


async def prep_prompt_documents(
    prompt_documents: list[PromptDocument],
    *,
    is_http_url_enabled: bool,
    is_storage_uri_enabled: bool = False,
) -> list[PreparedFile]:
    """Prepare multiple prompt documents in parallel.

    Args:
        prompt_documents: List of input prompt documents
        is_http_url_enabled: Whether to pass HTTP URLs directly to the LLM
        is_storage_uri_enabled: Whether to keep `pipelex-storage://` URIs as they are, for a backend that reads the storage itself

    Returns:
        List of PreparedFile instances ready for the LLM API
    """
    # A bounded number at a time, so a prompt holding many documents does not open as many reads at once, and the
    # documents loaded count against the inference call's budget, one past it stopping the reads still to come.
    prepare_factories: list[Callable[[], Awaitable[PreparedFile]]] = [
        partial(
            prepare_prompt_document,
            prompt_document=prompt_document,
            is_http_url_enabled=is_http_url_enabled,
            is_storage_uri_enabled=is_storage_uri_enabled,
        )
        for prompt_document in prompt_documents
    ]
    with scoped_prompt_media_budget():
        return await gather_bounded(prepare_factories, max_concurrency=MAX_CONCURRENT_URI_READS)


async def prepare_prompt_document_as_base64(prompt_document: PromptDocument) -> PreparedFileBase64:
    """Prepare a prompt document, always returning base64-encoded data.

    This variant always fetches HTTP URLs and converts everything to base64.
    Use this when the LLM API doesn't support HTTP URLs directly.

    Args:
        prompt_document: The input prompt document (URI, base64, or binary)

    Returns:
        A PreparedFileBase64 ready for the LLM API
    """
    match prompt_document:
        case PromptDocumentBase64():
            return PreparedFileBase64(
                base64_data=prompt_document.base64_data,
                file_type=_base64_file_type(prompt_document=prompt_document),
            )

        case PromptDocumentBinary():
            base64_data = base64.b64encode(prompt_document.raw_bytes).decode("ascii")
            return PreparedFileBase64(
                base64_data=base64_data,
                file_type=_base64_file_type(prompt_document=prompt_document),
            )

        case PromptDocumentUri():
            match prompt_document.resolved:
                case ResolvedHttpUrl() as resolved_uri:
                    with fetching_for_input(input_name=prompt_document.input_name):
                        raw_bytes = await fetch_file_from_url_httpx(url=resolved_uri.url)
                    _charge_loaded_document(raw_bytes=raw_bytes, prompt_document=prompt_document)
                    return PreparedFileBase64(
                        base64_data=base64.b64encode(raw_bytes).decode("ascii"),
                        file_type=_loaded_file_type(
                            raw_bytes=raw_bytes, declared_mime_type=prompt_document.mime_type, file_name=_url_file_name(url=resolved_uri.url)
                        ),
                    )

                case ResolvedLocalPath() as resolved_uri:
                    raw_bytes = await load_binary_async(Path(resolved_uri.path))
                    _charge_loaded_document(raw_bytes=raw_bytes, prompt_document=prompt_document)
                    return PreparedFileBase64(
                        base64_data=base64.b64encode(raw_bytes).decode("ascii"),
                        file_type=_loaded_file_type(
                            raw_bytes=raw_bytes, declared_mime_type=prompt_document.mime_type, file_name=Path(resolved_uri.path).name
                        ),
                    )

                case ResolvedPipelexStorage() as resolved_uri:
                    storage = get_storage_provider()
                    raw_bytes = await storage.load(uri=resolved_uri.storage_uri)
                    _charge_loaded_document(raw_bytes=raw_bytes, prompt_document=prompt_document)
                    return PreparedFileBase64(
                        base64_data=base64.b64encode(raw_bytes).decode("ascii"),
                        file_type=_loaded_file_type(
                            raw_bytes=raw_bytes,
                            declared_mime_type=prompt_document.mime_type,
                            file_name=_storage_file_name(storage_uri=resolved_uri.storage_uri),
                        ),
                    )

                case ResolvedBase64DataUrl() as resolved_uri:
                    base64_data = resolved_uri.base64_data
                    return PreparedFileBase64(
                        base64_data=base64_data,
                        file_type=detect_file_type_from_base64(base64_data),
                    )
