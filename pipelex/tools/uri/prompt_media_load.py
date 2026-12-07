"""Loading the images and documents one inference call sends inline, each counted against the call's `max_prompt_media_bytes`.

The budget and its tally live in :mod:`pipelex.tools.uri.prompt_media_budget`, which the inference workers import to
open a call's scope; this loader stays apart from it, so a worker does not import the URI readers.
"""

from pipelex.tools.storage.storage_provider_abstract import StorageProviderAbstract
from pipelex.tools.uri.exceptions import UriContentTooLargeError
from pipelex.tools.uri.prompt_media_budget import scoped_prompt_media_budget
from pipelex.tools.uri.resolved_uri import ResolvedHttpUrl
from pipelex.tools.uri.uri_bytes import load_bytes_from_any_uri
from pipelex.tools.uri.uri_resolver import resolve_uri


async def load_counted_prompt_file(
    *,
    uri: str,
    storage_provider: StorageProviderAbstract | None,
    budget: int,
    position: str,
    input_name: str | None,
) -> bytes:
    """Load a file an inference call sends inline, counted against the call's tally, or on its own outside every call's scope.

    A stored object or a local file is read under what ``budget`` has left once the call's files read so far are
    counted, so one past it is refused by its size, as far as its storage allows, rather than read whole. An http(s)
    file is fetched under `[runtime.network] max_fetch_bytes`.

    Raises:
        PromptMediaBudgetError: The call's files, this one included, hold more than ``budget`` bytes.
        RemoteFileTooLargeError: An http(s) file is past `[runtime.network] max_fetch_bytes`.
    """
    with scoped_prompt_media_budget() as tally:
        max_bytes = None if isinstance(resolve_uri(uri), ResolvedHttpUrl) else max(0, budget - tally.loaded)
        try:
            raw_bytes = await load_bytes_from_any_uri(uri, storage_provider=storage_provider, max_bytes=max_bytes, input_name=input_name)
        except UriContentTooLargeError as exc:
            raise tally.refusal(size=tally.loaded + exc.size, budget=budget, position=position, input_name=input_name) from exc
        tally.charge(nb_bytes=len(raw_bytes), budget=budget, position=position, input_name=input_name)
        return raw_bytes
