"""The commands that keep the documentation site small enough to be published, and tell when it is not published."""

from __future__ import annotations

from datetime import UTC, datetime
from operator import itemgetter
from pathlib import Path

import httpx
import typer

from pipelex.cli.dev_cli.commands.docs_site.exceptions import DocsSiteError
from pipelex.cli.dev_cli.commands.docs_site.live_site import (
    SITE_URL,
    SiteReading,
    fetch_live_stamp,
    fetch_live_versions,
    fetch_released_package,
    find_faults,
    format_size,
    wait_until_published,
)
from pipelex.cli.dev_cli.commands.docs_site.retention import SITE_BUDGET_BYTES, find_newer_version, plan_retention
from pipelex.cli.dev_cli.commands.docs_site.site_branch import (
    SITE_BRANCH,
    STAMP_FILE,
    DeploymentStamp,
    delete_versions,
    measure_site,
    read_pushed_at,
    read_stamp,
    read_versions,
)
from pipelex.runtime_hub import get_console


def _print_line(*, line: str) -> None:
    get_console().print(line, markup=False, highlight=False, soft_wrap=True)


def _fail(*, heading: str, faults: list[str]) -> typer.Exit:
    get_console().print(f"[bold red]{heading}[/bold red]")
    for fault in faults:
        _print_line(line=f"  - {fault}")
    return typer.Exit(1)


def docs_site_check_version_cmd(*, version: str, alias: str, ref: str) -> None:
    """Refuse to deploy a version older than what its alias serves, before anything is built."""
    try:
        newer = find_newer_version(versions=read_versions(repo_root=Path.cwd(), ref=ref), version=version, alias=alias)
    except DocsSiteError as exc:
        raise _fail(heading="The published versions of the documentation could not be read:", faults=[str(exc)]) from exc
    if newer is not None:
        raise _fail(
            heading=f"The documentation of {version} must not be deployed as '{alias}':",
            faults=[f"the site already serves {newer}. To deploy the current release again, dispatch deploy-docs.yml from main."],
        )
    _print_line(line=f"{version} can be deployed as '{alias}'")


def docs_site_prune_cmd() -> None:
    """Remove from the local branch the versions that no longer stay online."""
    repo_root = Path.cwd()
    try:
        sizes = measure_site(repo_root=repo_root, ref=SITE_BRANCH)
        plan = plan_retention(
            versions=read_versions(repo_root=repo_root, ref=SITE_BRANCH),
            version_sizes=sizes.by_version,
            site_size=sizes.total,
        )
        if plan.removed:
            delete_versions(repo_root=repo_root, versions=plan.removed)
    except DocsSiteError as exc:
        raise _fail(heading="The old versions of the documentation were not removed:", faults=[str(exc)]) from exc
    _print_line(line=f"Kept: {', '.join(plan.kept)}")
    _print_line(line=f"Removed: {', '.join(plan.removed) or 'none'}")
    _print_line(line=f"The site goes from {format_size(size=sizes.total)} to {format_size(size=plan.size_after)}")


def docs_site_stamp_cmd(*, site_root: Path, stamp: DeploymentStamp) -> None:
    """Write at the root of the site which deployment it is."""
    (site_root / STAMP_FILE).write_text(stamp.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")


def docs_site_check_size_cmd() -> None:
    """Refuse a local branch over the budget, before it is pushed."""
    try:
        sizes = measure_site(repo_root=Path.cwd(), ref=SITE_BRANCH)
    except DocsSiteError as exc:
        raise _fail(heading="The documentation site could not be measured:", faults=[str(exc)]) from exc
    summary = f"The documentation site takes {format_size(size=sizes.total)} of its {format_size(size=SITE_BUDGET_BYTES)}"
    if sizes.total > SITE_BUDGET_BYTES:
        largest = sorted(sizes.by_version.items(), key=itemgetter(1), reverse=True)
        faults = [f"{version}: {format_size(size=size)}" for version, size in largest]
        raise _fail(heading=f"{summary}, so it must not be pushed. Its versions, aliases counted:", faults=faults)
    _print_line(line=summary)


def docs_site_verify_cmd(*, timeout_seconds: int) -> None:
    """Wait until the live site serves the deployment the local branch holds."""
    try:
        expected = read_stamp(repo_root=Path.cwd(), ref=SITE_BRANCH)
        if expected is None:
            msg = f"{SITE_BRANCH} holds no {STAMP_FILE}, so its publication cannot be recognised"
            raise DocsSiteError(msg)
        with httpx.Client() as client:
            wait_until_published(client=client, expected=expected, timeout_seconds=timeout_seconds)
    except DocsSiteError as exc:
        raise _fail(heading="The documentation was pushed but is not published:", faults=[str(exc)]) from exc
    _print_line(line=f"{SITE_URL}/{expected.alias}/ serves {expected.version}")


def docs_site_check_cmd(*, ref: str) -> None:
    """Compare the live site with PyPI and with its branch."""
    repo_root = Path.cwd()
    try:
        with httpx.Client() as client:
            reading = SiteReading(
                live_versions=fetch_live_versions(client=client),
                live_stamp=fetch_live_stamp(client=client),
                branch_stamp=read_stamp(repo_root=repo_root, ref=ref),
                branch_pushed_at=read_pushed_at(repo_root=repo_root, ref=ref),
                branch_size=measure_site(repo_root=repo_root, ref=ref).total,
                released=fetch_released_package(client=client),
                now=datetime.now(tz=UTC),
            )
        faults = find_faults(reading=reading, budget=SITE_BUDGET_BYTES)
    except DocsSiteError as exc:
        raise _fail(heading="The documentation site could not be checked:", faults=[str(exc)]) from exc
    if faults:
        raise _fail(heading="The documentation site is not as it should be:", faults=faults)
    _print_line(
        line=f"The documentation site is up to date: PyPI has {reading.released.version}, the site takes {format_size(size=reading.branch_size)}"
    )
