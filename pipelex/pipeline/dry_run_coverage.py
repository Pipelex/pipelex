"""What a validation sweep's dry runs covered: which pipes they ran, with which inputs, and which runs succeeded.

A validation proves each pipe of a method by dry-running it. A controller's dry run runs its whole subtree, so the pipes
it reaches are proven in that same pass; dry-running each of them again as its own root, as the sweep once did, ran a
pipe at depth d d+1 times. The sweep now watches every pipe run its dry runs make (`pipelex.pipe_machinery.pipe_run_watch`)
and records each one under its signature, :class:`PipeRunSignature`: the pipe, and everything about its run that can
change what its dry run finds. The pass of an entry point, the main pipe or a pipe the method exports, proves every pipe it runs
successfully (:meth:`DryRunCoverage.prove_succeeded_runs`): such a pipe is valid, whatever inputs its own dry run would
mock, and is never dry-run again as its own root. Only a pipe no entry point's pass ran successfully is dry-run as its
own root, and such a root whose own dry run would have the signature of a run that already succeeded takes that run's
verdict, a success with the warnings its subtree found, and runs nothing (`BundleValidator`). A run that failed is never
taken: the pipe is dry-run again, so its failure is located and worded as its own dry run meets it.

The signature holds, for each input the pipe needs (`needed_inputs()`), whether the memory holds it, holds a recorded
absence for it or holds nothing, and for a value its concept and the shape of its content, read all the way down: each
model's class and fields, each list's length and the shape of each of its items, and whether an optional field is
empty. Every length is kept because a template may index a list, at the top (`{{ docs[2].name }}`) or nested
(`{{ doc.items[2].name }}`), so a run on three items can succeed where its own dry run on two would fail.
It holds every run setting a controller passes that changes what the run
does: the output multiplicity asked for and whether the result is compared with it, the dynamic output concept, the batch
parameters and the extra parameters such as an injected `nb_output`. The run mode is the same for every run of a sweep.
It leaves out what only names or bounds the run: the name the result is stored under and its stuff code, which a batch
makes distinct for each branch, the pipe stack, which only makes a deeper run more likely to fail, and the run budgets,
which a sweep shares between its runs, so a run that succeeded under them would succeed alone.

The coverage is a context variable, scoped to one sweep, for the same reasons the sweep's failure recorder is one.
"""

import itertools
from collections import Counter
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import NamedTuple, cast

from pydantic import BaseModel

from pipelex.base_exceptions import ValidationErrorItem
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
from pipelex.pipe_machinery.pipe_run_watch import WatchedPipe, watching_pipe_runs
from pipelex.pipe_run.dry_run_warning_collector import DistinctWarnings, collecting_subtree_dry_run_warnings
from pipelex.pipe_run.pipe_run_params import PipeRunParams


class PipeRunSignature(NamedTuple):
    """A pipe run as far as its dry run's verdict goes: the pipe, what each of its inputs is, and the run settings.

    The pipe is told by its identity, ``pipe_key`` (`PipeAbstract.visit_key`), not by its ``pipe_ref``: a consumer and a
    dependency package may each declare a pipe of the same `domain.code`, and a run of one proves nothing of the other.
    ``pipe_ref`` names it for reading.
    """

    pipe_key: str
    pipe_ref: str
    inputs: tuple[str, ...]
    run_settings: tuple[str, ...]


# Past this depth a content's shape is not read: its signature is made unique, so its run is never taken for another's.
_MAX_SHAPE_DEPTH = 12
# Numbers the shapes left unread, each once in the process: an object's `id` would come back once it is freed, while the
# signature holding it is kept for the whole sweep, so a later value could share an earlier one's "unique" shape.
_unread_shape_numbers = itertools.count()


