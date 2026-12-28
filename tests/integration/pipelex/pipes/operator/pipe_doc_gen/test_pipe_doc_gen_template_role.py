"""A PipeDocGen step that names a template role, and prints the file the run's host binds to it when that file fits.

The host binds files to roles for the run by their hash (`template_bindings`), and the bound file is read through the
method file store, which a test fills by holding the file in this process's store. Run setup checks the bound file against
the step with its engine's template checker before any step starts, and holds it to the fields the step's own template
reads, or to every input of a step with none, as the engine reports them: a fitting file is printed, an unfit, uncovered
or unreadable one, or one whose coverage the engine does not report, leaves the step on its `template_file` or its
auto-layout, with a warning, and a run binding nothing falls back silently.
"""

import io
import zipfile
from collections.abc import Iterator
from typing import Any

import pytest
from mthds.method_tree.digest import sha256_hex
from pytest_mock import MockerFixture

from pipelex import log
from pipelex.cogt.doc_gen.doc_gen_format import DocGenFormat, DocGenSource
from pipelex.cogt.doc_gen.template_check import TemplateFinding, TemplateFindingSeverity
from pipelex.cogt.doc_gen.template_field_reads import TemplateFieldReads
from pipelex.core.method_trees.method_file_store import LOCAL_METHOD_FILES, HeldFile
from pipelex.pipe_operators.doc_gen.pipe_doc_gen import PipeDocGen
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.system.template_bindings import TemplateBinding
from pipelex.system.work_policy import WorkPlace
from tests.helpers.office_files import docx_bytes, xlsx_bytes
from tests.helpers.recording_work_policy import recording_work_policy
from tests.integration.pipelex.pipes.operator.pipe_doc_gen.cases import PipeDocGenCases
from tests.integration.pipelex.pipes.operator.pipe_doc_gen.doc_gen_helpers import StubEngines, WorkerLikePipeRun

_ROLE_STEP = 'format = "docx"\ntemplate_role = "Letterhead"'
_ROLE_STEP_WITH_FILE = 'format = "docx"\ntemplate_role = "Letterhead"\ntemplate_file = "invoice.docx"'
_HOLDER = "test-template-role-kit"
_SKIPPED_LOG_LINE = "A bound template does not fit its step and was skipped"


def _marked_docx(*, marker: str) -> bytes:
    """A Word package told apart from the others by one entry, so a test sees which file printed."""
    buffer = io.BytesIO(docx_bytes())
    with zipfile.ZipFile(buffer, mode="a") as package:
        package.writestr(f"marker/{marker}.txt", marker)
    return buffer.getvalue()


_KIT_DOCX = _marked_docx(marker="kit")
_METHOD_DOCX = _marked_docx(marker="method")
# Built once: a package's entries carry the time it was built, so two builds may differ by their hash.
_KIT_XLSX = xlsx_bytes()


def _reads(*paths: str) -> TemplateFieldReads:
    return TemplateFieldReads(paths=frozenset(paths))


def _binding(*, data: bytes, role_key: str = "letterhead", doc_gen_format: DocGenFormat = DocGenFormat.DOCX) -> TemplateBinding:
    return TemplateBinding(role_key=role_key, format=doc_gen_format, sha256=sha256_hex(data))


@pytest.fixture
def held_kit_files() -> Iterator[None]:
    """Hold the host's bound files in this process's method file store, as a host puts them where the run reads them."""
    LOCAL_METHOD_FILES.hold_files(
        holder=_HOLDER,
        files={"kit/letterhead.docx": HeldFile.of_bytes(data=_KIT_DOCX), "kit/ledger.xlsx": HeldFile.of_bytes(data=_KIT_XLSX)},
    )
    try:
        yield
    finally:
        LOCAL_METHOD_FILES.release(holder=_HOLDER)


def _recorded_choice(*, spy: Any) -> dict[str, Any]:
    (call,) = spy.call_args_list
    choice: dict[str, Any] = call.kwargs["execution_data"]["template_role"]
    return choice


def _recorded_source(*, spy: Any) -> str:
    (call,) = spy.call_args_list
    source: str = call.kwargs["execution_data"]["source"]
    return source


async def _execute(*, step_fields: str, bindings: list[TemplateBinding], submitted_files: dict[str, bytes] | None = None) -> None:
    await PipelexMTHDSProtocol(template_bindings=bindings, submitted_files=submitted_files).execute(
        mthds_contents=[PipeDocGenCases.bundle(step_fields=step_fields)], inputs=PipeDocGenCases.INVOICE_INPUTS
    )


