"""Unit tests for the pure glob-matching helpers of the drift engine (no git, no I/O)."""

from __future__ import annotations

import pytest

from pipelex.cli.dev_cli.commands.drift.core import find_dead_patterns, match_files, match_pattern

TRACKED_FILES = [
    "CLAUDE.md",
    "docs/tools/cli/index.md",
    "docs/tools/cli/agent.md",
    "docs/configuration/config.md",
    "pipelex/pipelex.toml",
    "pipelex/cli/main.py",
    "pipelex/cli/agent_cli/CLAUDE.md",
    "pipelex/cli/dev_cli/commands/drift/core.py",
    "pipelex/system/configuration/configs.py",
    "pipelex/system/configuration/nested/deep.py",
]


class TestDriftCoreMatching:
    @pytest.mark.parametrize(
        ("path", "pattern", "expected"),
        [
            # A pattern without glob characters matches exactly one path.
            pytest.param("pipelex/pipelex.toml", "pipelex/pipelex.toml", True, id="exact-path-same"),
            pytest.param("pipelex/pipelex2.toml", "pipelex/pipelex.toml", False, id="exact-path-other"),
            # A trailing-slash pattern matches every tracked file under the directory.
            pytest.param("docs/tools/cli/index.md", "docs/tools/cli/", True, id="directory-with-slash-file"),
            pytest.param("docs/tools/cli/sub/page.md", "docs/tools/cli/", True, id="directory-with-slash-nested-file"),
            pytest.param("docs/tools/climate/index.md", "docs/tools/cli/", False, id="directory-with-slash-sibling-prefix"),
            # Trailing slashes are normalized: with or without, the same files match.
            pytest.param("docs/tools/cli/index.md", "docs/tools/cli", True, id="directory-without-slash-file"),
            pytest.param("docs/tools/climate/index.md", "docs/tools/cli", False, id="directory-without-slash-sibling-prefix"),
            # `*` matches within one path segment only.
            pytest.param("pipelex/main.py", "pipelex/*.py", True, id="single-star-same-segment"),
            pytest.param("pipelex/cli/main.py", "pipelex/*.py", False, id="single-star-crosses-slash"),
            # `**/` spans any number of directories, including none.
            pytest.param("pipelex/system/configuration/configs.py", "pipelex/system/configuration/**/*.py", True, id="double-star-no-directory"),
            pytest.param("pipelex/system/configuration/nested/deep.py", "pipelex/system/configuration/**/*.py", True, id="double-star-one-directory"),
            pytest.param("pipelex/system/other/configs.py", "pipelex/system/configuration/**/*.py", False, id="double-star-other-parent"),
            # `dir/**` matches every file under dir, and nothing in sibling directories.
            pytest.param("pipelex/cli/dev_cli/commands/drift/core.py", "pipelex/cli/dev_cli/**", True, id="trailing-double-star-under"),
            pytest.param("pipelex/cli/dev_cli2/foo.py", "pipelex/cli/dev_cli/**", False, id="trailing-double-star-sibling-prefix"),
            pytest.param("pipelex/cli/main.py", "pipelex/cli/dev_cli/**", False, id="trailing-double-star-parent"),
            # `**/NAME` matches the name at the repo root and at any depth.
            pytest.param("CLAUDE.md", "**/CLAUDE.md", True, id="leading-double-star-root"),
            pytest.param("pipelex/cli/agent_cli/CLAUDE.md", "**/CLAUDE.md", True, id="leading-double-star-nested"),
            pytest.param("docs/tools/cli/index.md", "**/CLAUDE.md", False, id="leading-double-star-other-name"),
            # `?` matches exactly one character within a segment.
            pytest.param("docs/a.md", "docs/?.md", True, id="question-mark-one-character"),
            pytest.param("docs/ab.md", "docs/?.md", False, id="question-mark-two-characters"),
            pytest.param("docs/a/b.md", "docs/?.md", False, id="question-mark-slash"),
            # Matching is case-sensitive per POSIX.
            pytest.param("docs/tools/cli/index.md", "Docs/**", False, id="case-sensitive-directory"),
            pytest.param("pipelex/pipelex.toml", "PIPELEX/pipelex.toml", False, id="case-sensitive-path"),
        ],
    )
    def test_match_pattern(self, path: str, pattern: str, expected: bool) -> None:
        assert match_pattern(path, pattern=pattern) is expected

    def test_match_files_applies_exclude_and_sorts(self) -> None:
        """match_files unions the trigger patterns, subtracts excludes, and returns sorted paths."""
        matched = match_files(
            TRACKED_FILES,
            patterns=["pipelex/cli/**/*.py"],
            exclude=["pipelex/cli/dev_cli/**"],
        )
        assert matched == ["pipelex/cli/main.py"]

    def test_match_files_multiple_patterns(self) -> None:
        matched = match_files(
            TRACKED_FILES,
            patterns=["pipelex/system/configuration/**/*.py", "pipelex/pipelex.toml"],
        )
        assert matched == [
            "pipelex/pipelex.toml",
            "pipelex/system/configuration/configs.py",
            "pipelex/system/configuration/nested/deep.py",
        ]

    def test_find_dead_patterns_reports_zero_match_patterns(self) -> None:
        """Patterns that match no tracked file are reported, in manifest order."""
        dead = find_dead_patterns(TRACKED_FILES, patterns=["nonexistent/**", "pipelex/pipelex.toml", "docs/missing.md"])
        assert dead == ["nonexistent/**", "docs/missing.md"]

    def test_find_dead_patterns_all_alive(self) -> None:
        dead = find_dead_patterns(TRACKED_FILES, patterns=["docs/tools/cli/", "**/CLAUDE.md"])
        assert dead == []
