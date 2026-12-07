"""Utilities for preparing prompt images for LLM APIs.

This module provides functions to convert PromptImage instances into
PreparedFile instances that can be consumed by LLM provider APIs.
"""

import base64
from functools import partial
from typing import TYPE_CHECKING

from pipelex.cogt.image.prompt_image import (
    PromptImage,
    PromptImageBase64,
    PromptImageBinary,
    PromptImageUri,
)
from pipelex.config import fetch_max_bytes, prompt_media_max_bytes
from pipelex.runtime_hub import get_storage_provider
from pipelex.tools.misc.async_utils import gather_bounded
from pipelex.tools.misc.filetype_utils import detect_file_type_from_base64, detect_file_type_from_bytes
from pipelex.tools.uri.prepared_file import PreparedFile, PreparedFileBase64, PreparedFileHttpUrl, PreparedFileStorageUri
from pipelex.tools.uri.prompt_media_budget import scoped_prompt_media_budget
from pipelex.tools.uri.prompt_media_load import load_counted_prompt_file
from pipelex.tools.uri.resolved_uri import (
    ResolvedBase64DataUrl,
    ResolvedHttpUrl,
    ResolvedLocalPath,
    ResolvedPipelexStorage,
)
from pipelex.tools.uri.uri_bytes import MAX_CONCURRENT_URI_READS, load_bytes_from_any_uri

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable


async def prepare_prompt_image(
    prompt_image: PromptImage,
    *,
    is_http_url_enabled: bool,
    is_storage_uri_enabled: bool = False,
) -> PreparedFile:
    """Prepare a single prompt image for LLM API consumption.

    Args:
        prompt_image: The input prompt image (URI, base64, or binary)
        is_http_url_enabled: Whether to pass HTTP URLs directly to the LLM
        is_storage_uri_enabled: Whether to keep a `pipelex-storage://` URI as it is, without reading the
            object, for a backend that reads the storage itself. Off, the object is loaded and sent as base64.

    Returns:
        A PreparedFile (HttpUrl, StorageUri or Base64) ready for the LLM API
    """
    prepared: PreparedFile
    match prompt_image:
        case PromptImageBase64():
            prepared = PreparedFileBase64(
                base64_data=prompt_image.base64_data,
                file_type=prompt_image.get_file_type(),
            )

        case PromptImageBinary():
            base64_data = base64.b64encode(prompt_image.raw_bytes).decode("ascii")
            prepared = PreparedFileBase64(
                base64_data=base64_data,
                file_type=prompt_image.get_file_type(),
            )

        case PromptImageUri():
            match prompt_image.resolved:
                case ResolvedHttpUrl() as resolved_uri if is_http_url_enabled:
                    prepared = PreparedFileHttpUrl(url=resolved_uri.url)
                case ResolvedPipelexStorage() as resolved_uri if is_storage_uri_enabled:
                    prepared = PreparedFileStorageUri(storage_uri=resolved_uri.storage_uri)
                case ResolvedBase64DataUrl() as resolved_uri:
                    # A data URL already holds the base64 the backend takes, so it is never decoded to be encoded again.
                    prepared = PreparedFileBase64(
                        base64_data=resolved_uri.base64_data,
                        file_type=detect_file_type_from_base64(resolved_uri.base64_data),
                    )
                case ResolvedHttpUrl() | ResolvedLocalPath() | ResolvedPipelexStorage():
                    prepared = _base64_of(raw_bytes=await _load_counted_image_bytes(prompt_image=prompt_image))

    return prepared


async def prep_prompt_images(
    prompt_images: list[PromptImage],
    *,
    is_http_url_enabled: bool,
    is_storage_uri_enabled: bool = False,
) -> list[PreparedFile]:
    """Prepare multiple prompt images in parallel.

    Args:
        prompt_images: List of input prompt images
        is_http_url_enabled: Whether to pass HTTP URLs directly to the LLM
        is_storage_uri_enabled: Whether to keep `pipelex-storage://` URIs as they are, for a backend that reads the storage itself

    Returns:
        List of PreparedFile instances ready for the LLM API
    """
    # A bounded number at a time, so a prompt holding many images does not open as many reads at once, and the images
    # loaded count against the inference call's budget, one past it stopping the reads still to come.
    prepare_factories: list[Callable[[], Awaitable[PreparedFile]]] = [
        partial(
            prepare_prompt_image,
            prompt_image=prompt_image,
            is_http_url_enabled=is_http_url_enabled,
            is_storage_uri_enabled=is_storage_uri_enabled,
        )
        for prompt_image in prompt_images
    ]
    with scoped_prompt_media_budget():
        return await gather_bounded(prepare_factories, max_concurrency=MAX_CONCURRENT_URI_READS)