@pytest.mark.usefixtures("held_kit_files")
@pytest.mark.asyncio(loop_scope="class")
class TestPipeDocGenTemplateRole:
    async def test_a_fitting_bound_file_is_printed(self, stub_engines: StubEngines, mocker: MockerFixture) -> None:
        stub_engines.field_reads = {_KIT_DOCX: _reads("invoice.number")}
        execution_data_spy = mocker.spy(PipeDocGen, "_register_execution_data")

        await _execute(step_fields=_ROLE_STEP, bindings=[_binding(data=_KIT_DOCX)])

        (job,) = stub_engines.engine.jobs
        assert job.source == DocGenSource.TEMPLATE_FILE
        assert job.template == _KIT_DOCX
        assert job.template_name == "the template bound to the role 'Letterhead'"
        # Checked once, by run setup, against the shapes of the step's inputs and no data; the print does not check it again.
        (request,) = stub_engines.check_requests
        assert request.template == _KIT_DOCX
        assert list(request.inputs) == ["invoice"]
        assert request.data is None
        # With no template file, the step falls back to the auto-layout of its inputs, so the file must read every input.
        (read_request,) = stub_engines.field_read_requests
        assert read_request.template == _KIT_DOCX
        assert read_request.data is None
        assert _recorded_choice(spy=execution_data_spy) == {
            "role": "Letterhead",
            "role_key": "letterhead",
            "bound_sha256": sha256_hex(_KIT_DOCX),
            "offered_sha256": sha256_hex(_KIT_DOCX),
            "fallback": None,
            "reason": None,
            "finding": None,
        }
        assert _recorded_source(spy=execution_data_spy) == DocGenSource.TEMPLATE_FILE

    async def test_an_unfit_bound_file_leaves_the_step_on_its_auto_layout_with_a_warning(
        self, stub_engines: StubEngines, mocker: MockerFixture
    ) -> None:
        stub_engines.findings = [TemplateFinding(severity=TemplateFindingSeverity.ERROR, message="No tag reads 'invoice'")]
        warning_spy = mocker.spy(log, "warning")
        execution_data_spy = mocker.spy(PipeDocGen, "_register_execution_data")

        await _execute(step_fields=_ROLE_STEP, bindings=[_binding(data=_KIT_DOCX)])

        (job,) = stub_engines.engine.jobs
        assert job.source == DocGenSource.LAYOUT
        assert job.template is None
        skipped = [call.kwargs["fields"] for call in warning_spy.call_args_list if call.args and call.args[0] == _SKIPPED_LOG_LINE]
        assert skipped == [
            {
                "pipe_ref": "doc_gen_tests.print_invoice",
                "template_sha256": sha256_hex(_KIT_DOCX),
                "verdict": "unfit",
                "finding": "No tag reads 'invoice'",
            }
        ]
        choice = _recorded_choice(spy=execution_data_spy)
        assert choice["fallback"] == "auto_layout"
        assert choice["reason"] == "unfit"
        assert choice["finding"] == "No tag reads 'invoice'"
        assert choice["bound_sha256"] is None
        assert _recorded_source(spy=execution_data_spy) == DocGenSource.LAYOUT

    async def test_an_unfit_bound_file_leaves_the_step_on_its_template_file(self, stub_engines: StubEngines) -> None:
        stub_engines.findings = [TemplateFinding(severity=TemplateFindingSeverity.ERROR, message="No tag reads 'invoice'")]

        await _execute(step_fields=_ROLE_STEP_WITH_FILE, bindings=[_binding(data=_KIT_DOCX)], submitted_files={"invoice.docx": _METHOD_DOCX})

        (job,) = stub_engines.engine.jobs
        assert job.source == DocGenSource.TEMPLATE_FILE
        assert job.template == _METHOD_DOCX
        assert job.template_name == "invoice.docx"

    async def test_a_bound_file_the_work_policy_refuses_leaves_the_step_on_its_fallback(self, stub_engines: StubEngines) -> None:
        with recording_work_policy(limits={WorkPlace.ARCHIVE_ENTRIES: 1}) as policy:
            await _execute(step_fields=_ROLE_STEP, bindings=[_binding(data=_KIT_DOCX)])

        assert WorkPlace.ARCHIVE_ENTRIES in {request.place for request in policy.requests}
        [job] = stub_engines.engine.jobs
        assert job.source == DocGenSource.LAYOUT

    async def test_a_run_binding_nothing_falls_back_silently(self, stub_engines: StubEngines, mocker: MockerFixture) -> None:
        warning_spy = mocker.spy(log, "warning")
        execution_data_spy = mocker.spy(PipeDocGen, "_register_execution_data")

        await _execute(step_fields=_ROLE_STEP, bindings=[_binding(data=_KIT_XLSX, doc_gen_format=DocGenFormat.XLSX)])

        (job,) = stub_engines.engine.jobs
        assert job.source == DocGenSource.LAYOUT
        assert stub_engines.check_requests == []
        assert not [call for call in warning_spy.call_args_list if call.args and call.args[0] == _SKIPPED_LOG_LINE]
        choice = _recorded_choice(spy=execution_data_spy)
        assert choice["reason"] == "no_binding"
        assert choice["offered_sha256"] is None

    @pytest.mark.parametrize(
        ("bound_data", "expected_reason", "expected_finding"),
        [
            pytest.param(_marked_docx(marker="nowhere"), "unavailable", "holds no file", id="not_held"),
            pytest.param(_KIT_XLSX, "unfit", "is an Excel workbook", id="another_format"),
        ],
    )
    async def test_a_bound_file_setup_cannot_use_leaves_the_step_on_its_fallback(
        self,
        stub_engines: StubEngines,
        mocker: MockerFixture,
        bound_data: bytes,
        expected_reason: str,
        expected_finding: str,
    ) -> None:
        execution_data_spy = mocker.spy(PipeDocGen, "_register_execution_data")

        await _execute(step_fields=_ROLE_STEP, bindings=[_binding(data=bound_data)])

        (job,) = stub_engines.engine.jobs
        assert job.source == DocGenSource.LAYOUT
        assert stub_engines.check_requests == []
        choice = _recorded_choice(spy=execution_data_spy)
        assert choice["reason"] == expected_reason
        assert expected_finding in choice["finding"]

    async def test_a_checker_that_fails_leaves_the_step_on_its_fallback_without_its_words(
        self, stub_engines: StubEngines, mocker: MockerFixture
    ) -> None:
        """The engine's own words may name the server's paths: the caller's execution data reads a fixed sentence instead."""
        mocker.patch.object(StubEngines, "check_template", side_effect=OSError("cannot open /srv/secret/engine.sock"))
        execution_data_spy = mocker.spy(PipeDocGen, "_register_execution_data")

        await _execute(step_fields=_ROLE_STEP, bindings=[_binding(data=_KIT_DOCX)])

        (job,) = stub_engines.engine.jobs
        assert job.source == DocGenSource.LAYOUT
        choice = _recorded_choice(spy=execution_data_spy)
        assert choice["reason"] == "unfit"
        assert choice["finding"] == "The engine's template check failed on the bound file."

    async def test_the_verdict_crosses_to_a_worker_that_composes_from_the_crate(
        self, stub_engines: StubEngines, remote_worker: WorkerLikePipeRun
    ) -> None:
        """A worker rebuilds the step from the crate and reads setup's verdict from the job's metadata, not from a check of its own."""
        stub_engines.field_reads = {_KIT_DOCX: _reads("invoice")}
        await _execute(step_fields=_ROLE_STEP, bindings=[_binding(data=_KIT_DOCX)])

        assert remote_worker.worker_pipes
        (job,) = stub_engines.engine.jobs
        assert job.template == _KIT_DOCX
        assert len(stub_engines.check_requests) == 1

    @pytest.mark.parametrize(
        ("kit_reads", "expected_reason", "expected_finding"),
        [
            pytest.param(
                _reads(),
                "uncovered",
                "The template bound to the role 'Letterhead' does not read the fields 'invoice.customer', 'invoice.number', which the "
                "step's template file 'invoice.docx' reads, so it would print without them.",
                id="a_shell_with_no_placeholder",
            ),
            pytest.param(
                _reads("invoice.number"),
                "uncovered",
                "The template bound to the role 'Letterhead' does not read the field 'invoice.customer', which the step's template "
                "file 'invoice.docx' reads, so it would print without them.",
                id="missing_one_field",
            ),
            pytest.param(
                None,
                "coverage_unknown",
                "The step's engine does not say which fields the template bound to the role 'Letterhead' reads, so the bound "
                "template is not shown to read the step's data.",
                id="the_engine_does_not_say_what_the_bound_file_reads",
            ),
        ],
    )
    async def test_a_bound_file_not_shown_to_read_the_step_s_fields_leaves_the_step_on_its_template_file(
        self,
        stub_engines: StubEngines,
        mocker: MockerFixture,
        kit_reads: TemplateFieldReads | None,
        expected_reason: str,
        expected_finding: str,
    ) -> None:
        stub_engines.field_reads = {_METHOD_DOCX: _reads("invoice.number", "invoice.customer")}
        if kit_reads is not None:
            stub_engines.field_reads[_KIT_DOCX] = kit_reads
        warning_spy = mocker.spy(log, "warning")
        execution_data_spy = mocker.spy(PipeDocGen, "_register_execution_data")

        await _execute(step_fields=_ROLE_STEP_WITH_FILE, bindings=[_binding(data=_KIT_DOCX)], submitted_files={"invoice.docx": _METHOD_DOCX})

        (job,) = stub_engines.engine.jobs
        assert job.template == _METHOD_DOCX
        choice = _recorded_choice(spy=execution_data_spy)
        assert choice["fallback"] == "template_file"
        assert choice["reason"] == expected_reason
        assert choice["finding"] == expected_finding
        assert choice["bound_sha256"] is None
        assert choice["offered_sha256"] == sha256_hex(_KIT_DOCX)
        skipped = [call.kwargs["fields"] for call in warning_spy.call_args_list if call.args and call.args[0] == _SKIPPED_LOG_LINE]
        assert [fields["verdict"] for fields in skipped] == [expected_reason]

    async def test_the_engine_not_saying_what_the_step_s_own_template_reads_leaves_the_coverage_unknown(
        self, stub_engines: StubEngines, mocker: MockerFixture
    ) -> None:
        stub_engines.field_reads = {_KIT_DOCX: _reads("invoice.number", "invoice.customer")}
        execution_data_spy = mocker.spy(PipeDocGen, "_register_execution_data")

        await _execute(step_fields=_ROLE_STEP_WITH_FILE, bindings=[_binding(data=_KIT_DOCX)], submitted_files={"invoice.docx": _METHOD_DOCX})

        (job,) = stub_engines.engine.jobs
        assert job.template == _METHOD_DOCX
        choice = _recorded_choice(spy=execution_data_spy)
        assert choice["reason"] == "coverage_unknown"
        assert choice["finding"] == (
            "The step's engine does not say which fields the step's template file 'invoice.docx' reads, so the bound template is not "
            "shown to read the step's data."
        )
        assert [request.template for request in stub_engines.field_read_requests] == [_KIT_DOCX, _METHOD_DOCX]

    @pytest.mark.parametrize(
        "kit_reads",
        [
            pytest.param(_reads("invoice.number", "invoice.customer"), id="equal"),
            pytest.param(_reads("invoice.number", "invoice.customer", "invoice.notes", "invoice.line_items[].amount"), id="superset"),
        ],
    )
    async def test_a_bound_file_reading_at_least_the_step_s_fields_is_printed(
        self, stub_engines: StubEngines, mocker: MockerFixture, kit_reads: TemplateFieldReads
    ) -> None:
        stub_engines.field_reads = {_METHOD_DOCX: _reads("invoice.number", "invoice.customer"), _KIT_DOCX: kit_reads}
        execution_data_spy = mocker.spy(PipeDocGen, "_register_execution_data")

        await _execute(step_fields=_ROLE_STEP_WITH_FILE, bindings=[_binding(data=_KIT_DOCX)], submitted_files={"invoice.docx": _METHOD_DOCX})

        (job,) = stub_engines.engine.jobs
        assert job.template == _KIT_DOCX
        choice = _recorded_choice(spy=execution_data_spy)
        assert choice["bound_sha256"] == sha256_hex(_KIT_DOCX)
        assert choice["reason"] is None

    async def test_with_no_template_file_a_bound_file_must_read_every_input(self, stub_engines: StubEngines, mocker: MockerFixture) -> None:
        stub_engines.field_reads = {_KIT_DOCX: _reads()}
        execution_data_spy = mocker.spy(PipeDocGen, "_register_execution_data")

        await _execute(step_fields=_ROLE_STEP, bindings=[_binding(data=_KIT_DOCX)])

        (job,) = stub_engines.engine.jobs
        assert job.source == DocGenSource.LAYOUT
        choice = _recorded_choice(spy=execution_data_spy)
        assert choice["fallback"] == "auto_layout"
        assert choice["reason"] == "uncovered"
        assert choice["finding"] == (
            "The template bound to the role 'Letterhead' does not read the input 'invoice', which the step prints in the auto-layout "
            "of its inputs, having no template file, so it would print without them."
        )
