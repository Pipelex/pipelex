"""Unit tests for the `pipelex-dev check-hub-layering` AST guard."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from pipelex.cli.dev_cli.commands.hub_layering_guard import (
    KERNEL_LAYER_PACKAGES,
    HubLayeringViolation,
    HubLayeringViolationKind,
    find_violations_in_source,
    is_kernel_layer,
)
from tests.unit.pipelex.test_kernel_layer_import_closure import INTERPRETER_PACKAGES

#: Anchored on `tests/` by name rather than by a parent count. A depth index is not merely fragile
#: here, it is *silent*: `parents[6]` is the workspace root, which holds a sibling `pipelex/` checkout,
#: so a module moved one level shallower would validate the declaration against a different repo and
#: pass. That is the failure this track already hit once, in the golden-renderer test.
_REPO_ROOT = next(parent for parent in Path(__file__).resolve().parents if parent.name == "tests").parent

#: A kernel-layer module path, and a interpreter-layer one, for the same snippet.
RUNTIME_PATH = "pipelex/cogt/sample/worker.py"
INTERPRETER_PATH = "pipelex/pipeline/sample/runner.py"
TEST_PATH = "tests/helpers/sample_helpers.py"

#: The deleted single hub. This line *declares* the dead path as test data rather than referencing it,
#: so it carries the guard's own escape hatch — without it, the guard flags its own test suite.
DEAD_HUB = "pipelex.hub"  # hub-layering: ignore


def _violate(source: str, *, relative_path: str = RUNTIME_PATH) -> list[HubLayeringViolation]:
    """Run the guard over an inline snippet and return its violations."""
    return find_violations_in_source(source=textwrap.dedent(source), relative_path=relative_path)


def _kinds(violations: list[HubLayeringViolation]) -> set[HubLayeringViolationKind]:
    return {violation.kind for violation in violations}


class TestHubLayeringGuard:
    def test_kernel_layer_membership(self) -> None:
        """The declared kernel layer is matched on package boundaries, and `pipeline` is outside it."""
        assert is_kernel_layer(module_qname="pipelex.cogt.llm.llm_worker_abstract")
        assert is_kernel_layer(module_qname="pipelex.tools")
        assert not is_kernel_layer(module_qname="pipelex.pipeline.runner")
        # A package whose name merely starts with a kernel-layer name is not in the kernel layer.
        assert not is_kernel_layer(module_qname="pipelex.toolsmith.thing")

    def test_core_is_declared_as_one_whole_package(self) -> None:
        """`core/` is declared wholesale — one entry, no sub-entries — because nothing interpreter-layer
        is left inside it.

        Stated as a property of the declaration rather than as a list of member modules. Once
        `pipelex.core` is a single prefix entry, `is_kernel_layer` answers True for *any* string
        under it, so asserting ten real module names would carry the same one bit as asserting ten
        invented ones — an inventory, not an invariant. What is worth pinning is the shape that took
        the whole M1 track to reach: re-introducing a `pipelex.core.<sub>` entry would mean core has
        split again, and that is what fails here.
        """
        assert "pipelex.core" in KERNEL_LAYER_PACKAGES
        resplit = [package for package in KERNEL_LAYER_PACKAGES if package.startswith("pipelex.core.")]
        assert not resplit, (
            f"`pipelex.core` is declared wholesale, but these sub-package entries are declared too: {resplit}. "
            "A sub-entry means some of `core/` is being carved out again — either move the interpreter-layer "
            "module to `pipe_machinery`/`mthds_parsing` as M1 did, or record why the split is back."
        )

    def test_no_interpreter_package_is_declared_kernel_layer(self) -> None:
        """The two layer declarations are disjoint — derived from both, so neither can drift alone.

        `KERNEL_LAYER_PACKAGES` (this guard) and `INTERPRETER_PACKAGES` (the import-closure test) are
        the two halves of one partition, maintained in separate modules and never previously compared.
        Declaring a package in both would make the guard vouch for a package the closure test flags —
        each check would keep passing while contradicting the other.
        """
        for package in INTERPRETER_PACKAGES:
            qname = f"pipelex.{package}"
            assert not is_kernel_layer(module_qname=qname), (
                f"{qname} is named by the import-closure test's INTERPRETER_PACKAGES *and* matched by "
                "this guard's KERNEL_LAYER_PACKAGES. The two declarations describe opposite layers."
            )
            assert not is_kernel_layer(module_qname=f"{qname}.some_module")

    def test_declared_kernel_layer_names_only_real_packages(self) -> None:
        """Every declared entry resolves on disk — `is_kernel_layer` is a string predicate that cannot tell.

        A renamed or deleted package leaves its entry matching nothing, which makes the declaration
        quietly *narrower* than it reads: the transitive rule filters its domain through this predicate,
        so an entry that matches nothing removes modules from the check rather than adding them.
        """
        source_root = _REPO_ROOT / "pipelex"
        for package in KERNEL_LAYER_PACKAGES:
            relative = package.removeprefix("pipelex.").replace(".", "/")
            target = source_root / relative
            assert target.is_dir() or target.with_suffix(".py").is_file(), (
                f"KERNEL_LAYER_PACKAGES names {package!r}, which resolves to neither a package directory "
                f"nor a module file under {source_root}. A declared entry that matches nothing silently "
                f"shrinks the layer rule's domain instead of failing."
            )

    def test_the_plugin_split_left_both_halves_declared(self) -> None:
        """Splitting one declared package into two must leave two declarations, not one.

        `plugins/` was carved in half: the mechanism stayed, the built-in adapters became `providers/`.
        Both halves are kernel-layer, so the split moved no boundary — but it introduced one silent
        failure mode, and it runs the opposite way to intuition. Omitting an entry does not make the
        guard complain; it makes the guard go *quiet*. The transitive rule iterates only modules
        `is_kernel_layer` already accepts, so an undeclared package leaves the rule's domain rather
        than being reported by it, and the largest kernel-layer package would stop being checked
        while every gate stayed green. Nothing else in the suite catches that.

        Membership is the whole assertion, deliberately. `is_kernel_layer` matches by dotted prefix,
        so once an entry is present it answers True for *any* string beneath it — enumerating the
        adapters on disk would carry the same one bit as enumerating invented names, and would add a
        second failure mode (an adapter without an `__init__.py` is importable as a namespace package
        but would be silently skipped). See `test_core_is_declared_as_one_whole_package` above.
        """
        for package in ("pipelex.plugins", "pipelex.providers"):
            assert package in KERNEL_LAYER_PACKAGES, (
                f"{package} is one half of the plugin mechanism/adapter split and is not declared "
                "kernel-layer. Undeclared means unchecked, not flagged — add the covering entry."
            )

    def test_the_measured_clean_packages_stay_declared(self) -> None:
        """The four packages that were clean but undeclared must stay declared.

        `graph`, `tracing`, `observer` and `errors` load zero interpreter modules and always did —
        yet leaving them out of the tuple is what let `graph.graph_rendering` reach `interpreter_hub`
        through `pipeline.dry_run_pipeline` for a whole release with every gate green. Both the layer
        rule and the transitive rule filter their candidates through `is_kernel_layer`, so an
        undeclared package sits outside the rules' domain rather than being reported by them: **an
        undeclared package is not neutral, it is unpoliced.**

        That makes deletion the silent regression to guard, and nothing else in the suite catches it.
        The neighbouring checks all *iterate* the tuple — every entry resolves on disk, no entry is
        also an interpreter package — so they say nothing about a name that is simply gone. Same
        shape and same reasoning as `test_the_plugin_split_left_both_halves_declared` above, and
        membership is likewise the whole assertion: `is_kernel_layer` matches by dotted prefix, so
        the entry's presence is the one bit that matters.
        """
        for package in ("pipelex.graph", "pipelex.tracing", "pipelex.observer", "pipelex.errors"):
            assert package in KERNEL_LAYER_PACKAGES, (
                f"{package} was measured clean and declared kernel-layer, and is no longer in the "
                "declaration. Undeclared means unchecked, not flagged — restore the entry, or move "
                "whatever made it dirty to the layer it belongs to."
            )

    def test_the_boot_split_left_the_kernel_half_declared(self) -> None:
        """The kernel composition root must stay declared — and its interpreter half must not be.

        `pipelex.py` was carved in half the way the plugin manifests were: the runtime boot became
        `pipelex/runtime_boot.py`, and `Pipelex` became the interpreter boot that subclasses it. Only
        the kernel half is declarable, and declaring it is the entire reason the rule reaches it:
        both halves were undeclared before the split, which made the composition root — the one module
        that constructs *both* layers — the single largest unpoliced surface in the tree.

        The negative half of the assertion matters just as much. `pipelex.pipelex` imports
        `interpreter_hub` by construction, so declaring it would make the layer rule fail by design;
        a well-meaning "the boot should be kernel-layer, surely" edit is a plausible future mistake
        and this is what catches it.

        Membership is the whole assertion, for the same reason as the two tests above: `is_kernel_layer`
        matches by dotted prefix, so presence is the one bit that matters.
        """
        assert "pipelex.runtime_boot" in KERNEL_LAYER_PACKAGES, (
            "pipelex.runtime_boot is the kernel layer's composition root and is not declared "
            "kernel-layer. Undeclared means unchecked, not flagged — restore the entry, or move "
            "whatever made it dirty to the layer it belongs to."
        )
        assert "pipelex.pipelex" not in KERNEL_LAYER_PACKAGES, (
            "pipelex.pipelex is the *interpreter* half of the boot — it installs the InterpreterHub "
            "and constructs the method machinery — so declaring it kernel-layer makes the layer rule "
            "fail by design. Declare pipelex.runtime_boot instead; that is the half that stays clean."
        )

    def test_the_boot_tolerance_replay_stays_declared(self) -> None:
        """`pipelex.migration` and `pipelex.fix_ops` must stay declared — a kernel-layer boot runs them.

        A configuration file that fails validation is replayed through the migration engine before the
        boot gives up, so the engine and the applier it uses are part of the kernel layer's boot on any
        machine with a stale file. Both used to be interpreter-side: the applier lived under
        `pipelex.pipeline`, which the engine imported without ever reaching `interpreter_hub`, so every
        static gate stayed green while a stale file loaded interpreter modules into a kernel-only
        process. Membership is the whole assertion, for the reason the neighbouring tests give.
        """
        for package in ("pipelex.migration", "pipelex.fix_ops"):
            assert package in KERNEL_LAYER_PACKAGES, (
                f"{package} runs inside a kernel-layer boot that meets a stale configuration file, and it "
                "is no longer declared kernel-layer. Undeclared means unchecked, not flagged — restore the "
                "entry, or move whatever made it dirty to the layer it belongs to."
            )

    def test_the_pipelex_kernel_stays_declared(self) -> None:
        """`pipelex.kernel` must stay declared — it is the package the whole extraction exists to keep clean.

        The kernel holds the operator-execution semantics the interpreter's operator classes call
        into, and its contract is that a programmatic caller can invoke them on a `RuntimeBoot`-only
        process. One `interpreter_hub` reach anywhere inside it breaks that contract for every
        caller at once — so this is the package where the "undeclared is unpoliced" failure would
        cost the most, and it was declared in the same commit that created it rather than after a
        breach, unlike the four above.

        Deleting the entry is the silent regression: the layer rule and the transitive rule both
        filter through `is_kernel_layer`, and the `pipelex.exceptions` aggregate gate iterates this
        very tuple — so removing the entry takes the kernel out of *three* checks at once while
        every one of them keeps reporting PASSED. Membership is the whole assertion, for the reason
        the neighbouring tests give.
        """
        assert "pipelex.kernel" in KERNEL_LAYER_PACKAGES, (
            "pipelex.kernel holds the operator-execution semantics that must stay callable on a "
            "kernel-only boot, and it is no longer declared kernel-layer. Undeclared means "
            "unchecked, not flagged — restore the entry, or move whatever made it dirty to the "
            "layer it belongs to."
        )

    def test_the_hosted_run_package_stays_declared(self) -> None:
        """`pipelex.hosted` must stay declared: a hosted run boots nothing and must load no interpreter module.

        Its contract is that `pipelex run --hosted` works on a machine with no inference configured, which
        holds only while nothing in it reaches the interpreter. Deleting the entry takes it out of the layer
        rule, the transitive rule and the exceptions aggregate gate at once, with every one still passing.
        """
        assert "pipelex.hosted" in KERNEL_LAYER_PACKAGES, (
            "pipelex.hosted runs methods on the hosted API without booting, and it is no longer declared "
            "kernel-layer. Undeclared means unchecked, not flagged — restore the entry, or move whatever "
            "made it dirty to the layer it belongs to."
        )

    def test_kernel_layer_may_import_runtime_hub(self) -> None:
        """The permitted direction is never flagged — the kernel layer lives on `runtime_hub`."""
        violations = _violate(
            """
            from pipelex.runtime_hub import get_console, get_model_deck
            """
        )
        assert violations == []

    def test_kernel_layer_importing_interpreter_hub_is_a_violation(self) -> None:
        """`from pipelex.interpreter_hub import …` in the kernel layer is the forbidden arrow."""
        violations = _violate(
            """
            from pipelex.interpreter_hub import get_pipe_router
            """
        )
        assert _kinds(violations) == {HubLayeringViolationKind.INTERPRETER_HUB_IMPORT}
        assert violations[0].relative_path == RUNTIME_PATH
        assert violations[0].lineno == 2

    def test_plain_import_and_from_package_forms_are_caught(self) -> None:
        """`import pipelex.interpreter_hub` and `from pipelex import interpreter_hub` both resolve to the interpreter hub."""
        assert _kinds(_violate("import pipelex.interpreter_hub\n")) == {HubLayeringViolationKind.INTERPRETER_HUB_IMPORT}
        assert _kinds(_violate("import pipelex.interpreter_hub as hub\n")) == {HubLayeringViolationKind.INTERPRETER_HUB_IMPORT}
        assert _kinds(_violate("from pipelex import interpreter_hub\n")) == {HubLayeringViolationKind.INTERPRETER_HUB_IMPORT}

    def test_relative_import_of_interpreter_hub_is_caught(self) -> None:
        """A relative import is resolved against the file's own package, not taken at face value."""
        violations = _violate(
            """
            from ...interpreter_hub import get_library_manager
            """,
            relative_path="pipelex/cogt/sample/worker.py",
        )
        assert _kinds(violations) == {HubLayeringViolationKind.INTERPRETER_HUB_IMPORT}

    def test_multi_name_import_reports_one_violation(self) -> None:
        """One offending statement yields one violation, not one per imported name."""
        violations = _violate(
            """
            from pipelex.interpreter_hub import get_library_manager, get_pipe_library, get_required_pipe
            """
        )
        assert len(violations) == 1

    @pytest.mark.parametrize(
        "source",
        [
            # The `importlib.import_module` string form — invisible to every import-graph tool.
            pytest.param(
                """
                import importlib

                def resolve():
                    return importlib.import_module("pipelex.interpreter_hub")
                """,
                id="import_module_form",
            ),
            # A dotted attribute path under the interpreter hub — a `mocker.patch` target's shape.
            pytest.param('PATCH_TARGET = "pipelex.interpreter_hub.get_pipe_router"\n', id="attribute_path"),
        ],
    )
    def test_a_string_literal_naming_the_hub_is_caught(self, source: str) -> None:
        """A string literal naming the interpreter hub, as a module or as a dotted attribute path, is a violation."""
        assert _kinds(_violate(source)) == {HubLayeringViolationKind.INTERPRETER_HUB_REFERENCE}

    def test_prose_mentioning_the_hub_is_not_a_reference(self) -> None:
        """A docstring or message that merely names the module is not a reference — matching is exact-or-boundary."""
        violations = _violate(
            '''
            """The resolver `pipelex.interpreter_hub.set_interpreter_hub` installs at boot."""

            MESSAGE = "see pipelex.interpreter_hub for the interpreter half"
            '''
        )
        assert violations == []

    def test_runtime_hub_is_not_matched_by_the_dead_hub_rule(self) -> None:
        """`pipelex.runtime_hub` must not match `pipelex.hub` — boundary matching, not a substring test."""
        violations = _violate(
            """
            PATCH_TARGET = "pipelex.runtime_hub.get_console"
            """
        )
        assert violations == []

    def test_interpreter_layer_may_import_interpreter_hub(self) -> None:
        """Outside the declared kernel layer the layer rule does not apply."""
        violations = _violate(
            """
            from pipelex.interpreter_hub import get_pipe_router
            """,
            relative_path=INTERPRETER_PATH,
        )
        assert violations == []

    def test_type_checking_import_is_exempt_from_the_layer_rule(self) -> None:
        """A type-only import loads nothing, so it does not break the property the rule protects."""
        for test_expression in ("TYPE_CHECKING", "typing.TYPE_CHECKING"):
            violations = _violate(
                f"""
                if {test_expression}:
                    from pipelex.interpreter_hub import InterpreterHub
                """
            )
            assert violations == []

    def test_runtime_else_branch_of_type_checking_is_not_exempt(self) -> None:
        """The exemption covers the `TYPE_CHECKING` body only — its `else` runs at import time."""
        violations = _violate(
            """
            if TYPE_CHECKING:
                from pipelex.interpreter_hub import InterpreterHub
            else:
                from pipelex.interpreter_hub import InterpreterHub
            """
        )
        assert _kinds(violations) == {HubLayeringViolationKind.INTERPRETER_HUB_IMPORT}
        assert violations[0].lineno == 5

    def test_type_checking_on_an_unrelated_receiver_is_not_exempt(self) -> None:
        """The attributed form must be rooted at `typing` — any other receiver is a runtime condition.

        Matching the attribute name alone would let `settings.TYPE_CHECKING:` or a stub module's flag
        open an exempt block, which is a real import at runtime.
        """
        for receiver in ("settings", "compat", "not_typing"):
            violations = _violate(
                f"""
                if {receiver}.TYPE_CHECKING:
                    from pipelex.interpreter_hub import InterpreterHub
                """
            )
            assert _kinds(violations) == {HubLayeringViolationKind.INTERPRETER_HUB_IMPORT}, receiver

    def test_negated_type_checking_is_not_exempt(self) -> None:
        """`if not TYPE_CHECKING:` guards a runtime branch, so it earns no exemption."""
        violations = _violate(
            """
            if not TYPE_CHECKING:
                from pipelex.interpreter_hub import InterpreterHub
            """
        )
        assert _kinds(violations) == {HubLayeringViolationKind.INTERPRETER_HUB_IMPORT}

    def test_escape_hatch_suppresses_a_violation(self) -> None:
        """The inline marker suppresses one statement, including across a parenthesized block."""
        assert _violate("from pipelex.interpreter_hub import get_pipe_router  # hub-layering: ignore\n") == []
        assert (
            _violate(
                """
                from pipelex.interpreter_hub import (  # hub-layering: ignore
                    get_pipe_router,
                )
                """
            )
            == []
        )

    def test_dead_hub_import_is_a_violation_in_every_layer(self) -> None:
        """`pipelex.hub` is gone, so an import of it is dead code wherever it sits."""
        source = f"from {DEAD_HUB} import get_console\n"
        for relative_path in (RUNTIME_PATH, INTERPRETER_PATH, TEST_PATH):
            violations = _violate(source, relative_path=relative_path)
            assert _kinds(violations) == {HubLayeringViolationKind.DEAD_HUB_REFERENCE}

    def test_dead_hub_string_literal_is_a_violation_in_tests_too(self) -> None:
        """The `mocker.patch("pipelex.hub.get_console")` landmine: a string an ImportError never catches."""
        violations = _violate(f'mocker.patch("{DEAD_HUB}.get_console")\n', relative_path=TEST_PATH)
        assert _kinds(violations) == {HubLayeringViolationKind.DEAD_HUB_REFERENCE}

    def test_dead_hub_is_not_exempt_inside_type_checking(self) -> None:
        """The `TYPE_CHECKING` carve-out is for the layer rule only — a deleted module exists in no phase."""
        violations = _violate(f"if TYPE_CHECKING:\n    from {DEAD_HUB} import PipelexHub\n", relative_path=INTERPRETER_PATH)
        assert _kinds(violations) == {HubLayeringViolationKind.DEAD_HUB_REFERENCE}

    def test_tests_may_reference_the_interpreter_hub(self) -> None:
        """A test legitimately patches the interpreter hub; `tests.*` is in no declared layer."""
        violations = _violate(
            """
            mocker.patch("pipelex.interpreter_hub.get_pipe_router")
            from pipelex.interpreter_hub import get_library_manager
            """,
            relative_path=TEST_PATH,
        )
        assert violations == []

    def test_every_kind_names_a_remedy(self) -> None:
        """Each violation kind carries an actionable remedy, so a failure needs no re-run to act on."""
        for kind in HubLayeringViolationKind:
            assert kind.remedy
