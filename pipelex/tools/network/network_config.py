from typing import Annotated

from pydantic import Field

from pipelex.system.configuration.config_model import ConfigModel


class NetworkConfig(ConfigModel):
    """Outbound network posture of the runtime.

    ``is_fetch_ssrf_guard_enabled`` decides whether fetching the bytes behind a URL a value carries
    (a document, an image, a provider's generated file) goes through the SSRF guard, which refuses
    every destination and redirect hop that is not a globally routable address. It is on by default;
    a self-hosted deployment that reads documents from an intranet host, or whose only way out is an
    HTTP proxy, turns it off. Webhook delivery is guarded regardless of this switch.

    ``max_fetch_bytes`` is the most bytes such a fetch reads, counted after the body is decoded, the
    compressed bytes of a compressed body being held to the cap plus a small margin: a response whose
    ``Content-Length`` declares more than its bound is refused before its body is read, and one that
    keeps coming is cut off once it passes it. A caller with a limit of its own,
    such as the document conversion's ``max_source_bytes``, passes it, and the smaller of the two
    applies: a caller can tighten the cap, never loosen it.

    ``max_run_url_text_bytes`` is the most bytes of text one run loads from the URLs its ``Text``,
    ``Markdown``, ``Html`` and ``JSON`` values carry, all of them together: each read is capped by
    ``max_fetch_bytes`` and by what the run has left, and a text past that is refused as too large.

    ``max_prompt_media_bytes`` is the most bytes of the images and documents one inference call loads,
    from storage, a local file or an http(s) URL, to send its model inline, all of them together: each
    file is read under ``max_fetch_bytes``, and the call is refused as too large once the files it has
    read pass this total.

    ``name_resolution_threads`` is the size of the thread pool every outbound host name is resolved
    on, a pool of its own so that a name whose servers stall holds one of its threads and never one
    of the event loop's default executor, which storage reads and worker-thread work share.
    ``name_resolution_timeout_seconds`` is the longest one resolution may take, waiting for a free
    thread included, whatever the request's own connect timeout allows.
    """

    is_fetch_ssrf_guard_enabled: bool
    max_fetch_bytes: Annotated[int, Field(ge=1)]
    max_run_url_text_bytes: Annotated[int, Field(ge=1)]
    max_prompt_media_bytes: Annotated[int, Field(ge=1)]
    name_resolution_threads: Annotated[int, Field(ge=1)]
    name_resolution_timeout_seconds: Annotated[float, Field(gt=0)]
