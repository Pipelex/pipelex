from __future__ import annotations

import pytest

from pipelex.cli.dev_cli.commands.docs_site.exceptions import DocsSiteError
from pipelex.cli.dev_cli.commands.docs_site.retention import PublishedVersion, RetentionPlan, find_newer_version, plan_retention

_ROOT_FILES_SIZE = 5


def _plan(*, versions: list[str], latest: str | None, pre_release: str | None = None, kept: int = 10, budget: int = 10_000) -> RetentionPlan:
    """Plan over versions of 10 bytes each, those an alias names counting twice, as a symlink makes them."""
    published: list[PublishedVersion] = []
    sizes: dict[str, int] = {}
    for version in versions:
        aliases = [alias for alias, target in (("latest", latest), ("pre-release", pre_release)) if target == version]
        published.append(PublishedVersion(version=version, aliases=aliases))
        sizes[version] = 10 * (1 + len(aliases))
    site_size = sum(sizes.values()) + _ROOT_FILES_SIZE
    return plan_retention(versions=published, version_sizes=sizes, site_size=site_size, kept_minor_versions=kept, budget=budget)


class TestDocsSiteRetention:
    def test_only_the_newest_patch_of_a_minor_version_stays(self):
        plan = _plan(versions=["0.9.1", "0.10.0", "0.10.2", "0.10.1", "0.9.0"], latest="0.10.2")
        assert plan.kept == ["0.10.2", "0.9.1"]
        assert plan.removed == ["0.10.1", "0.10.0", "0.9.0"]
        assert plan.size_after == 20 + 10 + _ROOT_FILES_SIZE

    def test_only_the_most_recent_minor_versions_stay(self):
        plan = _plan(versions=["1.0.0", "0.12.0", "0.11.0", "0.9.0"], latest="1.0.0", kept=2)
        assert plan.kept == ["1.0.0", "0.12.0"]

    @pytest.mark.parametrize(
        ("topic", "pre_release", "expected_kept"),
        [
            ("newer than latest", "0.11.0rc2", ["0.11.0rc2", "0.10.0"]),
            ("older than latest", "0.10.0rc1", ["0.10.0"]),
        ],
    )
    def test_a_pre_release_stays_while_it_is_newer_than_latest(self, topic: str, pre_release: str, expected_kept: list[str]):
        plan = _plan(versions=["0.11.0rc2", "0.11.0rc1", "0.10.0", "0.10.0rc1"], latest="0.10.0", pre_release=pre_release)
        assert plan.kept == expected_kept, topic

    def test_latest_stays_even_when_it_is_not_among_the_newest(self):
        plan = _plan(versions=["0.12.0", "0.11.0", "0.10.0"], latest="0.10.0", kept=1)
        assert plan.kept == ["0.12.0", "0.10.0"]

    def test_the_oldest_versions_go_until_the_site_fits(self):
        plan = _plan(versions=["0.13.0", "0.12.0", "0.11.0", "0.10.0"], latest="0.13.0", budget=35)
        assert plan.kept == ["0.13.0", "0.12.0"]
        assert plan.size_after == 35

    def test_latest_and_the_pre_release_stay_over_the_budget(self):
        plan = _plan(versions=["0.13.0rc1", "0.12.0", "0.11.0"], latest="0.12.0", pre_release="0.13.0rc1", budget=30)
        assert plan.kept == ["0.13.0rc1", "0.12.0"]
        assert plan.size_after == 45

    @pytest.mark.parametrize(
        ("versions", "latest", "message"),
        [
            (["0.10.0"], None, "no version of the documentation site is 'latest'"),
            (["0.10.0", "drafts"], "0.10.0", "'drafts', which is no version number"),
        ],
    )
    def test_nothing_is_planned_over_a_site_it_cannot_read(self, versions: list[str], latest: str | None, message: str):
        with pytest.raises(DocsSiteError, match=message):
            _plan(versions=versions, latest=latest)

    @pytest.mark.parametrize(
        ("topic", "version", "alias", "newer"),
        [
            ("a new release", "0.12.0", "latest", None),
            ("the current release again", "0.11.0", "latest", None),
            ("an older release again", "0.10.1", "latest", "0.11.0"),
            ("a new pre-release", "0.12.0rc3", "pre-release", None),
            ("the current pre-release again", "0.12.0rc2", "pre-release", None),
            ("an older pre-release again", "0.12.0rc1", "pre-release", "0.12.0rc2"),
        ],
    )
    def test_an_alias_never_moves_back(self, topic: str, version: str, alias: str, newer: str | None):
        published = [PublishedVersion(version="0.12.0rc2", aliases=["pre-release"]), PublishedVersion(version="0.11.0", aliases=["latest"])]
        assert find_newer_version(versions=published, version=version, alias=alias) == newer, topic

    @pytest.mark.parametrize(("version", "newer"), [("0.11.0rc1", "0.11.0"), ("0.11.0", "0.11.0"), ("0.12.0rc1", None)])
    def test_a_pre_release_must_be_newer_than_latest(self, version: str, newer: str | None):
        published = [PublishedVersion(version="0.11.0", aliases=["latest"])]
        assert find_newer_version(versions=published, version=version, alias="pre-release") == newer
