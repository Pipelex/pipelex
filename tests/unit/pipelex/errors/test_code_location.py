from __future__ import annotations

import sys
from types import ModuleType, TracebackType
from typing import TYPE_CHECKING, Any

import pytest
from mthds.protocol.problem.registry import CoreCode

from pipelex.base_exceptions import PipelexError, iter_cause_chain
from pipelex.errors.code_location import CodeLocation, RaiseSite, find_raise_site, is_runtime_module, reported_raise_site
from pipelex.errors.failure_problem import failure_problem
from pipelex.errors.problem import PipelexProblem, ProblemView
from pipelex.errors.unexpected_failure import make_unexpected_failure

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

# A value a run carries, which a frame's local holds and no code location may.
_PLANTED_RUN_DATA = "invoice-9921-iban-FR7630006000011234567890189"

# A library's code: it raises a foreign error from a local holding the run's data, as a third-party package would.
_LIBRARY_SOURCE = """\
def parse_amount(value):
    planted_local = value
    raise NotImplementedError(planted_local)
"""

# The runtime's code: it calls into the library, as `render_jinja2_async` calls into asyncio.
_RUNTIME_SOURCE = """\
def render_step(value):
    return parse_amount(value)
"""

# The runtime's code raising a Pipelex error of its own, with no foreign error below it.
_RUNTIME_RAISING_SOURCE = """\
def check_step(value):
    raise PipelexError("the step refused its input")
"""


