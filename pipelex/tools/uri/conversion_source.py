"""The bytes of a file a conversion reads, refused past the conversion's own size before they are all read, wherever the source allows it.

The conversions the runtime runs on a step's input, an Office file's into a PDF and a recording's into another format,
read their source the same way, so this is their one reader:

- **A source in storage** is read under `max_source_bytes`: sized first and refused unread where the provider sizes an
  object without reading it, and checked again once read, so an object that grows between the two, or a provider that
  under-reports its size, is still refused.
- **A source at an http(s) URL** is fetched under `max_source_bytes`, or under the fetch's own cap,
  `[runtime.network] max_fetch_bytes`, when it is smaller: a declared length past it is refused before the body is
  read, and a body that passes it is stopped as it streams. The refusal names the limit that applied, in the unit of
  the bound that fired, compressed bytes for a compressed body, and the setting that set it.
- **A local path or a data URL** is read under `max_source_bytes`, refused by its size before it is read.

Each conversion words the refusal as its own error, made by the factory it passes, so a caller reads one code,
`input.too_large`, whichever reader refused. When the conversion's own limit applied, its advice names the
conversion's setting, never the fetch's.
"""

from typing import NamedTuple, Protocol

from pipelex.cogt.inference.error_classification import UserAction, UserActionKind
from pipelex.config import fetch_max_bytes
from pipelex.system.exceptions import ToolError
from pipelex.tools.misc.exceptions import RemoteFileSizeBound, RemoteFileTooLargeError
from pipelex.tools.misc.file_fetch_utils import fetching_for_input
from pipelex.tools.storage.storage_provider_abstract import StorageProviderAbstract
from pipelex.tools.uri.exceptions import UriContentTooLargeError
from pipelex.tools.uri.resolved_uri import ResolvedBase64DataUrl, ResolvedHttpUrl, ResolvedLocalPath, ResolvedPipelexStorage
from pipelex.tools.uri.uri_bytes import load_bytes_from_any_uri
from pipelex.tools.uri.uri_resolver import resolve_uri

# The setting that caps a fetch, named in the advice and the message of a refusal the fetch's own cap decided.
MAX_FETCH_BYTES_SETTING = "[runtime.network] max_fetch_bytes"


class ConversionSourceTerms(NamedTuple):
    """How a conversion's refusals word its source: what the source is, what reads it, and the setting of its limit."""

    # What the source is, such as `file` or `recording`.
    subject: str
    # What reads it, such as `a conversion to PDF`.
    conversion: str
    # The setting of the conversion's own limit, such as `[runtime.document_conversion] max_source_bytes`.
    max_source_bytes_setting: str


class ConversionTooLargeFactory(Protocol):
    """Makes a conversion's own refusal of a source past a limit, in bytes, naming the input it came from."""

    def __call__(self, *, msg: str, limit: int, size: int) -> ToolError: ...


async def load_conversion_source(
    *,
    source_uri: str,
    storage_provider: StorageProviderAbstract,
    max_source_bytes: int,
    input_name: str | None,
    terms: ConversionSourceTerms,
    too_large: ConversionTooLargeFactory,
) -> bytes:
    """The bytes of the source a conversion reads, refused past `max_source_bytes` before they are all read where the source allows it.

    Raises:
        ToolError: The error `too_large` makes, when the source is past the limit that applied.
        RemoteFileFetchError: The source could not be fetched.
    """
    match resolve_uri(source_uri):
        case ResolvedPipelexStorage() as resolved_storage:
            # The capped read sizes the object unread where the provider can, and checks what it read against the cap
            # again, since a provider can under-report a size and an object can grow between the sizing and the read.
            capped = await storage_provider.load_with_metadata_capped(resolved_storage.storage_uri, max_bytes=max_source_bytes)
            if capped.stored is None:
                size_wording = f"{capped.size} bytes" if capped.is_size_exact else f"over {max_source_bytes} bytes"
                msg = f"The {terms.subject} is {size_wording}, past the {max_source_bytes} bytes {terms.conversion} takes: it was not read."
                raise _with_conversion_advice(refusal=too_large(msg=msg, limit=max_source_bytes, size=capped.size), terms=terms)
            return capped.stored.data
        case ResolvedHttpUrl():
            return await _load_url_source(
                source_uri=source_uri, max_source_bytes=max_source_bytes, input_name=input_name, terms=terms, too_large=too_large
            )
        case ResolvedLocalPath() | ResolvedBase64DataUrl():
            # Neither is fetched: a local path is read under the run's read scope, and a data URL arrives inside the
            # request, which the server bounds; either is refused by its size before it is read.
            try:
                return await load_bytes_from_any_uri(source_uri, max_bytes=max_source_bytes)
            except UriContentTooLargeError as exc:
                msg = f"The {terms.subject} is {exc.size} bytes, past the {exc.limit} bytes {terms.conversion} takes: it was not converted."
                raise _with_conversion_advice(refusal=too_large(msg=msg, limit=exc.limit, size=exc.size), terms=terms) from exc


async def _load_url_source(
    *, source_uri: str, max_source_bytes: int, input_name: str | None, terms: ConversionSourceTerms, too_large: ConversionTooLargeFactory
) -> bytes:
    """The bytes of a source at a URL, fetched under the smaller of `max_source_bytes` and the fetch's own cap.

    The refusal reads as the conversion's own, as a source in storage past the limit does, with the limit that applied,
    in the unit of the bound that fired, and its advice names the setting that set that limit.

    Raises:
        ToolError: The error `too_large` makes, when the source declares, or reaches as it is read, more than the limit.
        RemoteFileFetchError: The source could not be fetched.
    """
    try:
        with fetching_for_input(input_name=input_name):
            return await load_bytes_from_any_uri(source_uri, max_bytes=max_source_bytes)
    except RemoteFileTooLargeError as exc:
        # The fetch applied the smaller of the two caps, the conversion's own when they are equal.
        is_conversion_cap = max_source_bytes <= fetch_max_bytes()
        setting = terms.max_source_bytes_setting if is_conversion_cap else MAX_FETCH_BYTES_SETTING
        match exc.bound:
            case RemoteFileSizeBound.DECODED:
                msg = (
                    f"The {terms.subject} reaches {exc.size} bytes, past the {exc.limit} bytes a fetch for {terms.conversion} reads "
                    f"under {setting}: it was not read in full."
                )
            case RemoteFileSizeBound.COMPRESSED:
                msg = (
                    f"The {terms.subject}'s compressed body reaches {exc.size} bytes, past the {exc.limit} compressed bytes a fetch for "
                    f"{terms.conversion} accepts under {setting}: it was not read in full."
                )
        refusal = too_large(msg=msg, limit=exc.limit, size=exc.size)
        if is_conversion_cap:
            # Left unset, the advice would be the fetch's, which names the other setting.
            refusal = _with_conversion_advice(refusal=refusal, terms=terms)
        raise refusal from exc


def _with_conversion_advice(*, refusal: ToolError, terms: ConversionSourceTerms) -> ToolError:
    """The refusal, advising a smaller source or a higher conversion limit, since the conversion's own limit applied."""
    refusal.user_action = UserAction(
        kind=UserActionKind.CHANGE_INPUT,
        detail=f"Use a smaller {terms.subject}, or raise {terms.max_source_bytes_setting} if you run the runtime yourself.",
    )
    return refusal
