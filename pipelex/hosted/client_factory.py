"""The one place pipelex builds a client for the hosted Pipelex API.

The client is pipelex-sdk's `PipelexAPIClient`, which resolves its own key and base URL: the key from
`PIPELEX_API_KEY`, the base URL from the argument, then `PIPELEX_BASE_URL`, then `https://api.pipelex.com`. The
runtime loads `~/.pipelex/.env` and then, in a trusted folder, `./.env` into the environment when `pipelex.system.environment` is first
imported, which this module does, so a key saved there reaches the client with nothing exported.
"""

from urllib.parse import urlsplit, urlunsplit

from mthds.protocol.exceptions import PipelineRequestError
from pipelex_sdk.client import DEFAULT_API_BASE_URL, PipelexAPIClient
from pipelex_sdk.user_agent import AppInfo

from pipelex.hosted.exceptions import HostedBaseUrlError
from pipelex.system.environment import get_optional_env
from pipelex.tools.misc.package_utils import get_package_version

#: The variable holding the Pipelex API key (`plx_sk_…`), read by the SDK.
PIPELEX_API_KEY_ENV_KEY = "PIPELEX_API_KEY"
#: The variable overriding the hosted API's origin, read by the SDK when no `--base-url` is given.
PIPELEX_BASE_URL_ENV_KEY = "PIPELEX_BASE_URL"
#: The origin a hosted run goes to when neither `--base-url` nor `PIPELEX_BASE_URL` names another.
HOSTED_API_DEFAULT_BASE_URL = DEFAULT_API_BASE_URL
#: The name the `pipelex` and `pipelex-agent` CLIs give themselves in the `User-Agent` of every hosted request: the
#: client-identification registry's token for them, which the hosted plane counts on its `cli` surface.
CLI_APP_NAME = "pipelex-cli"


def redact_url_for_display(*, url: str) -> str:
    """A URL as a message may show it: its scheme, host, port and path, never its credentials, query or fragment.

    Userinfo becomes `***@`, and a query or a fragment becomes `?…` or `#…`, so the reader still sees what made the URL
    unfit without the secrets it may carry, a password or a token in a query. A value that does not parse as a URL
    is not shown at all.
    """
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return "<a value that does not parse as a URL>"
    if not parts.netloc and "@" in url:
        # Without `//`, urlsplit reads userinfo as a scheme plus a path (`user:secret@host` is scheme `user`), so the
        # credentials would pass through whole: show only what follows the last `@`, its query and fragment dropped.
        after_userinfo = url.rsplit("@", 1)[1]
        return "***@" + after_userinfo.split("?", 1)[0].split("#", 1)[0]
    host = parts.hostname or ""
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc = f"{netloc}:{port}"
    if parts.username is not None or parts.password is not None:
        netloc = f"***@{netloc}"
    shown = urlunsplit((parts.scheme, netloc, parts.path, "", ""))
    if parts.query:
        shown += "?…"
    if parts.fragment:
        shown += "#…"
    return shown


def make_hosted_client(*, base_url: str | None = None, api_key: str | None = None, app_name: str | None = CLI_APP_NAME) -> PipelexAPIClient:
    """Build a hosted API client, the key and the base URL left to the SDK's own resolution.

    Args:
        base_url: The origin to call, `scheme://host[:port]`, as `--base-url` gives it. `None` lets the SDK read
            `PIPELEX_BASE_URL`, then fall back to the hosted API.
        api_key: The key to send instead of `PIPELEX_API_KEY`, for `pipelex login` checking a key it has not saved
            yet. `None` lets the SDK read `PIPELEX_API_KEY`.
        app_name: The name the client gives itself in its `User-Agent`: the CLIs', or None for library code,
            which the registry gives no name, so that the client identifies itself as the SDK alone.

    Returns:
        A client not yet started: use it as an async context manager.

    Raises:
        HostedBaseUrlError: If the base URL is not host-only, naming the setting it came from.
    """
    app_info = AppInfo(name=app_name, version=get_package_version()) if app_name is not None else None
    try:
        return PipelexAPIClient(api_key=api_key, base_url=base_url, app_info=app_info)
    except PipelineRequestError:
        # The SDK's constructor raises this for one reason only: a base URL that is not an origin.
        source = "--base-url" if base_url is not None else PIPELEX_BASE_URL_ENV_KEY
        given = base_url if base_url is not None else get_optional_env(PIPELEX_BASE_URL_ENV_KEY) or ""
        msg = (
            f"The hosted API base URL from {source} is not an origin: {redact_url_for_display(url=given)!r}. "
            "Give scheme://host[:port], with http or https and no path, query or credentials, such as https://api.pipelex.com."
        )
        # Not chained: the SDK's message quotes the rejected value whole, credentials included, and a traceback prints it.
        raise HostedBaseUrlError(msg).with_params(setting=source) from None