def _module_namespace(*, source: str, module: str, filename: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """The globals of a module compiled from ``source`` as if imported from ``filename`` under the name ``module``."""
    namespace: dict[str, Any] = {"__name__": module, **(extra or {})}
    exec(compile(source, filename, "exec"), namespace)
    return namespace


def _library() -> dict[str, Any]:
    return _module_namespace(source=_LIBRARY_SOURCE, module="acme_amounts.parsing", filename="/opt/venv/lib/site-packages/acme_amounts/parsing.py")


def _runtime_calling_the_library() -> dict[str, Any]:
    return _module_namespace(
        source=_RUNTIME_SOURCE,
        module="pipelex.tools.amounts",
        filename="/home/jane/.venv/lib/site-packages/pipelex/tools/amounts.py",
        extra={"parse_amount": _library()["parse_amount"]},
    )


def _caught(*, function: Any, value: str) -> BaseException:
    try:
        function(value)
    except (NotImplementedError, PipelexError) as exc:
        return exc
    msg = "the function did not raise"
    raise AssertionError(msg)


class TestCodeLocation:
    def test_a_foreign_error_names_its_own_frame_and_the_runtimes_call_into_it(self) -> None:
        """The stand-in's own traceback is not where the fault began: its foreign cause's is."""
        foreign = _caught(function=_runtime_calling_the_library()["render_step"], value=_PLANTED_RUN_DATA)
        stand_in = make_unexpected_failure(error=foreign)

        raised_at = find_raise_site(chain=iter_cause_chain(stand_in))

        assert raised_at is not None
        assert raised_at.innermost == CodeLocation(module="acme_amounts.parsing", function="parse_amount", line=3)
        assert raised_at.runtime == CodeLocation(module="pipelex.tools.amounts", function="render_step", line=2)

    def test_a_fault_raised_in_the_runtimes_own_code_is_named_once(self) -> None:
        namespace = _module_namespace(
            source=_RUNTIME_RAISING_SOURCE,
            module="pipelex.pipe_operators.checks",
            filename="/srv/app/pipelex/pipe_operators/checks.py",
            extra={"PipelexError": PipelexError},
        )
        error = _caught(function=namespace["check_step"], value=_PLANTED_RUN_DATA)

        raised_at = find_raise_site(chain=iter_cause_chain(error))

        assert raised_at == RaiseSite(innermost=CodeLocation(module="pipelex.pipe_operators.checks", function="check_step", line=2))

    def test_an_error_never_raised_has_no_raise_site(self) -> None:
        assert find_raise_site(chain=iter_cause_chain(make_unexpected_failure(error=KeyError("never raised")))) is None

    @pytest.mark.parametrize(
        "filename",
        ["/Users/jane/acme/methods/note_funcs/filing.py", "C:\\Users\\jane\\acme\\methods\\note_funcs\\filing.py"],
        ids=["posix", "windows"],
    )
    def test_a_module_named_from_its_files_path_is_named_by_the_files_base_name(self, filename: str) -> None:
        """A method's Python file is imported under a name spelled from its absolute path, which names the machine's directories."""
        namespace = _module_namespace(source=_LIBRARY_SOURCE, module="_Users_jane_acme_methods_note_funcs_filing", filename=filename)
        error = _caught(function=namespace["parse_amount"], value=_PLANTED_RUN_DATA)

        raised_at = find_raise_site(chain=iter_cause_chain(error))

        assert raised_at is not None
        assert raised_at.innermost == CodeLocation(module="filing.py", function="parse_amount", line=3)
        assert "jane" not in raised_at.model_dump_json()

    def test_a_package_module_is_named_by_its_package(self) -> None:
        namespace = _module_namespace(source=_LIBRARY_SOURCE, module="acme_amounts", filename="/opt/venv/lib/site-packages/acme_amounts/__init__.py")
        error = _caught(function=namespace["parse_amount"], value=_PLANTED_RUN_DATA)

        raised_at = find_raise_site(chain=iter_cause_chain(error))

        assert raised_at is not None
        assert raised_at.innermost.module == "acme_amounts"

    @pytest.mark.parametrize(
        ("module", "is_runtime"),
        [
            ("pipelex", True),
            ("pipelex.tools.jinja2.jinja2_rendering", True),
            ("pipelex_api.routes", True),
            ("pipelexity.core", False),
            ("asyncio.events", False),
            ("filing.py", False),
        ],
    )
    def test_the_runtimes_own_code_is_the_pipelex_package_and_its_siblings(self, module: str, is_runtime: bool) -> None:
        assert is_runtime_module(module=module) is is_runtime

    def test_an_unexpected_failures_problem_says_where_it_was_raised_and_never_a_value(self) -> None:
        foreign = _caught(function=_runtime_calling_the_library()["render_step"], value=_PLANTED_RUN_DATA)

        problem = make_unexpected_failure(error=foreign).to_problem(view=ProblemView.OPERATOR)

        assert problem.code == CoreCode.RUNTIME_UNEXPECTED
        assert problem.diagnostics is not None
        assert problem.diagnostics.raised_at is not None
        assert problem.diagnostics.raised_at.innermost.function == "parse_amount"
        wire = problem.to_wire()
        assert wire["diagnostics"]["raised_at"] == {
            "innermost": {"module": "acme_amounts.parsing", "function": "parse_amount", "line": 3},
            "runtime": {"module": "pipelex.tools.amounts", "function": "render_step", "line": 2},
        }
        assert _PLANTED_RUN_DATA not in str(wire)
        assert "/home/jane" not in str(wire)

    def test_the_raise_site_travels_with_a_packed_problem(self) -> None:
        """A problem packed where the traceback exists and recovered across a transport boundary keeps where it was raised."""
        foreign = _caught(function=_runtime_calling_the_library()["render_step"], value=_PLANTED_RUN_DATA)
        packed = make_unexpected_failure(error=foreign).to_problem(view=ProblemView.OPERATOR).to_wire()

        recovered = PipelexProblem.model_validate(packed)

        assert recovered.diagnostics is not None
        assert recovered.diagnostics.raised_at == RaiseSite(
            innermost=CodeLocation(module="acme_amounts.parsing", function="parse_amount", line=3),
            runtime=CodeLocation(module="pipelex.tools.amounts", function="render_step", line=2),
        )

    def test_the_caller_view_carries_no_raise_site(self) -> None:
        foreign = _caught(function=_runtime_calling_the_library()["render_step"], value=_PLANTED_RUN_DATA)

        problem = make_unexpected_failure(error=foreign).to_problem(view=ProblemView.CALLER)

        assert problem.diagnostics is None

    def test_a_local_commands_foreign_failure_says_where_it_was_raised(self) -> None:
        foreign = _caught(function=_runtime_calling_the_library()["render_step"], value=_PLANTED_RUN_DATA)

        problem = failure_problem(error=foreign)

        assert problem.diagnostics is not None
        assert problem.diagnostics.raised_at is not None
        assert problem.diagnostics.raised_at.innermost.module == "acme_amounts.parsing"

    def test_a_raise_site_named_by_names_is_kept(self) -> None:
        written = RaiseSite(
            innermost=CodeLocation(module="filing.py", function="file_note", line=8),
            runtime=CodeLocation(module="pipelex.pipe_operators.func.pipe_func_transported_entrypoint", function="<module>", line=None),
        )

        assert reported_raise_site(written=written.model_dump()) == written

    @pytest.mark.parametrize(
        ("written_innermost", "kept_innermost"),
        [
            (
                {"module": "cannot file the note 'confidential-patient-diagnosis'", "function": "file_note", "line": 8},
                CodeLocation(module="<unreadable>", function="file_note", line=8),
            ),
            (
                {"module": "/Users/jane/acme/filing.py", "function": "file_note", "line": 8},
                CodeLocation(module="<unreadable>", function="file_note", line=8),
            ),
            ({"module": "x" * 300, "function": "file_note", "line": 8}, CodeLocation(module="<unreadable>", function="file_note", line=8)),
            (
                {"module": "report.html", "function": "top-level template code", "line": 3},
                CodeLocation(module="report.html", function="<unreadable>", line=3),
            ),
        ],
        ids=["sentence", "path", "past_the_bound", "jinja_template_frame"],
    )
    def test_a_name_that_is_no_plain_name_is_kept_as_unreadable(self, written_innermost: dict[str, Any], kept_innermost: CodeLocation) -> None:
        """A name written another way is replaced, and the location keeps its line, its other name and the runtime frame beside it."""
        runtime = {"module": "pipelex.pipe_operators.func.pipe_func_transported_entrypoint", "function": "main", "line": 40}

        kept = reported_raise_site(written={"innermost": written_innermost, "runtime": runtime})

        assert kept == RaiseSite(innermost=kept_innermost, runtime=CodeLocation.model_validate(runtime))
        assert "confidential" not in str(kept)
        assert "jane" not in str(kept)

    @pytest.mark.parametrize(
        "forged_innermost",
        [
            {"module": "filing.py", "function": "file_note", "line": "eight"},
            {"module": "filing.py", "function": "file_note", "line": -8},
            {"module": "filing.py"},
            "filing.py:8 in file_note",
        ],
        ids=["line_not_a_number", "negative_line", "members_missing", "not_an_object"],
    )
    def test_an_innermost_frame_that_is_no_location_drops_the_raise_site(self, forged_innermost: Any) -> None:
        assert reported_raise_site(written={"innermost": forged_innermost}) is None

    @pytest.mark.parametrize(
        "forged_runtime",
        [
            {"module": "pipelex.x", "function": "run", "line": -4},
            {"module": "pipelex.x", "function": "run", "line": "x"},
            "junk",
        ],
        ids=["negative_line", "line_not_a_number", "not_an_object"],
    )
    def test_a_runtime_frame_written_another_way_is_dropped_alone(self, forged_runtime: Any) -> None:
        innermost = {"module": "filing.py", "function": "file_note", "line": 8}

        kept = reported_raise_site(written={"innermost": innermost, "runtime": forged_runtime})

        assert kept == RaiseSite(innermost=CodeLocation(module="filing.py", function="file_note", line=8))

    def test_members_a_far_process_added_are_not_kept(self) -> None:
        written = {"innermost": {"module": "filing.py", "function": "file_note", "line": 8, "locals": {"value": "x"}}}

        kept = reported_raise_site(written=written)

        assert kept is not None
        assert kept.model_dump() == {"innermost": {"module": "filing.py", "function": "file_note", "line": 8}, "runtime": None}

    def test_a_frame_with_no_line_reads_with_none(self) -> None:
        """The interpreter gives no line for an instruction that has none, and reading such a frame must not raise."""
        error = _caught(function=_library()["parse_amount"], value=_PLANTED_RUN_DATA)
        assert error.__traceback__ is not None
        last = error.__traceback__
        while last.tb_next is not None:
            last = last.tb_next
        # An instruction offset past the code's line table, with no line given, reads as no line at all.
        lineless = TracebackType(None, last.tb_frame, 10**6, -1)
        assert lineless.tb_lineno is None  # type: ignore[comparison-overlap]

        raised_at = find_raise_site(chain=[error.with_traceback(lineless)])

        assert raised_at == RaiseSite(innermost=CodeLocation(module="acme_amounts.parsing", function="parse_amount", line=None))
        assert raised_at is not None
        assert raised_at.innermost.label == "acme_amounts.parsing in parse_amount"

    @pytest.mark.parametrize("filename", ["", ".", "/"], ids=["empty", "dot", "root"])
    def test_code_compiled_with_no_file_name_reads_as_generated(self, filename: str) -> None:
        namespace = _module_namespace(source=_LIBRARY_SOURCE, module="acme_amounts.parsing", filename=filename)
        error = _caught(function=namespace["parse_amount"], value=_PLANTED_RUN_DATA)

        raised_at = find_raise_site(chain=iter_cause_chain(error))

        assert raised_at == RaiseSite(innermost=CodeLocation(module="<generated>", function="parse_amount", line=3))

    def test_generated_code_in_a_module_named_from_its_files_path_names_no_path(self, mocker: MockerFixture) -> None:
        """A dataclass's generated methods run as `<string>` in the globals of a method file named from its absolute path."""
        path_named = "_Users_jane_acme_methods_note_funcs_filing"
        method_module = ModuleType(path_named)
        method_module.__file__ = "/Users/jane/acme/methods/note_funcs/filing.py"
        mocker.patch.dict(sys.modules, {path_named: method_module})
        namespace = _module_namespace(source=_LIBRARY_SOURCE, module=path_named, filename="<string>")
        error = _caught(function=namespace["parse_amount"], value=_PLANTED_RUN_DATA)

        raised_at = find_raise_site(chain=iter_cause_chain(error))

        assert raised_at == RaiseSite(innermost=CodeLocation(module="<string>", function="parse_amount", line=3))

    def test_generated_code_in_an_imported_module_keeps_the_modules_name(self, mocker: MockerFixture) -> None:
        library_module = ModuleType("acme_amounts.parsing")
        library_module.__file__ = "/opt/venv/lib/site-packages/acme_amounts/parsing.py"
        mocker.patch.dict(sys.modules, {"acme_amounts.parsing": library_module})
        namespace = _module_namespace(source=_LIBRARY_SOURCE, module="acme_amounts.parsing", filename="<string>")
        error = _caught(function=namespace["parse_amount"], value=_PLANTED_RUN_DATA)

        raised_at = find_raise_site(chain=iter_cause_chain(error))

        assert raised_at is not None
        assert raised_at.innermost.module == "acme_amounts.parsing"

    @pytest.mark.parametrize(
        ("module", "filename"),
        [
            ("_Users_jane_acme_pipelex_helpers", "/Users/jane/acme/pipelex_helpers.py"),
            ("_Users_jane_acme_pipelex", "/Users/jane/acme/pipelex.py"),
            ("pipelex_helpers", "/Users/jane/acme/pipelex_helpers.py"),
        ],
        ids=["path_named_sibling_prefix", "path_named_package_name", "imported_by_its_name"],
    )
    def test_a_method_file_named_like_the_runtime_is_not_the_runtime(self, module: str, filename: str) -> None:
        """A method file is user code, whatever its name reads, even imported by a name its file's path checks out."""
        namespace = _module_namespace(source=_RUNTIME_SOURCE, module=module, filename=filename, extra={"parse_amount": _library()["parse_amount"]})
        error = _caught(function=namespace["render_step"], value=_PLANTED_RUN_DATA)

        raised_at = find_raise_site(chain=iter_cause_chain(error))

        assert raised_at == RaiseSite(innermost=CodeLocation(module="acme_amounts.parsing", function="parse_amount", line=3))

    def test_a_sibling_distributions_package_is_the_runtime(self, mocker: MockerFixture) -> None:
        sibling_package = ModuleType("pipelex_acme_plugin")
        sibling_package.__path__ = ["/opt/venv/lib/site-packages/pipelex_acme_plugin"]
        mocker.patch.dict(sys.modules, {"pipelex_acme_plugin": sibling_package})
        namespace = _module_namespace(
            source=_RUNTIME_SOURCE,
            module="pipelex_acme_plugin.steps",
            filename="/opt/venv/lib/site-packages/pipelex_acme_plugin/steps.py",
            extra={"parse_amount": _library()["parse_amount"]},
        )
        error = _caught(function=namespace["render_step"], value=_PLANTED_RUN_DATA)

        raised_at = find_raise_site(chain=iter_cause_chain(error))

        assert raised_at is not None
        assert raised_at.runtime == CodeLocation(module="pipelex_acme_plugin.steps", function="render_step", line=2)