def _value_shape(*, value: object, depth: int) -> str:
    """The shape of a value, recursively: what a template or a binding reading into it can tell apart.

    A model is its class with the shape of each field, the extra fields a model that allows them holds included (a
    composite content keeps every component there), a list or a tuple the shape of each of its items in order, so its
    length too, a mapping the shape of each of its entries, and ``None`` is told from a value, so an optional field
    left empty differs from one filled. A scalar is its type alone. A value nested deeper than ``_MAX_SHAPE_DEPTH``
    gets a shape no other run shares, since its run's verdict cannot be vouched for by another's.
    """
    if depth > _MAX_SHAPE_DEPTH:
        return f"unread:{next(_unread_shape_numbers)}"
    if value is None:
        return "none"
    if isinstance(value, BaseModel):
        fields = ",".join(
            f"{field_name}={_value_shape(value=getattr(value, field_name), depth=depth + 1)}" for field_name in type(value).model_fields
        )
        extra = value.model_extra
        if extra:
            extra_fields = ",".join(
                sorted(f"+{extra_name}={_value_shape(value=extra_value, depth=depth + 1)}" for extra_name, extra_value in extra.items())
            )
            fields = f"{fields},{extra_fields}" if fields else extra_fields
        return f"{type(value).__name__}({fields})"
    if isinstance(value, (list, tuple)):
        sequence = cast("Sequence[object]", value)
        return f"[{','.join(_value_shape(value=item, depth=depth + 1) for item in sequence)}]"
    if isinstance(value, Mapping):
        mapping = cast("Mapping[object, object]", value)
        entries = ",".join(sorted(f"{key!r}:{_value_shape(value=item, depth=depth + 1)}" for key, item in mapping.items()))
        return f"{{{entries}}}"
    return type(value).__name__


def _content_shape(*, content: StuffContent) -> str:
    """The shape of a content, nested values included (see :func:`_value_shape`).

    Every list length is kept, a nested one as much as the top-level one: a pipe whose template indexes a list
    (`{{ docs[2].name }}`, `{{ doc.items[2].name }}`) succeeds on three items and fails on two, so two runs on lists of
    different lengths may reach different verdicts. A list content is named as such rather than by its class, whose
    name carries the item type it was parametrized with, if any.
    """
    if isinstance(content, ListContent):
        list_content = cast("ListContent[StuffContent]", content)
        return f"list[{','.join(_value_shape(value=item, depth=1) for item in list_content.items)}]"
    return _value_shape(value=content, depth=0)


def _input_signature(*, name: str, working_memory: WorkingMemory) -> str:
    """What the memory holds for one input: a value with its concept and shape, a recorded absence, or nothing."""
    stuff = working_memory.get_optional_stuff(name)
    if stuff is not None:
        return f"{name}=value:{stuff.concept.concept_ref}:{_content_shape(content=stuff.content)}"
    if working_memory.get_optional_absence(name) is not None:
        return f"{name}=absent"
    return f"{name}=missing"


def _run_settings_signature(*, pipe_run_params: PipeRunParams) -> tuple[str, ...]:
    """The run settings that change what a run does (see the module docstring for those it leaves out)."""
    batch_params = pipe_run_params.batch_params.model_dump_json() if pipe_run_params.batch_params is not None else "none"
    params = ",".join(f"{key}={value!r}" for key, value in sorted(pipe_run_params.params.items()))
    return (
        f"run_mode={pipe_run_params.run_mode}",
        f"is_mock_usage={pipe_run_params.is_mock_usage}",
        f"output_multiplicity={pipe_run_params.output_multiplicity!r}",
        f"is_output_multiplicity_compared={pipe_run_params.is_output_multiplicity_compared}",
        f"dynamic_output_concept_ref={pipe_run_params.dynamic_output_concept_ref}",
        f"batch_params={batch_params}",
        f"params={params}",
    )


