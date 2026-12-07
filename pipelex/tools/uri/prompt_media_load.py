"""Loading the images and documents one inference call sends inline, each counted against the call's `max_prompt_media_bytes`.

The budget and its tally live in :mod:`pipelex.tools.uri.prompt_media_budget`, which the inference workers import to
open a call's scope; this loader stays apart from it, so a worker does not import the URI readers.
"""

from pipelex.tools.misc.exceptions import RemoteFileSizeBound, RemoteFileTooLargeError
from pipelex.tools.storage.storage_provider_abstract import StorageProviderAbstract
from pipelex.tools.uri.exceptions import UriContentTooLargeError
from pipelex.tools.uri.prompt_media_budget import scoped_prompt_media_budget
from pipelex.tools.uri.uri_bytes import load_bytes_from_any_uri


async def load_counted_prompt_file(
    *,
    uri: str,
    storage_provider: StorageProviderAbstract | None,
    budget: int,
    file_max_bytes: int,
    position: str,
    input_name: str | None,
) -> bytes:
    """Load a file an inference call sends inline, counted against the call's tally, or on its own outside every call's scope.

    The read reserves the smaller of ``file_max_bytes``, the runtime's `[runtime.network] max_fetch_bytes`, and what
    ``budget`` has left once the call's files read and in flight are counted, and reads under it, so a file past it is
    refused by its size, as far as its storage or its server tells it, rather than read whole. A file past what the
    budget had left refuses the call; one past ``file_max_bytes`` keeps the refusal of its read.

    Raises:
        PromptMediaBudgetError: The call's files, this one included, hold more than ``budget`` bytes.
        UriContentTooLargeError: A stored object or a local file is past ``file_max_bytes``.
        RemoteFileTooLargeError: An http(s) file is past ``file_max_bytes``.
    """
    with scoped_prompt_media_budget() as tally:
        limit = await tally.reserve(cap=file_max_bytes, budget=budget)
        try:
            raw_bytes = await load_bytes_from_any_uri(uri, storage_provider=storage_provider, max_bytes=limit, input_name=input_name)
        except UriContentTooLargeError as exc:
            if limit >= file_max_bytes:
                raise
            raise tally.refusal(size=tally.loaded + exc.size, budget=budget, position=position, input_name=input_name) from exc
        except RemoteFileTooLargeError as exc:
            if limit >= file_max_bytes or exc.bound != RemoteFileSizeBound.DECODED:
                raise
            raise tally.refusal(size=tally.loaded + exc.size, budget=budget, position=position, input_name=input_name) from exc
        finally:
            tally.settle(reserved=limit)
        tally.charge(nb_bytes=len(raw_bytes), budget=budget, position=position, input_name=input_name)
        return raw_bytes
