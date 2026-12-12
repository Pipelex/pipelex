from __future__ import annotations

from typing import Any

import pytest
from mthds.protocol.problem.registry import CoreCode

from pipelex.base_exceptions import PipelexError, iter_cause_chain
from pipelex.errors.code_location import CodeLocation, RaiseSite, find_raise_site, is_runtime_module, reported_raise_site
from pipelex.errors.failure_problem import failure_problem
from pipelex.errors.problem import PipelexProblem, ProblemView
from pipelex.errors.unexpected_failure import make_unexpected_failure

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

    def test_a_module_named_from_its_files_path_is_named_by_the_files_base_name(self) -> None:
        """A method's Python file is imported under a name spelled from its absolute path, which names the machine's directories."""
        namespace = _module_namespace(
            source=_LIBRARY_SOURCE, module="_Users_jane_acme_methods_note_funcs_filing", filename="/Users/jane/acme/methods/note_funcs/filing.py"
        )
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

        assert reported_raise_site(written=written) == written

    @pytest.mark.parametrize(
        "forged_module",
        ["cannot file the note 'confidential-patient-diagnosis'", "/Users/jane/acme/filing.py", "x" * 300],
        ids=["sentence", "path", "past_the_bound"],
    )
    def test_an_innermost_frame_written_another_way_drops_the_raise_site(self, forged_module: str) -> None:
        written = RaiseSite(innermost=CodeLocation(module=forged_module, function="file_note", line=8))

        assert reported_raise_site(written=written) is None

    def test_a_runtime_frame_written_another_way_is_dropped_alone(self) -> None:
        innermost = CodeLocation(module="filing.py", function="file_note", line=8)
        written = RaiseSite(innermost=innermost, runtime=CodeLocation(module="pipelex.x", function="file note for jane", line=-4))

        assert reported_raise_site(written=written) == RaiseSite(innermost=innermost)

    def test_members_a_far_process_added_are_not_kept(self) -> None:
        written = RaiseSite.model_validate({"innermost": {"module": "filing.py", "function": "file_note", "line": 8, "locals": {"value": "x"}}})

        kept = reported_raise_site(written=written)

        assert kept is not None
        assert kept.model_dump() == {"innermost": {"module": "filing.py", "function": "file_note", "line": 8}, "runtime": None}