class DryRunCoverage:
    """The pipe runs one sweep's dry runs made, each under its signature, and the warnings of each that succeeded.

    Installed as the watcher of every pipe run of the sweep (:meth:`watch`), it counts each run and, when the run returns,
    records its signature as succeeded with the warnings its subtree found.
    """

    def __init__(self) -> None:
        # The names of the inputs each pipe needs, read once per pipe: a controller's walks its subtree.
        self._needed_input_names: dict[int, tuple[str, ...]] = {}
        # The warnings of each run that succeeded, by its pipe's identity (`PipeRunSignature.pipe_key`), then by its signature.
        # A pipe is a key only while a success of it stands.
        self._succeeded: dict[str, dict[PipeRunSignature, list[ValidationErrorItem]]] = {}
        # The pipes a run of which succeeded since the last entry point's pass was held as proof: each one's ref, by identity.
        self._newly_succeeded_pipes: dict[str, str] = {}
        # The pipes an entry point's pass ran successfully, which no root dry run runs again: each one's ref, by identity.
        self._proven_pipes: dict[str, str] = {}
        self._executions: Counter[PipeRunSignature] = Counter()
        self._reused: Counter[PipeRunSignature] = Counter()

    def signature_of(self, *, pipe: WatchedPipe, working_memory: WorkingMemory, pipe_run_params: PipeRunParams) -> PipeRunSignature:
        """The signature of a run of ``pipe`` on ``working_memory`` with ``pipe_run_params``, read before it runs."""
        needed_input_names = self._needed_input_names.get(id(pipe))
        if needed_input_names is None:
            needed_input_names = tuple(sorted(pipe.needed_inputs().declared_names))
            self._needed_input_names[id(pipe)] = needed_input_names
        return PipeRunSignature(
            pipe_key=pipe.visit_key,
            pipe_ref=pipe.pipe_ref,
            inputs=tuple(_input_signature(name=name, working_memory=working_memory) for name in needed_input_names),
            run_settings=_run_settings_signature(pipe_run_params=pipe_run_params),
        )

    @contextmanager
    def watch(self, *, pipe: WatchedPipe, working_memory: WorkingMemory, pipe_run_params: PipeRunParams) -> Generator[None, None, None]:
        """Count one run of ``pipe``, and record its signature as succeeded, with its subtree's warnings, if it returns.

        A run that raises leaves through here untouched and records nothing.
        """
        signature = self.signature_of(pipe=pipe, working_memory=working_memory, pipe_run_params=pipe_run_params)
        self._executions[signature] += 1
        with collecting_subtree_dry_run_warnings() as subtree_warnings:
            yield
        succeeded_runs = self._succeeded.setdefault(signature.pipe_key, {})
        if signature not in succeeded_runs:
            succeeded_runs[signature] = subtree_warnings.warnings if subtree_warnings is not None else []
            self._newly_succeeded_pipes[signature.pipe_key] = signature.pipe_ref

    def has_succeeded_runs_of(self, *, pipe: WatchedPipe) -> bool:
        """Whether a run of this pipe succeeded in the sweep, whatever its signature."""
        return pipe.visit_key in self._succeeded

    def succeeded_warnings(self, *, signature: PipeRunSignature) -> list[ValidationErrorItem] | None:
        """The warnings of a run with this signature that succeeded, None when no such run succeeded."""
        warnings = self._succeeded.get(signature.pipe_key, {}).get(signature)
        if warnings is None:
            return None
        return list(warnings)

    def forget(self, *, signature: PipeRunSignature) -> None:
        """Drop a success recorded under this signature, which a root run that then failed recorded before its root checks.

        `watch` records a run as succeeded once the pipe's own run returns, but a root run goes on to checks only a root's
        output meets, such as its values repeating past the run's limits (`PipeRun`). A root run failing one of them must
        not leave a success behind for a later root dry run of the same signature to take.
        """
        succeeded_runs = self._succeeded.get(signature.pipe_key)
        if succeeded_runs is None or succeeded_runs.pop(signature, None) is None:
            return
        if not succeeded_runs:
            del self._succeeded[signature.pipe_key]
            self._newly_succeeded_pipes.pop(signature.pipe_key, None)

    def prove_succeeded_runs(self) -> None:
        """Hold every pipe a run of which has succeeded so far as proven: called once an entry point's pass is over.

        The pass of an entry point, the main pipe or an export, runs its pipes on the values the method itself passes
        them, so a pipe it ran successfully is valid as the method runs it. A root dry run of that pipe on mocked inputs
        would only judge it on values the method never gives it, such as a mocked list of another length.
        """
        self._proven_pipes.update(self._newly_succeeded_pipes)
        self._newly_succeeded_pipes.clear()

    def is_proven(self, *, pipe: WatchedPipe) -> bool:
        """Whether an entry point's pass ran this pipe successfully (see :meth:`prove_succeeded_runs`)."""
        return pipe.visit_key in self._proven_pipes

    def proven_warnings(self, *, pipe: WatchedPipe) -> list[ValidationErrorItem]:
        """The warnings the succeeded runs of this pipe found, each once, in the order they were recorded."""
        warnings = DistinctWarnings()
        for recorded_warnings in self._succeeded.get(pipe.visit_key, {}).values():
            for warning in recorded_warnings:
                warnings.add(warning=warning)
        return warnings.listed()

    def note_reused(self, *, signature: PipeRunSignature) -> None:
        """Note that a dry run took the verdict of an earlier run with this signature instead of running."""
        self._reused[signature] += 1

    @property
    def executions(self) -> Counter[PipeRunSignature]:
        """How many times each signature ran, every pipe run of the sweep counted."""
        return Counter(self._executions)

    @property
    def reused(self) -> Counter[PipeRunSignature]:
        """How many times a dry run took the verdict of each signature instead of running."""
        return Counter(self._reused)

    @property
    def proven_pipe_refs(self) -> set[str]:
        """The refs of the pipes an entry point's pass ran successfully."""
        return set(self._proven_pipes.values())

    @property
    def run_pipe_keys(self) -> set[str]:
        """The pipes the sweep's dry runs ran, by identity (`PipeRunSignature.pipe_key`), not by ref."""
        return {signature.pipe_key for signature in self._executions}


