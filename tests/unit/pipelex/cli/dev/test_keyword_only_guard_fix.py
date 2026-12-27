"""Unit tests for the auto-fix surface of the keyword-only guard (`fix_source` / `fix_all_violations`)."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING

import pytest

from pipelex.cli.dev_cli.commands.keyword_only_guard import (
    SubjectGrant,
    Violation,
    ViolationKind,
    find_violations_in_source,
    fix_all_violations,
    fix_source,
)

if TYPE_CHECKING:
    from pathlib import Path


def _fix(
    source: str,
    *,
    module_qname: str = "pipelex.sample.module",
    relative_path: str = "pipelex/sample/module.py",
    grants: dict[str, SubjectGrant] | None = None,
) -> tuple[str, list[Violation], list[Violation]]:
    """Run the auto-fixer over an inline snippet, returning (new_source, fixed, unfixable)."""
    return fix_source(textwrap.dedent(source), module_qname=module_qname, relative_path=relative_path, grants=grants or {})


def _grant(key: str, *, param: str) -> dict[str, SubjectGrant]:
    """A one-entry grants mapping for an inline snippet."""
    return {key: SubjectGrant(param=param, rationale="test grant")}


def _names(violations: list[Violation]) -> list[str]:
    return [violation.qualified_name for violation in violations]


def _is_compliant(source: str, *, grants: dict[str, SubjectGrant] | None = None) -> bool:
    """Whether a (rewritten) source has no remaining violations."""
    violations = find_violations_in_source(
        source, module_qname="pipelex.sample.module", relative_path="pipelex/sample/module.py", grants=grants or {}
    )
    return violations == []


class TestKeywordOnlyGuardFix:
    @pytest.mark.parametrize(
        ("source", "name", "expected_header"),
        [
            pytest.param(
                """
                def f(a, b):
                    return a
                """,
                "f",
                "def f(*, a, b):",
                id="function",
            ),
            pytest.param(
                """
                class C:
                    def m(self, a, b):
                        return a
                """,
                "C.m",
                "def m(self, *, a, b):",
                id="right-after-self",
            ),
            pytest.param(
                """
                class C:
                    @classmethod
                    def make(cls, source, target):
                        return source
                """,
                "C.make",
                "def make(cls, *, source, target):",
                id="right-after-cls",
            ),
            pytest.param(
                """
                def truncate(text, max_length=80):
                    return text
                """,
                "truncate",
                "def truncate(*, text, max_length=80):",
                id="subject-plus-defaulted-option",
            ),
            pytest.param(
                """
                def f(a: int, b: str = "x") -> int:
                    return a
                """,
                "f",
                'def f(*, a: int, b: str = "x") -> int:',
                id="annotations-and-default-preserved",
            ),
        ],
    )
    def test_star_is_inserted_as_far_left_as_possible(self, source: str, name: str, expected_header: str) -> None:
        """Only `self` and `cls` stay positional: the `*` lands right after them, or first, making every other parameter keyword-only."""
        new_source, fixed, unfixable = _fix(source)
        assert _names(fixed) == [name]
        assert unfixable == []
        assert expected_header in new_source
        assert _is_compliant(new_source)

    def test_multiline_signature_fixed_and_compliant(self) -> None:
        """A signature spread across lines is fixed on the target parameter's own line."""
        new_source, fixed, unfixable = _fix(
            """
            def f(
                a,
                b,
            ):
                return a
            """
        )
        assert _names(fixed) == ["f"]
        assert unfixable == []
        assert _is_compliant(new_source)

    def test_two_violations_in_one_source_both_fixed(self) -> None:
        new_source, fixed, unfixable = _fix(
            """
            def f(a, b):
                return a

            def h(x, y, z):
                return x
            """
        )
        assert _names(fixed) == ["f", "h"]
        assert unfixable == []
        assert "def f(*, a, b):" in new_source
        assert "def h(*, x, y, z):" in new_source
        assert _is_compliant(new_source)

    def test_compliant_source_with_grant_unchanged(self) -> None:
        grants = _grant("pipelex/sample/module.py::g", param="subject")
        source = textwrap.dedent(
            """
            def g(subject, *, opt):
                return opt
            """
        )
        new_source, fixed, unfixable = fix_source(
            source, module_qname="pipelex.sample.module", relative_path="pipelex/sample/module.py", grants=grants
        )
        assert (fixed, unfixable) == ([], [])
        assert new_source == source

    def test_granted_lone_subject_unchanged(self) -> None:
        grants = _grant("pipelex/sample/module.py::render", param="node")
        source = textwrap.dedent(
            """
            def render(node):
                return node
            """
        )
        new_source, fixed, unfixable = fix_source(
            source, module_qname="pipelex.sample.module", relative_path="pipelex/sample/module.py", grants=grants
        )
        assert (fixed, unfixable) == ([], [])
        assert new_source == source

    def test_ungranted_lone_subject_fixed_to_all_keyword(self) -> None:
        """The fixer's reach covers the new violation kind: an ungranted subject is mechanically keyword-only'd."""
        new_source, fixed, unfixable = _fix(
            """
            def render(node):
                return node
            """
        )
        assert _names(fixed) == ["render"]
        assert fixed[0].kind is ViolationKind.UNGRANTED_SUBJECT
        assert unfixable == []
        assert "def render(*, node):" in new_source
        assert _is_compliant(new_source)

    def test_ungranted_literal_subject_fixed_to_all_keyword(self) -> None:
        """A banned literal-typed subject is mechanically fixable too (call sites are pyright's job)."""
        new_source, fixed, unfixable = _fix(
            """
            def do_doctor_cmd(fix: bool):
                return fix
            """
        )
        assert _names(fixed) == ["do_doctor_cmd"]
        assert fixed[0].kind is ViolationKind.LITERAL_SUBJECT
        assert unfixable == []
        assert "def do_doctor_cmd(*, fix: bool):" in new_source
        assert _is_compliant(new_source)

    def test_ungranted_subject_with_keyword_only_section_needs_manual_fix(self) -> None:
        """An ungranted subject ahead of an existing `*` can't take a second bare `*` — reported for a manual fix."""
        source = textwrap.dedent(
            """
            def g(subject, *, opt):
                return opt
            """
        )
        new_source, fixed, unfixable = fix_source(source, module_qname="pipelex.sample.module", relative_path="pipelex/sample/module.py", grants={})
        assert fixed == []
        assert _names(unfixable) == ["g"]
        assert unfixable[0].kind is ViolationKind.UNGRANTED_SUBJECT
        assert new_source == source

    def test_grant_param_mismatch_never_rewritten(self) -> None:
        """A stale grant is a registry decision, not a signature to silently rewrite — reported unfixable."""
        grants = _grant("pipelex/sample/module.py::render", param="node")
        source = textwrap.dedent(
            """
            def render(new_name):
                return new_name
            """
        )
        new_source, fixed, unfixable = fix_source(
            source, module_qname="pipelex.sample.module", relative_path="pipelex/sample/module.py", grants=grants
        )
        assert fixed == []
        assert _names(unfixable) == ["render"]
        assert unfixable[0].kind is ViolationKind.GRANT_PARAM_MISMATCH
        assert new_source == source

    @pytest.mark.parametrize(
        "header",
        [
            pytest.param("def f(a, b, *args):", id="varargs"),
            pytest.param("def f(a, b, *, c):", id="existing-keyword-only-section"),
            pytest.param("def f(a, b, /, c):", id="multiple-positional-only"),
        ],
    )
    def test_unfixable_shape_is_reported_and_unchanged(self, header: str) -> None:
        """A signature that cannot take one bare `*` ahead of its parameters needs a manual fix, its source untouched."""
        source = f"\n{header}\n    return a\n"
        new_source, fixed, unfixable = fix_source(source, module_qname="pipelex.sample.module", relative_path="pipelex/sample/module.py", grants={})
        assert fixed == []
        assert _names(unfixable) == ["f"]
        assert new_source == source

    def test_positional_only_subject_fixed_after_slash(self) -> None:
        """A single positional-only subject (before `/`) stays positional; the `*` goes right after the `/`.

        The `/` means the subject cannot be keyword-only'd by the fixer, so the rewritten def still needs
        a grant (or the `/` removed by hand) — the re-check flags exactly that residue.
        """
        new_source, fixed, unfixable = _fix(
            """
            def f(a, /, b, c):
                return a
            """
        )
        assert _names(fixed) == ["f"]
        assert unfixable == []
        assert "def f(a, /, *, b, c):" in new_source
        assert not _is_compliant(new_source)  # the positional-only subject is still ungranted
        assert _is_compliant(new_source, grants=_grant("pipelex/sample/module.py::f", param="a"))

    def test_carveouts_are_never_touched(self) -> None:
        """Dunders, @override, pydantic validators and the escape hatch are not violations, so the fixer leaves them be."""
        source = textwrap.dedent(
            """
            class Box:
                def __setitem__(self, key, value):
                    ...

                @override
                def _store(self, data, key, content_type):
                    ...

                @field_validator("name", mode="before")
                def normalize(cls, value, info):
                    ...

            def safe(spec, dry_run):  # kw-only: ignore
                ...
            """
        )
        new_source, fixed, unfixable = fix_source(source, module_qname="pipelex.sample.module", relative_path="pipelex/sample/module.py", grants={})
        assert (fixed, unfixable) == ([], [])
        assert new_source == source

    def test_escape_hatch_carveout_survives_form_feed_in_fix_path(self) -> None:
        r"""A `# kw-only: ignore` def must NOT be modified by the fixer, even with a form-feed earlier in the file.

        The escape hatch is the one carve-out that reads source text (`_def_line_has_escape_hatch`), so it is
        the carve-out at risk if `ast`-line indexing diverges from `str.splitlines()` (the F1/F2 bug). This pins
        that the fixer rewrites only the genuine violation and leaves the suppressed def byte-for-byte intact —
        a regression guard against reverting the tokenizer-accurate line split.
        """
        suppressed = "def suppressed(spec, dry_run):  # kw-only: ignore"
        source = f'BANNER = "page1\x0cpage2"\n{suppressed}\n    return spec\n\ndef real(alpha, beta):\n    return alpha\n'
        new_source, fixed, unfixable = fix_source(source, module_qname="pipelex.sample.module", relative_path="pipelex/sample/module.py", grants={})
        assert _names(fixed) == ["real"]
        assert unfixable == []
        assert suppressed in new_source  # the escape-hatched def is untouched
        assert "def real(*, alpha, beta):" in new_source  # only the genuine violation is fixed
        assert _is_compliant(new_source)

    def test_fix_is_idempotent(self) -> None:
        """Re-fixing an already-fixed source produces no further change."""
        once, fixed, unfixable = _fix(
            """
            def f(a, b, c):
                return a
            """
        )
        assert _names(fixed) == ["f"]
        assert unfixable == []
        twice, fixed_again, unfixable_again = fix_source(
            once, module_qname="pipelex.sample.module", relative_path="pipelex/sample/module.py", grants={}
        )
        assert (fixed_again, unfixable_again) == ([], [])
        assert twice == once

    def test_form_feed_in_string_neither_corrupts_nor_misreports(self) -> None:
        r"""A form-feed (\x0c) in a string literal before a violation must not derail line indexing.

        ``str.splitlines()`` splits on ``\x0c`` (and other exotic whitespace) but ``ast`` line numbers
        count only ``\n``/``\r``/``\r\n``. The old splitlines-based indexing landed the inserted ``*``
        on the wrong physical line — here it silently injects it INTO the triple-quoted string (which still
        re-parses) while leaving the real violation untouched and wrongly reporting it as fixed. The fix
        must insert the ``*`` into the def and leave the string byte-for-byte intact.
        """
        literal = '"""\naaaa\x0cbbbb\nxxxxxxxxxxxxxxxxxxxx"""'
        source = f"page = {literal}\ndef f(a, b):\n    return a\n"
        new_source, fixed, unfixable = fix_source(source, module_qname="pipelex.sample.module", relative_path="pipelex/sample/module.py", grants={})
        assert _names(fixed) == ["f"]
        assert unfixable == []
        assert "def f(*, a, b):" in new_source
        assert literal in new_source  # the string literal is untouched — no stray `*, ` injected into it
        assert _is_compliant(new_source)

    def test_crlf_line_endings_preserved_and_fixed(self) -> None:
        r"""A CRLF (\r\n) file is fixed on the right line with its line endings preserved byte-for-byte.

        ``_LINE_BREAK_RE`` matches ``\r\n``/``\r``/``\n`` and the capturing split rebuilds the file exactly;
        this pins the CRLF half of that regex (the form-feed tests above cover the ``splitlines()``-divergence
        half). A regression that broke CRLF reconstruction would corrupt every Windows-authored file the fixer
        touches — most dangerously by emitting bare ``\n`` where the source had ``\r\n``.
        """
        source = "X = 1\r\ndef f(a, b):\r\n    return a\r\n"
        new_source, fixed, unfixable = fix_source(source, module_qname="pipelex.sample.module", relative_path="pipelex/sample/module.py", grants={})
        assert _names(fixed) == ["f"]
        assert unfixable == []
        # The `*` lands on the def line and every CRLF separator is preserved byte-for-byte.
        assert new_source == "X = 1\r\ndef f(*, a, b):\r\n    return a\r\n"
        # No bare `\n` was introduced: every `\n` is still part of a `\r\n`.
        assert new_source.count("\n") == new_source.count("\r\n")
        assert _is_compliant(new_source)

    def test_fix_all_violations_rewrites_in_place(self, tmp_path: Path) -> None:
        """The filesystem entrypoint rewrites only the offending file and reports the fix."""
        sample = tmp_path / "pipelex" / "sample"
        sample.mkdir(parents=True)
        bad = sample / "bad.py"
        good = sample / "good.py"
        good_text = "def g(*, subject, opt):\n    return opt\n"
        bad.write_text("def f(a, b):\n    return a\n", encoding="utf-8")
        good.write_text(good_text, encoding="utf-8")

        fixed, unfixable = fix_all_violations(tmp_path / "pipelex", grants={})

        assert _names(fixed) == ["f"]
        assert unfixable == []
        assert "def f(*, a, b):" in bad.read_text(encoding="utf-8")
        assert good.read_text(encoding="utf-8") == good_text  # compliant file left byte-for-byte untouched
