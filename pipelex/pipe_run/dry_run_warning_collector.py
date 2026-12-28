"""The warnings a validation sweep collects from the dry runs it makes.

A dry run can find something an author should hear about without failing: the warning findings of a
`PipeDocGen` step's template check are the first such thing. They belong in the verdict's advisory
`warnings`, beside the static lints, and the verdict is composed long after the pipe that found them has
returned. So a sweep whose caller reports them (`collect_dry_run_warnings`, which the validate surfaces pass)
collects them while each pipe's dry run is in flight, and keeps them on that pipe's `DryRunOutput`, from which
the composition point reads them (`pipelex.pipeline.advisory_warnings`).

The collector is a context variable, scoped by the sweep to one pipe's dry run, for the same reasons the
sweep's failure recorder is one: the asyncio tasks a controller's fan-out spawns inherit it, so a pipe run
deep inside a sequence or a batch reports to the same collector, and concurrent sweeps never mix.

A dry run that no sweep collects has no verdict to put a warning in, and its pipe logs the warning instead
(see :func:`report_dry_run_warning`): `pipelex run --dry-run`, and every sweep whose caller reports no verdict
of its own, such as `pipelex fix bundle` or `pipelex build inputs`, so no warning is dropped unseen.

Inside a sweep's collector, each pipe run the sweep watches opens a collector of its own whose warnings also reach the
collectors around it (:func:`collecting_subtree_dry_run_warnings`): what one pipe run found, its subtree's runs included,
is then known by itself, so a later dry run of that pipe with the same inputs can take it instead of running again
(`pipelex.pipeline.dry_run_coverage`).
"""

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar

from pipelex.base_exceptions import ValidationErrorItem


class DistinctWarnings:
    """Warnings each kept once, in the order they first came.

    An item holds lists and a mapping, so it cannot be a key itself: it is looked for among the items of the same message and
    locators alone, rather than among all of them.
    """

    def __init__(self) -> None:
        self._warnings: list[ValidationErrorItem] = []
        self._warnings_by_locators: dict[tuple[str | None, ...], list[ValidationErrorItem]] = {}

    def add(self, *, warning: ValidationErrorItem) -> None:
        """Keep the warning, unless an equal one is kept already."""
        locators = (
            warning.message,
            warning.pipe_code,
            warning.domain_code,
            warning.source,
            warning.field_path,
            warning.field_name,
            warning.template_file,
            warning.template_location,
        )
        alike_warnings = self._warnings_by_locators.setdefault(locators, [])
        if warning not in alike_warnings:
            alike_warnings.append(warning)
            self._warnings.append(warning)

    def listed(self) -> list[ValidationErrorItem]:
        """The warnings kept so far, in a list of the caller's own."""
        return list(self._warnings)


class DryRunWarningCollector:
    """The warnings one pipe's dry run found, in the order they were found, each once.

    A pipe can be run several times within one dry run, such as a step a batch runs for each item, and each
    run finds the same warning again; it is kept once. A collector with a ``parent`` hands each warning on to it as it
    is found, so the outer collector keeps the order in which the warnings were found.
    """

    def __init__(self, *, parent: "DryRunWarningCollector | None" = None) -> None:
        self._warnings = DistinctWarnings()
        self._parent = parent

    def add(self, *, warning: ValidationErrorItem) -> None:
        self._warnings.add(warning=warning)
        if self._parent is not None:
            self._parent.add(warning=warning)

    @property
    def warnings(self) -> list[ValidationErrorItem]:
        return self._warnings.listed()


_dry_run_warning_collector: ContextVar[DryRunWarningCollector | None] = ContextVar("dry_run_warning_collector", default=None)


@contextmanager
def collecting_dry_run_warnings() -> Generator[DryRunWarningCollector, None, None]:
    """Collect the warnings of the dry runs made inside this scope, for the sweep that opened it."""
    collector = DryRunWarningCollector()
    token = _dry_run_warning_collector.set(collector)
    try:
        yield collector
    finally:
        _dry_run_warning_collector.reset(token)


@contextmanager
def collecting_subtree_dry_run_warnings() -> Generator[DryRunWarningCollector | None, None, None]:
    """Collect the warnings found inside this scope apart, while still handing each to the collector around it.

    Yields None, and collects nothing, when no collector is in scope: the warnings are then logged where they are found.
    """
    parent = _dry_run_warning_collector.get()
    if parent is None:
        yield None
        return
    collector = DryRunWarningCollector(parent=parent)
    token = _dry_run_warning_collector.set(collector)
    try:
        yield collector
    finally:
        _dry_run_warning_collector.reset(token)


def report_dry_run_warning(*, warning: ValidationErrorItem) -> bool:
    """Hand a warning to the sweep collecting this dry run's warnings.

    Returns:
        True when a sweep took it for its caller's verdict; False when no sweep collects this dry run's warnings,
        in which case the caller logs it, since nothing else will report it.
    """
    collector = _dry_run_warning_collector.get()
    if collector is None:
        return False
    collector.add(warning=warning)
    return True