_dry_run_coverage: ContextVar[DryRunCoverage | None] = ContextVar("dry_run_coverage", default=None)


def get_dry_run_coverage() -> DryRunCoverage | None:
    """The coverage of the sweep in scope, None outside a sweep."""
    return _dry_run_coverage.get()


@contextmanager
def scoped_dry_run_coverage() -> Generator[DryRunCoverage, None, None]:
    """Open the coverage of one sweep, and have it watch every pipe run made inside this scope."""
    coverage = DryRunCoverage()
    token = _dry_run_coverage.set(coverage)
    try:
        with watching_pipe_runs(watcher=coverage):
            yield coverage
    finally:
        _dry_run_coverage.reset(token)


class PipeReachWalk:
    """The walk of what each of several entry points can run among the same pipes, which goes through each pipe once.

    What a pipe reaches does not depend on the entry point reaching it, so a pipe an earlier entry point reached is not gone
    through again: the walk from each one gives what it reaches that none before it did.
    """

    def __init__(self, *, pipes: Sequence[PipeAbstract]) -> None:
        self._pipes_by_ref: dict[str, PipeAbstract] = {}
        for pipe in pipes:
            self._pipes_by_ref.setdefault(pipe.pipe_ref, pipe)
        # The pipes gone through so far, by the object's identity: two pipes may share a ref, each with its own dependencies.
        self._seen: set[int] = set()

    def newly_reached_from(self, *, entry_pipe: PipeAbstract) -> list[PipeAbstract]:
        """The pipes ``entry_pipe`` can run that no walk before this one reached, in the order of :func:`pipes_reached_from`."""
        reached: list[PipeAbstract] = []
        stack: list[PipeAbstract] = [entry_pipe]
        while stack:
            pipe = stack.pop()
            if id(pipe) in self._seen:
                continue
            self._seen.add(id(pipe))
            reached.append(pipe)
            dependencies = [self._pipes_by_ref.get(pipe_code) for pipe_code in sorted(pipe.pipe_dependencies())]
            stack.extend(dependency for dependency in reversed(dependencies) if dependency is not None)
        return reached


def pipes_reached_from(*, main_pipe: PipeAbstract, pipes: Sequence[PipeAbstract]) -> list[PipeAbstract]:
    """The pipes among ``pipes`` that ``main_pipe`` can run, itself first, each once, in the order a depth-first walk meets them.

    A controller reaches the pipes it names (`pipe_dependencies()`: a sequence's steps, a parallel's branches, a batch's
    branch pipe, a condition's outcomes). Its references are qualified when its bundle loads, so each is matched with the
    pipe of that ref among ``pipes``. A reference to none of them, such as one to another package's pipe, is not followed:
    what such a pipe runs is not the method's to validate, and a dry run reaching it notes what it ran.
    """
    return PipeReachWalk(pipes=pipes).newly_reached_from(entry_pipe=main_pipe)


def ordered_callers_first(pipes: Sequence[PipeAbstract]) -> list[PipeAbstract]:
    """``pipes`` in an order where a pipe comes after the pipes among them that run it, when they run it.

    The pipes no other one among them runs come first, each followed by what it reaches, depth first, then any left over by
    a cycle in their original order. Dry-running them in this order lets each pipe find the run its callers made of it.
    """
    called_refs: set[str] = set()
    for pipe in pipes:
        called_refs.update(pipe_code for pipe_code in pipe.pipe_dependencies() if pipe_code != pipe.pipe_ref)
    pipes_by_ref: dict[str, list[PipeAbstract]] = {}
    for pipe in pipes:
        pipes_by_ref.setdefault(pipe.pipe_ref, []).append(pipe)
    ordered: list[PipeAbstract] = []
    placed: set[int] = set()
    reach_walk = PipeReachWalk(pipes=pipes)
    for pipe in pipes:
        if pipe.pipe_ref in called_refs:
            continue
        for reached in reach_walk.newly_reached_from(entry_pipe=pipe):
            for listed in pipes_by_ref.get(reached.pipe_ref, []):
                if id(listed) not in placed:
                    placed.add(id(listed))
                    ordered.append(listed)
    ordered.extend(pipe for pipe in pipes if id(pipe) not in placed)
    return ordered
