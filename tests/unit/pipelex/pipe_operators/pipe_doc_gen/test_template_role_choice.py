from typing import Any

import pytest

from pipelex.cogt.doc_gen.doc_gen_format import DocGenFormat
from pipelex.cogt.doc_gen.document_composition import BoundTemplateFile
from pipelex.pipe_operators.doc_gen.template_role_choice import (
    TemplateRoleChoice,
    TemplateRoleFallback,
    TemplateRoleFallbackReason,
    choose_template_for_role,
)
from pipelex.system.job_metadata import RunMetadata
from pipelex.system.template_bindings import TemplateBinding, TemplateBindingCheck, TemplateBindingVerdict

_SHA = "c" * 64
_PIPE_REF = "letters.print_letter"
_BINDING = TemplateBinding(role_key="letterhead", format=DocGenFormat.DOCX, sha256=_SHA)


def _run_metadata(*, bindings: list[TemplateBinding], checks: list[TemplateBindingCheck]) -> RunMetadata:
    return RunMetadata(
        user_id="user",
        pipeline_run_id="run_1",
        storage_scope="org/run_1",
        read_scope="org",
        template_bindings=bindings,
        template_binding_checks=checks,
    )


def _check(*, verdict: TemplateBindingVerdict, pipe_ref: str = _PIPE_REF, finding: str | None = None) -> TemplateBindingCheck:
    return TemplateBindingCheck(pipe_ref=pipe_ref, sha256=_SHA, verdict=verdict, finding=finding)


class TestTemplateRoleChoice:
    def test_a_fitting_bound_file_is_printed(self) -> None:
        run_metadata = _run_metadata(bindings=[_BINDING], checks=[_check(verdict=TemplateBindingVerdict.FITS)])

        choice = choose_template_for_role(
            role="Letterhead", doc_gen_format=DocGenFormat.DOCX, pipe_ref=_PIPE_REF, has_template_file=True, run_metadata=run_metadata
        )

        assert choice == TemplateRoleChoice(role="Letterhead", role_key="letterhead", bound_sha256=_SHA, offered_sha256=_SHA)
        assert choice.bound_template() == BoundTemplateFile(role="Letterhead", sha256=_SHA)

    @pytest.mark.parametrize(
        ("topic", "bindings", "checks", "has_template_file", "expected"),
        [
            (
                "no_binding_falls_back_to_the_auto_layout",
                [],
                [],
                False,
                {"fallback": TemplateRoleFallback.AUTO_LAYOUT, "reason": TemplateRoleFallbackReason.NO_BINDING},
            ),
            (
                "a_binding_of_another_format_is_no_binding",
                [TemplateBinding(role_key="letterhead", format=DocGenFormat.XLSX, sha256=_SHA)],
                [],
                True,
                {"fallback": TemplateRoleFallback.TEMPLATE_FILE, "reason": TemplateRoleFallbackReason.NO_BINDING},
            ),
            (
                "an_unfit_file_falls_back_with_the_finding",
                [_BINDING],
                [_check(verdict=TemplateBindingVerdict.UNFIT, finding="No tag 'customer'")],
                True,
                {
                    "offered_sha256": _SHA,
                    "fallback": TemplateRoleFallback.TEMPLATE_FILE,
                    "reason": TemplateRoleFallbackReason.UNFIT,
                    "finding": "No tag 'customer'",
                },
            ),
            (
                "an_unreadable_file_falls_back",
                [_BINDING],
                [_check(verdict=TemplateBindingVerdict.UNAVAILABLE, finding="not held")],
                False,
                {
                    "offered_sha256": _SHA,
                    "fallback": TemplateRoleFallback.AUTO_LAYOUT,
                    "reason": TemplateRoleFallbackReason.UNAVAILABLE,
                    "finding": "not held",
                },
            ),
            (
                "an_uncovering_file_falls_back_with_the_finding",
                [_BINDING],
                [_check(verdict=TemplateBindingVerdict.UNCOVERED, finding="does not read the field 'letter.body'")],
                True,
                {
                    "offered_sha256": _SHA,
                    "fallback": TemplateRoleFallback.TEMPLATE_FILE,
                    "reason": TemplateRoleFallbackReason.UNCOVERED,
                    "finding": "does not read the field 'letter.body'",
                },
            ),
            (
                "a_file_of_unknown_coverage_falls_back",
                [_BINDING],
                [_check(verdict=TemplateBindingVerdict.COVERAGE_UNKNOWN, finding="the engine does not say")],
                False,
                {
                    "offered_sha256": _SHA,
                    "fallback": TemplateRoleFallback.AUTO_LAYOUT,
                    "reason": TemplateRoleFallbackReason.COVERAGE_UNKNOWN,
                    "finding": "the engine does not say",
                },
            ),
            (
                "a_file_checked_for_another_step_is_unchecked_here",
                [_BINDING],
                [_check(verdict=TemplateBindingVerdict.FITS, pipe_ref="letters.other_step")],
                True,
                {"offered_sha256": _SHA, "fallback": TemplateRoleFallback.TEMPLATE_FILE, "reason": TemplateRoleFallbackReason.UNCHECKED},
            ),
        ],
    )
    def test_fallbacks(
        self,
        topic: str,  # ruff: ignore[unused-method-argument]
        bindings: list[TemplateBinding],
        checks: list[TemplateBindingCheck],
        has_template_file: bool,
        expected: dict[str, Any],
    ) -> None:
        choice = choose_template_for_role(
            role="letterhead",
            doc_gen_format=DocGenFormat.DOCX,
            pipe_ref=_PIPE_REF,
            has_template_file=has_template_file,
            run_metadata=_run_metadata(bindings=bindings, checks=checks),
        )

        assert choice == TemplateRoleChoice(role="letterhead", role_key="letterhead", **expected)
        assert choice.bound_template() is None
