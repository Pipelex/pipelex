"""Which versions of the documentation stay online.

``mike`` adds a full copy of the site for every release and removes none, while GitHub Pages stops publishing a
site that has grown too large. Each deployment therefore keeps the version ``latest`` names, the newest patch of
each of the most recent minor versions, and the pre-release while it is newer than ``latest``. The oldest of them
go too when the site would exceed its budget, so that a site whose pages grow keeps fewer old versions rather
than ceasing to publish.
"""

from __future__ import annotations

from packaging.version import InvalidVersion, Version
from pydantic import BaseModel, ConfigDict, Field

from pipelex.cli.dev_cli.commands.docs_site.exceptions import DocsSiteError

LATEST_ALIAS = "latest"
PRE_RELEASE_ALIAS = "pre-release"

#: How many minor versions stay online, each by its newest patch.
KEPT_MINOR_VERSIONS = 10
#: The largest site a deployment publishes, in bytes. GitHub documents a limit of 1 GB for a published site.
SITE_BUDGET_BYTES = 800_000_000


class PublishedVersion(BaseModel):
    """One entry of the ``versions.json`` that ``mike`` writes at the root of the site."""

    model_config = ConfigDict(frozen=True)

    version: str
    aliases: list[str] = Field(default_factory=list)


class RetentionPlan(BaseModel):
    """The versions a deployment keeps and the ones it removes, each newest first, and the size of the site it leaves."""

    model_config = ConfigDict(frozen=True)

    kept: list[str]
    removed: list[str]
    size_after: int


def parse_version(*, version: str) -> Version:
    """The version a folder of the site is named after.

    Raises:
        DocsSiteError: When the name is no version, so that nothing is removed on a guess.
    """
    try:
        return Version(version)
    except InvalidVersion as exc:
        msg = f"the documentation site lists '{version}', which is no version number"
        raise DocsSiteError(msg) from exc


def version_with_alias(*, versions: list[PublishedVersion], alias: str) -> str | None:
    """The version an alias names, or None when no version carries it."""
    return next((entry.version for entry in versions if alias in entry.aliases), None)


def find_newer_version(*, versions: list[PublishedVersion], version: str, alias: str) -> str | None:
    """The published version that a deployment would step back from, or None when nothing stands in its way.

    An alias never moves to an older version, which is what running an old deployment again would do. A pre-release
    must also be newer than ``latest``, since ``plan_retention`` removes one that is not.

    Raises:
        DocsSiteError: When a version's name is no version number.
    """
    candidate = parse_version(version=version)
    current = version_with_alias(versions=versions, alias=alias)
    if current is not None and candidate < parse_version(version=current):
        return current
    latest = version_with_alias(versions=versions, alias=LATEST_ALIAS)
    if alias == PRE_RELEASE_ALIAS and latest is not None and candidate <= parse_version(version=latest):
        return latest
    return None


def plan_retention(
    *,
    versions: list[PublishedVersion],
    version_sizes: dict[str, int],
    site_size: int,
    kept_minor_versions: int = KEPT_MINOR_VERSIONS,
    budget: int = SITE_BUDGET_BYTES,
) -> RetentionPlan:
    """Choose the versions that stay online.

    Args:
        versions: The versions the site lists.
        version_sizes: The bytes each version takes, counted once more for each alias naming it.
        site_size: The bytes of the whole site, its root files included.
        kept_minor_versions: How many minor versions stay, each by its newest patch.
        budget: The bytes the site may take. The oldest versions go until it fits, never ``latest`` nor the pre-release kept.

    Raises:
        DocsSiteError: When no version is ``latest``, or a version's name is no version number.
    """
    latest = version_with_alias(versions=versions, alias=LATEST_ALIAS)
    if latest is None:
        msg = f"no version of the documentation site is '{LATEST_ALIAS}'"
        raise DocsSiteError(msg)
    parsed = {entry.version: parse_version(version=entry.version) for entry in versions}
    newest_first = sorted(parsed, key=lambda version: parsed[version], reverse=True)

    protected = {latest}
    pre_release = version_with_alias(versions=versions, alias=PRE_RELEASE_ALIAS)
    if pre_release is not None and parsed[pre_release] > parsed[latest]:
        protected.add(pre_release)

    newest_patches: dict[tuple[int, int], str] = {}
    for version in newest_first:
        if not parsed[version].is_prerelease:
            newest_patches.setdefault((parsed[version].major, parsed[version].minor), version)
    kept = protected | set(list(newest_patches.values())[:kept_minor_versions])

    size_after = site_size - sum(version_sizes[version] for version in parsed if version not in kept)
    for version in reversed(newest_first):
        if size_after <= budget:
            break
        if version in kept and version not in protected:
            kept.remove(version)
            size_after -= version_sizes[version]

    return RetentionPlan(
        kept=[version for version in newest_first if version in kept],
        removed=[version for version in newest_first if version not in kept],
        size_after=size_after,
    )
