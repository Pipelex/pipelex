"""Unit tests for the `pipelex-dev check-keyword-only` AST guard."""

from __future__ import annotations

import textwrap

import pytest

from pipelex.cli.dev_cli.commands.keyword_only_guard import (
    SubjectGrant,
    Violation,
    ViolationKind,
    find_violations_in_source,
)


def _grant(key: str, *, param: str) -> dict[str, SubjectGrant]:
    """A one-entry grants mapping for an inline snippet."""
    return {key: SubjectGrant(param=param, rationale="test grant")}


def _violate(
    source: str,
    *,
    module_qname: str = "pipelex.sample.module",
    relative_path: str = "pipelex/sample/module.py",
    grants: dict[str, SubjectGrant] | None = None,
) -> list[Violation]:
    """Run the guard over an inline snippet and return its violations."""
    return find_violations_in_source(textwrap.dedent(source), module_qname=module_qname, relative_path=relative_path, grants=grants or {})


def _keys(violations: list[Violation]) -> set[str]:
    return {violation.key for violation in violations}


def _kinds(violations: list[Violation]) -> set[ViolationKind]:
    return {violation.kind for violation in violations}


class TestCheckKeywordOnly:
    def test_violation_two_positional_non_subject(self) -> None:
        """Subject plus several positional-or-keyword params is a violation."""
        violations = _violate(
            """
            def build_pipe(spec, dry_run, retries, validate):
                ...
            """
        )
        assert _keys(violations) == {"pipelex/sample/module.py::build_pipe"}

    @pytest.mark.parametrize(
        ("source", "expected_key"),
        [
            pytest.param(
                """
                def copy_file(source_path, target_path):
                    ...
                """,
                "pipelex/sample/module.py::copy_file",
                id="subject-plus-one-more-positional",
            ),
            pytest.param(
                """
                class FooBuilder:
                    def build(self, spec, options):
                        ...
                """,
                "pipelex/sample/module.py::FooBuilder.build",
                id="self-dropped",
            ),
            pytest.param(
                """
                class Bar:
                    @classmethod
                    def make(cls, source, target):
                        ...
                """,
                "pipelex/sample/module.py::Bar.make",
                id="cls-dropped",
            ),
            pytest.param(
                """
                class Box:
                    def __store(self, key, value):
                        ...
                """,
                "pipelex/sample/module.py::Box.__store",
                id="half-dunder-is-not-a-dunder",
            ),
            pytest.param(
                """
                def ____(subject, other):
                    ...
                """,
                "pipelex/sample/module.py::____",
                id="bare-underscores-are-not-a-dunder",
            ),
            pytest.param(
                """
                def safe(spec, dry_run):  # kw-only: ignore
                    ...

                def unsafe(spec, dry_run):
                    ...
                """,
                "pipelex/sample/module.py::unsafe",
                id="escape-hatch-covers-its-own-def-only",
            ),
            pytest.param(
                """
                async def fetch(url, retries, timeout):
                    ...
                """,
                "pipelex/sample/module.py::fetch",
                id="async-def",
            ),
        ],
    )
    def test_violation_is_keyed_by_its_def(self, source: str, expected_key: str) -> None:
        assert _keys(_violate(source)) == {expected_key}

    @pytest.mark.parametrize(
        ("source", "key", "param"),
        [
            pytest.param(
                """
                def render(node):
                    ...
                """,
                "pipelex/sample/module.py::render",
                "node",
                id="lone-subject",
            ),
            pytest.param(
                """
                def truncate(text, *, max_length=80):
                    ...
                """,
                "pipelex/sample/module.py::truncate",
                "text",
                id="subject-plus-keyword-only-option",
            ),
            pytest.param(
                """
                def lookup(key: int | str):
                    ...
                """,
                "pipelex/sample/module.py::lookup",
                "key",
                id="union-with-a-non-literal-member",
            ),
            pytest.param(
                """
                class Foo:
                    def render(self, node):
                        ...
                """,
                "pipelex/sample/module.py::Foo.render",
                "node",
                id="self-dropped-then-subject",
            ),
            pytest.param(
                """
                def dispatch(subject, *args, **kwargs):
                    ...
                """,
                "pipelex/sample/module.py::dispatch",
                "subject",
                id="args-and-kwargs-do-not-count",
            ),
        ],
    )
    def test_granted_shapes_are_compliant(self, source: str, key: str, param: str) -> None:
        assert _violate(source, grants=_grant(key, param=param)) == []

    def test_ungranted_lone_subject_is_a_violation(self) -> None:
        """A positional subject without a grant is a violation — the generic Exception 1 is gone."""
        violations = _violate(
            """
            def render(node):
                ...
            """
        )
        assert _keys(violations) == {"pipelex/sample/module.py::render"}
        assert _kinds(violations) == {ViolationKind.UNGRANTED_SUBJECT}

    def test_ungranted_subject_plus_keyword_only_is_a_violation(self) -> None:
        """The strict-all scope: subject-plus-kwonly defs need a grant just like lone-subject defs."""
        violations = _violate(
            """
            def truncate(text, *, max_length=80):
                ...
            """
        )
        assert _kinds(violations) == {ViolationKind.UNGRANTED_SUBJECT}

    def test_grant_param_mismatch_is_a_violation(self) -> None:
        """A grant whose recorded param no longer matches the def's subject is a violation (symmetric staleness)."""
        violations = _violate(
            """
            def render(new_name):
                ...
            """,
            grants=_grant("pipelex/sample/module.py::render", param="node"),
        )
        assert _kinds(violations) == {ViolationKind.GRANT_PARAM_MISMATCH}
        assert "node" in violations[0].detail
        assert "new_name" in violations[0].detail

    def test_missing_star_dominates_subject_rules(self) -> None:
        """A def with a second positional param reports missing-star, even when its subject is granted."""
        violations = _violate(
            """
            def build_pipe(spec, options):
                ...
            """,
            grants=_grant("pipelex/sample/module.py::build_pipe", param="spec"),
        )
        assert _kinds(violations) == {ViolationKind.MISSING_STAR}

    def test_same_qualname_defs_share_one_grant(self) -> None:
        """@overload-style same-qualname defs collapse onto one key; a single grant covers them all (D11)."""
        source = """
            def parse(spec, *, strict=False):
                ...

            def parse(spec):
                ...
            """
        assert _violate(source, grants=_grant("pipelex/sample/module.py::parse", param="spec")) == []

    def test_same_qualname_defs_must_all_match_the_grant(self) -> None:
        """When same-qualname defs disagree with the recorded param, each mismatching def is flagged."""
        source = """
            def parse(spec):
                ...

            def parse(data):
                ...
            """
        violations = _violate(source, grants=_grant("pipelex/sample/module.py::parse", param="spec"))
        assert _kinds(violations) == {ViolationKind.GRANT_PARAM_MISMATCH}
        assert len(violations) == 1

    def test_literal_bool_subject_banned_even_with_grant(self) -> None:
        """A bool subject is a violation no matter what — a grant cannot cover it."""
        violations = _violate(
            """
            def do_doctor_cmd(fix: bool):
                ...
            """,
            grants=_grant("pipelex/sample/module.py::do_doctor_cmd", param="fix"),
        )
        assert _kinds(violations) == {ViolationKind.LITERAL_SUBJECT}

    def test_literal_int_and_float_subjects_banned(self) -> None:
        """Int and float subjects are banned like bool."""
        violations = _violate(
            """
            def retry(count: int):
                ...

            def scale(factor: float):
                ...
            """
        )
        assert _kinds(violations) == {ViolationKind.LITERAL_SUBJECT}
        assert len(violations) == 2

    def test_literal_optional_and_union_forms_banned(self) -> None:
        """Optional[X] / X | None / Union[X, None] forms of literal types are banned too."""
        violations = _violate(
            """
            def f1(flag: Optional[bool]):
                ...

            def f2(flag: bool | None):
                ...

            def f3(count: Union[int, None]):
                ...

            def f4(count: None | int):
                ...
            """
        )
        assert _kinds(violations) == {ViolationKind.LITERAL_SUBJECT}
        assert len(violations) == 4

    def test_str_and_unannotated_subjects_stay_grantable(self) -> None:
        """Str subjects are the house style and unannotated subjects are not provably literal — both grantable."""
        source = """
            def by_code(pipe_code: str):
                ...

            def render(node):
                ...
            """
        grants = {
            "pipelex/sample/module.py::by_code": SubjectGrant(param="pipe_code", rationale="test grant"),
            "pipelex/sample/module.py::render": SubjectGrant(param="node", rationale="test grant"),
        }
        assert _violate(source, grants=grants) == []

    @pytest.mark.parametrize(
        "source",
        [
            pytest.param(
                """
                def version_callback(value: bool):  # kw-only: ignore
                    ...

                def render(node):  # kw-only: ignore
                    ...
                """,
                id="escape-hatch-beats-subject-rules",
            ),
            pytest.param(
                """
                def build_pipe(spec, dry_run, retries):  # kw-only: ignore
                    ...
                """,
                id="escape-hatch",
            ),
            pytest.param(
                """
                class Box:
                    def __setitem__(self, key, value):
                        ...
                """,
                id="dunder",
            ),
            pytest.param(
                """
                class Model:
                    @field_validator("name", mode="before")
                    def normalize(cls, value, info):
                        ...
                """,
                id="pydantic-field-validator",
            ),
            pytest.param(
                """
                class Model:
                    @model_validator
                    def check(self, value, info):
                        ...
                """,
                id="pydantic-model-validator-bare",
            ),
            pytest.param(
                """
                @graph_app.command(name="show")
                def show(path, fmt, output):
                    ...
                """,
                id="typer-command-decorator-on-any-receiver",
            ),
            pytest.param(
                """
                @pytest.fixture(scope="session")
                def my_fixture(request, config, tmp_path):
                    ...
                """,
                id="pytest-fixture",
            ),
            pytest.param(
                """
                @fixture(scope="session")
                def my_fixture(request, config, tmp_path):
                    ...
                """,
                id="bare-fixture",
            ),
            pytest.param(
                """
                @pass_context
                async def text_format(context, value, text_format=None):
                    ...
                """,
                id="jinja2-pass-context",
            ),
            pytest.param(
                """
                @jinja2.pass_environment
                def my_filter(environment, value, arg):
                    ...
                """,
                id="jinja2-attributed-pass-environment",
            ),
            pytest.param(
                """
                class Impl:
                    @override
                    def _store(self, data, key, content_type):
                        ...
                """,
                id="override",
            ),
            pytest.param(
                """
                def serve(host: Annotated[str, typer.Argument(help="host")], port: Annotated[int, typer.Option()]):
                    ...
                """,
                id="typer-annotated-without-decorator",
            ),
            pytest.param(
                """
                def serve(host: Annotated[str, Argument(help="host")], port: Annotated[int, Option()]):
                    ...
                """,
                id="bare-typer-annotated",
            ),
        ],
    )
    def test_carveouts_and_escape_hatch_are_skipped(self, source: str) -> None:
        """A framework, or the base of an override, calls these defs positionally, so no parameter shape is a violation."""
        assert _violate(source) == []

    def test_exception_2_allowlisted_symmetric_tuple_skipped(self) -> None:
        """An allowlisted symmetric tuple is exempt entirely."""
        violations = _violate(
            """
            def set_env(key, value):
                ...
            """,
            module_qname="pipelex.system.environment",
            relative_path="pipelex/system/environment.py",
        )
        assert violations == []

    def test_allowlist_requires_both_name_and_path(self) -> None:
        """Same qualified name in the wrong file is NOT exempt by the allowlist."""
        violations = _violate(
            """
            def set_env(key, value):
                ...
            """,
            module_qname="pipelex.elsewhere",
            relative_path="pipelex/elsewhere.py",
        )
        assert _keys(violations) == {"pipelex/elsewhere.py::set_env"}

    def test_escape_hatch_survives_form_feed_earlier_in_file(self) -> None:
        r"""A form-feed before an escaped def must not shift line indexing off the marker.

        ``str.splitlines()`` splits on ``\x0c`` but ``ast`` line numbers do not, so a form-feed earlier
        in the file used to make the escape-hatch lookup read the marker off the wrong physical line — a
        false-positive violation on an explicitly-suppressed def (which would wrongly block a hook edit).
        """
        source = 'page = "one\x0ctwo"\ndef safe(spec, dry_run):  # kw-only: ignore\n    return spec\n'
        violations = find_violations_in_source(source, module_qname="pipelex.sample.module", relative_path="pipelex/sample/module.py", grants={})
        assert violations == []

    def test_nested_function_qualified_name(self) -> None:
        """Nested defs are inspected and qualified through their enclosing scope."""
        violations = _violate(
            """
            class Outer:
                def method(self, subject):
                    def inner(first, second):
                        ...
            """,
            grants=_grant("pipelex/sample/module.py::Outer.method", param="subject"),
        )
        assert _keys(violations) == {"pipelex/sample/module.py::Outer.method.inner"}
