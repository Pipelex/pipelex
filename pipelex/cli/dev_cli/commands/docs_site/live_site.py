"""The published site as its readers get it, compared with what should be online.

A deployment pushes a branch, and GitHub publishes it afterwards, in a run of its own whose failure reaches nobody. So
nothing here asks GitHub whether it published: the live site itself says which deployment it serves.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError

from pipelex.cli.dev_cli.commands.docs_site.exceptions import DocsSiteError
from pipelex.cli.dev_cli.commands.docs_site.retention import LATEST_ALIAS, PublishedVersion, parse_version, version_with_alias
from pipelex.cli.dev_cli.commands.docs_site.site_branch import STAMP_FILE, VERSIONS_FILE, DeploymentStamp, parse_stamp, parse_versions

SITE_URL = "https://docs.pipelex.com"
PYPI_URL = "https://pypi.org/pypi/pipelex/json"

REQUEST_TIMEOUT_SECONDS = 30
HTTP_NOT_FOUND = 404
REQUEST_ATTEMPTS = 3
RETRY_DELAY_SECONDS = 10
POLL_INTERVAL_SECONDS = 15
#: Longer than the ten minutes GitHub gives a Pages deployment.
PUBLICATION_TIMEOUT_SECONDS = 1200
#: What was released or pushed more recently may still be on its way, so the daily check leaves it alone.
PUBLICATION_ALLOWANCE = timedelta(hours=2)


class ReleasedPackage(BaseModel):
    """The newest stable release on PyPI."""

    model_config = ConfigDict(frozen=True)

    version: str
    released_at: datetime


class SiteReading(BaseModel):
    """Everything the daily check compares, read at one moment."""

    model_config = ConfigDict(frozen=True)

    now: datetime
    live_versions: list[PublishedVersion]
    live_stamp: DeploymentStamp | None
    branch_stamp: DeploymentStamp | None
    branch_pushed_at: datetime
    branch_size: int
    released: ReleasedPackage


def _get(*, client: httpx.Client, url: str) -> httpx.Response:
    """Read a URL, past any cache: GitHub Pages serves a file for ten minutes after it changed."""
    try:
        return client.get(url, params={"fresh": uuid4().hex}, follow_redirects=True, timeout=REQUEST_TIMEOUT_SECONDS)
    except httpx.HTTPError as exc:
        msg = f"{url} does not answer: {exc}"
        raise DocsSiteError(msg) from exc


def _find_text(*, client: httpx.Client, url: str, attempts: int) -> str | None:
    """Read a URL, trying again when it does not answer, or None when the site has no such page."""
    fault = ""
    for attempt in range(attempts):
        if attempt:
            time.sleep(RETRY_DELAY_SECONDS)
        try:
            response = _get(client=client, url=url)
        except DocsSiteError as exc:
            fault = str(exc)
            continue
        if response.is_success:
            return response.text
        if response.status_code == HTTP_NOT_FOUND:
            return None
        fault = f"{url} answers {response.status_code}"
    raise DocsSiteError(fault)


def _get_text(*, client: httpx.Client, url: str) -> str:
    """Read a URL that must exist."""
    text = _find_text(client=client, url=url, attempts=REQUEST_ATTEMPTS)
    if text is None:
        msg = f"{url} answers {HTTP_NOT_FOUND}"
        raise DocsSiteError(msg)
    return text


def fetch_live_versions(*, client: httpx.Client) -> list[PublishedVersion]:
    """The versions the live site lists."""
    url = f"{SITE_URL}/{VERSIONS_FILE}"
    return parse_versions(text=_get_text(client=client, url=url), source=url)


def fetch_live_stamp(*, client: httpx.Client, attempts: int = REQUEST_ATTEMPTS) -> DeploymentStamp | None:
    """The deployment the live site serves, or None when it serves one that carries no stamp."""
    url = f"{SITE_URL}/{STAMP_FILE}"
    text = _find_text(client=client, url=url, attempts=attempts)
    return None if text is None else parse_stamp(text=text, source=url)


def fetch_released_package(*, client: httpx.Client) -> ReleasedPackage:
    """The newest stable release PyPI serves."""
    text = _get_text(client=client, url=PYPI_URL)
    try:
        document: dict[str, Any] = httpx.Response(200, text=text).json()
        return ReleasedPackage(version=document["info"]["version"], released_at=document["urls"][0]["upload_time_iso_8601"])
    except (ValueError, KeyError, IndexError, TypeError, ValidationError) as exc:
        msg = f"{PYPI_URL} cannot be read: {exc}"
        raise DocsSiteError(msg) from exc


def wait_until_published(*, client: httpx.Client, expected: DeploymentStamp, timeout_seconds: int) -> None:
    """Wait until the live site serves a deployment and its alias's home page answers.

    Raises:
        DocsSiteError: When the site does not serve it in time, naming what it served last.
    """
    deadline = time.monotonic() + timeout_seconds
    while True:
        try:
            live = fetch_live_stamp(client=client, attempts=1)
            fault = f"the site serves {_describe(stamp=live)}"
            if live == expected:
                home_url = f"{SITE_URL}/{expected.alias}/"
                home = _get(client=client, url=home_url)
                if home.is_success:
                    return
                fault = f"{home_url} answers {home.status_code}"
        except DocsSiteError as exc:
            fault = str(exc)
        if time.monotonic() + POLL_INTERVAL_SECONDS > deadline:
            msg = f"{_describe(stamp=expected)} is not online after {timeout_seconds}s: {fault}"
            raise DocsSiteError(msg)
        time.sleep(POLL_INTERVAL_SECONDS)


def find_faults(*, reading: SiteReading, budget: int) -> list[str]:
    """What the daily check finds wrong with the site, one sentence each."""
    faults: list[str] = []
    live_latest = version_with_alias(versions=reading.live_versions, alias=LATEST_ALIAS)
    if live_latest is None:
        faults.append(f"The live site lists no '{LATEST_ALIAS}' version.")
    elif (
        parse_version(version=live_latest) < parse_version(version=reading.released.version)
        and reading.now - reading.released.released_at > PUBLICATION_ALLOWANCE
    ):
        faults.append(f"The live site serves {live_latest} as '{LATEST_ALIAS}', while PyPI has {reading.released.version}.")

    # The branch carries no stamp until the first deployment that writes one.
    if (
        reading.branch_stamp is not None
        and reading.live_stamp != reading.branch_stamp
        and reading.now - reading.branch_pushed_at > PUBLICATION_ALLOWANCE
    ):
        faults.append(
            f"GitHub Pages has not published the site's branch: it holds {_describe(stamp=reading.branch_stamp)}, "
            f"and the live site serves {_describe(stamp=reading.live_stamp)}."
        )

    if reading.branch_size > budget:
        faults.append(f"The site takes {format_size(size=reading.branch_size)}, over its budget of {format_size(size=budget)}.")
    return faults


def format_size(*, size: int) -> str:
    """A size in megabytes, the unit GitHub states its limit in."""
    return f"{size / 1_000_000:.0f} MB"


def _describe(*, stamp: DeploymentStamp | None) -> str:
    if stamp is None:
        return "a deployment that carries no stamp"
    return f"{stamp.version} ({stamp.alias}, deployment {stamp.deployment})"
