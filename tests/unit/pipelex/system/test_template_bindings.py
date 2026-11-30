from typing import Any

import pytest
from pydantic import ValidationError

from pipelex.cogt.doc_gen.doc_gen_format import DocGenFormat
from pipelex.system.exceptions import RunParameterError
from pipelex.system.job_metadata import RunMetadata
from pipelex.system.template_bindings import (
    TEMPLATE_BINDINGS_MAX_ENTRIES,
    TemplateBinding,
    TemplateBindingCheck,
    TemplateBindingVerdict,
    find_template_binding,
    find_template_binding_check,
    fold_template_role,
    validate_template_bindings,
)

_SHA_A = "a" * 64
_SHA_B = "b" * 64


def _binding(**overrides: Any) -> TemplateBinding:
    kwargs: dict[str, Any] = {"role_key": "letterhead", "format": "docx", "sha256": _SHA_A}
    kwargs.update(overrides)
    return TemplateBinding.model_validate(kwargs)


def _run_metadata(**overrides: Any) -> RunMetadata:
    kwargs: dict[str, Any] = {"user_id": "user", "pipeline_run_id": "run_1", "storage_scope": "org/run_1", "read_scope": "org"}
    kwargs.update(overrides)
    return RunMetadata.model_validate(kwargs)


class TestTemplateBindings:
    @pytest.mark.parametrize(
        ("role", "expected"),
        [
            ("letterhead", "letterhead"),
            ("Letterhead", "letterhead"),
            ("  LETTERHEAD \t", "letterhead"),
            ("ｌｅｔｔｅｒｈｅａｄ", "letterhead"),
            ("Straße", "strasse"),
            ("   ", ""),
        ],
    )
    def test_fold_template_role(self, role: str, expected: str) -> None:
        assert fold_template_role(role=role) == expected

    def test_a_binding_matches_a_role_by_its_fold_and_the_step_s_format(self) -> None:
        letterhead_docx = _binding(role_key="letterhead")
        letterhead_xlsx = _binding(role_key="Letterhead ", format="xlsx", sha256=_SHA_B)
        bindings = [letterhead_docx, letterhead_xlsx]

        assert find_template_binding(template_bindings=bindings, role="LETTERHEAD", doc_gen_format=DocGenFormat.DOCX) == letterhead_docx
        assert find_template_binding(template_bindings=bindings, role="letterhead", doc_gen_format=DocGenFormat.XLSX) == letterhead_xlsx
        assert find_template_binding(template_bindings=bindings, role="letterhead", doc_gen_format=DocGenFormat.PPTX) is None
        assert find_template_binding(template_bindings=bindings, role="report", doc_gen_format=DocGenFormat.DOCX) is None

    @pytest.mark.parametrize(
        ("overrides", "expected_message"),
        [
            ({"format": "pdf"}, "binds an office file"),
            ({"format": "html"}, "format"),
            ({"sha256": "A" * 64}, "64 lowercase hexadecimal digits"),
            ({"sha256": "a" * 63}, "64 lowercase hexadecimal digits"),
            ({"role_key": ""}, "at least 1 character"),
            ({"role_key": "  "}, "is blank"),
            ({"role_key": "letter\nhead"}, "control character"),
            ({"role_key": "x" * 129}, "at most 128 characters"),
            ({"kit_id": "kit_1"}, "Extra inputs are not permitted"),
        ],
    )
    def test_refused_bindings(self, overrides: dict[str, Any], expected_message: str) -> None:
        with pytest.raises(ValidationError, match=expected_message):
            _binding(**overrides)

    def test_two_files_bound_to_one_folded_role_and_format_are_refused(self) -> None:
        bindings = [_binding(role_key="letterhead"), _binding(role_key="Letterhead", sha256=_SHA_B)]

        with pytest.raises(RunParameterError, match="two files are bound to the role 'letterhead' in the 'docx' format"):
            validate_template_bindings(value=bindings)

    def test_one_role_bound_in_two_formats_is_accepted(self) -> None:
        bindings = [_binding(format="docx"), _binding(format="xlsx", sha256=_SHA_B)]

        assert validate_template_bindings(value=bindings) == bindings

    def test_too_many_bindings_are_refused(self) -> None:
        bindings = [_binding(role_key=f"role_{index}") for index in range(TEMPLATE_BINDINGS_MAX_ENTRIES + 1)]

        with pytest.raises(RunParameterError, match="at most"):
            validate_template_bindings(value=bindings)

    def test_run_metadata_carries_the_bindings_and_refuses_a_duplicate(self) -> None:
        run_metadata = _run_metadata(template_bindings=[{"role_key": "letterhead", "format": "docx", "sha256": _SHA_A}])

        assert run_metadata.template_bindings == [_binding()]
        assert run_metadata.template_binding_checks == []
        assert _run_metadata().template_bindings == []
        with pytest.raises(ValidationError, match="two files are bound"):
            _run_metadata(template_bindings=[_binding(), _binding(role_key="LETTERHEAD")])

    def test_run_metadata_round_trips_through_json(self) -> None:
        """The bindings and their checks cross every process boundary with the run, as JSON."""
        check = TemplateBindingCheck(pipe_ref="letters.print", sha256=_SHA_A, verdict=TemplateBindingVerdict.UNFIT, finding="No tag 'name'")
        run_metadata = _run_metadata(template_bindings=[_binding()], template_binding_checks=[check])

        restored = RunMetadata.model_validate_json(run_metadata.model_dump_json())

        assert restored == run_metadata

    def test_a_step_s_check_is_found_by_its_pipe_and_the_bound_file(self) -> None:
        fits = TemplateBindingCheck(pipe_ref="letters.print", sha256=_SHA_A, verdict=TemplateBindingVerdict.FITS)
        checks = [fits]

        assert find_template_binding_check(checks=checks, pipe_ref="letters.print", sha256=_SHA_A) == fits
        assert find_template_binding_check(checks=checks, pipe_ref="letters.print", sha256=_SHA_B) is None
        assert find_template_binding_check(checks=checks, pipe_ref="letters.other", sha256=_SHA_A) is None
        assert TemplateBindingVerdict.FITS.is_fit
        assert not TemplateBindingVerdict.UNFIT.is_fit
        assert not TemplateBindingVerdict.UNAVAILABLE.is_fit
        assert not TemplateBindingVerdict.UNCOVERED.is_fit
        assert not TemplateBindingVerdict.COVERAGE_UNKNOWN.is_fit
