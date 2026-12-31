from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import httpx
import pytest

from pipelex.cli.dev_cli.commands.docs_site import live_site
from pipelex.cli.dev_cli.commands.docs_site.exceptions import DocsSiteError
from pipelex.cli.dev_cli.commands.docs_site.live_site import (
    ReleasedPackage,
    SiteReading,
    fetch_live_stamp,
    fetch_live_versions,
    fetch_released_package,
    find_faults,
    wait_until_published,
)
from pipelex.cli.dev_cli.commands.docs_site.retention import PublishedVersion
from pipelex.cli.dev_cli.commands.docs_site.site_branch import DeploymentStamp

if TYPE_CHECKING:
    from collections.abc import Callable

    from pytest_mock import MockerFixture

NOW = datetime(2026, 12, 31, 12, tzinfo=UTC)
LONG_AGO = NOW - timedelta(days=1)
JUST_NOW = NOW - timedelta(minutes=30)
BUDGET = 1_000_000
OLD_STAMP = DeploymentStamp(version="0.10.0", alias="latest", commit="abc", deployment="1-1")
NEW_STAMP = DeploymentStamp(version="0.11.0", alias="latest", commit="def", deployment="2-1")


def _reading(
    *,
    live: str = "0.11.0",
    released_at: datetime = LONG_AGO,
    live_stamp: DeploymentStamp | None = NEW_STAMP,
    branch_stamp: DeploymentStamp | None = NEW_STAMP,
    pushed_at: datetime = LONG_AGO,
    size: int = BUDGET,
    alias: str = "latest",
) -> SiteReading:
    return SiteReading(
        now=NOW,
        live_versions=[PublishedVersion(version=live, aliases=[alias])],
        live_stamp=live_stamp,
        branch_stamp=branch_stamp,
        branch_pushed_at=pushed_at,
        branch_size=size,
        released=ReleasedPackage(version="0.11.0", released_at=released_at),
    )


def _client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


class FakeClock:
    """A clock that only sleeping moves, so that waiting takes no time."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(mocker: MockerFixture) -> FakeClock:
    fake_clock = FakeClock()
    mocker.patch.object(live_site, "time", fake_clock)
    return fake_clock


class TestDocsSiteLive:
    @pytest.mark.parametrize(
        ("topic", "reading"),
        [
            ("up to date", _reading()),
            ("released too recently to judge", _reading(live="0.10.0", released_at=JUST_NOW)),
            ("pushed too recently to judge", _reading(live_stamp=OLD_STAMP, pushed_at=JUST_NOW)),
            ("no deployment has stamped the branch yet", _reading(live_stamp=None, branch_stamp=None)),
            ("the live site is stamped and the branch is not", _reading(branch_stamp=None)),
            ("the site is ahead of PyPI", _reading(live="0.12.0")),
        ],
    )
    def test_no_fault(self, topic: str, reading: SiteReading):
        assert find_faults(reading=reading, budget=BUDGET) == [], topic

    @pytest.mark.parametrize(
        ("reading", "fault"),
        [
            (_reading(live="0.10.0"), "The live site serves 0.10.0 as 'latest', while PyPI has 0.11.0."),
            (_reading(alias="pre-release"), "The live site lists no 'latest' version."),
            (
                _reading(live_stamp=OLD_STAMP),
                (
                    "GitHub Pages has not published the site's branch: it holds 0.11.0 (latest, deployment 2-1), "
                    "and the live site serves 0.10.0 (latest, deployment 1-1)."
                ),
            ),
            (
                _reading(live_stamp=None),
                (
                    "GitHub Pages has not published the site's branch: it holds 0.11.0 (latest, deployment 2-1), "
                    "and the live site serves a deployment that carries no stamp."
                ),
            ),
            (_reading(size=2 * BUDGET), "The site takes 2 MB, over its budget of 1 MB."),
        ],
    )
    def test_each_fault_is_named(self, reading: SiteReading, fault: str):
        assert find_faults(reading=reading, budget=BUDGET) == [fault]

    def test_waiting_ends_once_the_site_serves_the_deployment(self, clock: FakeClock):
        stamps = [httpx.Response(404), httpx.Response(503), httpx.Response(200, text=OLD_STAMP.model_dump_json())]

        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.params["fresh"]
            if request.url.path == "/published.json":
                return stamps.pop(0) if stamps else httpx.Response(200, text=NEW_STAMP.model_dump_json())
            assert request.url.path == "/latest/"
            return httpx.Response(200)

        wait_until_published(client=_client(handler), expected=NEW_STAMP, timeout_seconds=600)
        assert clock.now == 3 * live_site.POLL_INTERVAL_SECONDS

    @pytest.mark.parametrize(
        ("served", "home_status", "message"),
        [
            (OLD_STAMP, 200, "is not online after 60s: the site serves 0.10.0"),
            (NEW_STAMP, 404, "/latest/ answers 404"),
        ],
    )
    def test_waiting_fails_when_the_site_never_serves_it(self, clock: FakeClock, served: DeploymentStamp, home_status: int, message: str):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/published.json":
                return httpx.Response(200, text=served.model_dump_json())
            return httpx.Response(home_status)

        with pytest.raises(DocsSiteError, match=message):
            wait_until_published(client=_client(handler), expected=NEW_STAMP, timeout_seconds=60)
        assert clock.now <= 60

    @pytest.mark.usefixtures("clock")
    def test_a_site_that_does_not_answer_is_a_fault(self):
        def refuse(request: httpx.Request) -> httpx.Response:
            msg = "refused"
            raise httpx.ConnectError(msg, request=request)

        with pytest.raises(DocsSiteError, match="does not answer: refused"):
            fetch_live_versions(client=_client(refuse))
        with pytest.raises(DocsSiteError, match="answers 500"):
            fetch_live_versions(client=_client(lambda _: httpx.Response(500)))

    def test_a_passing_failure_is_tried_again(self, clock: FakeClock):
        answers = [httpx.Response(503), httpx.Response(503), httpx.Response(200, text=NEW_STAMP.model_dump_json())]
        assert fetch_live_stamp(client=_client(lambda _: answers.pop(0))) == NEW_STAMP
        assert clock.now == 2 * live_site.RETRY_DELAY_SECONDS

    def test_a_site_without_a_stamp_is_not_a_failure(self, clock: FakeClock):
        assert fetch_live_stamp(client=_client(lambda _: httpx.Response(404))) is None
        assert clock.now == 0

    @pytest.mark.usefixtures("clock")
    def test_the_newest_release_is_read_from_pypi(self):
        document = {"info": {"version": "0.11.0"}, "urls": [{"upload_time_iso_8601": "2026-12-30T12:00:00.000000Z"}]}
        released = fetch_released_package(client=_client(lambda _: httpx.Response(200, json=document)))
        assert released == ReleasedPackage(version="0.11.0", released_at=LONG_AGO)
        with pytest.raises(DocsSiteError, match="cannot be read"):
            fetch_released_package(client=_client(lambda _: httpx.Response(200, json={"info": {}})))