async def prepare_prompt_image_as_base64(prompt_image: PromptImage) -> PreparedFileBase64:
    """Prepare a prompt image, always returning base64-encoded data.

    This variant always fetches HTTP URLs and converts everything to base64.
    Use this when the LLM API doesn't support HTTP URLs directly.

    Args:
        prompt_image: The input prompt image (URI, base64, or binary)

    Returns:
        A PreparedFileBase64 ready for the LLM API
    """
    match prompt_image:
        case PromptImageBase64():
            return PreparedFileBase64(
                base64_data=prompt_image.base64_data,
                file_type=prompt_image.get_file_type(),
            )

        case PromptImageBinary():
            base64_data = base64.b64encode(prompt_image.raw_bytes).decode("ascii")
            return PreparedFileBase64(
                base64_data=base64_data,
                file_type=prompt_image.get_file_type(),
            )

        case PromptImageUri():
            match prompt_image.resolved:
                case ResolvedBase64DataUrl() as resolved_uri:
                    return PreparedFileBase64(
                        base64_data=resolved_uri.base64_data,
                        file_type=detect_file_type_from_base64(resolved_uri.base64_data),
                    )
                case ResolvedHttpUrl() | ResolvedLocalPath() | ResolvedPipelexStorage():
                    return _base64_of(raw_bytes=await _load_counted_image_bytes(prompt_image=prompt_image))


async def _load_counted_image_bytes(*, prompt_image: PromptImageUri) -> bytes:
    """Load an image held as a URI to send it inline, counted against the inference call's `max_prompt_media_bytes`.

    Raises:
        PromptMediaBudgetError: The call's images and documents, this one included, pass the budget.
    """
    input_name = prompt_image.input_name
    storage_provider = get_storage_provider() if isinstance(prompt_image.resolved, ResolvedPipelexStorage) else None
    return await load_counted_prompt_file(
        uri=prompt_image.uri,
        storage_provider=storage_provider,
        budget=prompt_media_max_bytes(),
        file_max_bytes=fetch_max_bytes(),
        position=f"an image of '{input_name}'" if input_name else "an image",
        input_name=input_name,
    )


def _base64_of(*, raw_bytes: bytes) -> PreparedFileBase64:
    """A loaded image's file as the base64 a backend takes, its type read from its bytes."""
    return PreparedFileBase64(base64_data=base64.b64encode(raw_bytes).decode("ascii"), file_type=detect_file_type_from_bytes(raw_bytes))


async def load_prompt_image_bytes(*, prompt_image: PromptImage, max_bytes: int | None = None) -> bytes:
    """Load a prompt image's file bytes, whatever form it is held in, for a backend that takes an image as its raw file.

    An image held as a URI is read by :func:`load_bytes_from_any_uri` under ``max_bytes``, the largest file that
    backend takes, so one past it is refused by its size, or as its fetch streams, rather than held whole. An image
    already held as bytes or base64 is returned as it is, for the backend's own check to judge.

    Raises:
        UriContentTooLargeError: A stored object, a local file or a data URL is past ``max_bytes``.
        RemoteFileTooLargeError: An HTTP image is past ``max_bytes``, or past the runtime's fetch cap.
    """
    match prompt_image:
        case PromptImageBase64():
            return prompt_image.get_decoded_bytes()
        case PromptImageBinary():
            return prompt_image.raw_bytes
        case PromptImageUri():
            storage_provider = get_storage_provider() if isinstance(prompt_image.resolved, ResolvedPipelexStorage) else None
            return await load_bytes_from_any_uri(
                prompt_image.uri, storage_provider=storage_provider, max_bytes=max_bytes, input_name=prompt_image.input_name
            )
