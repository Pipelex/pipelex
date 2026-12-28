"""What one construct step has rendered and rebuilt so far, its nested tables included.

A construct builds one structure from many fields, each resolved on its own: a template field renders a text, and a
`from` field whose value is of another class than its target is written out (`model_dump`) and built again as the target.
Writing a value out writes a part it shares again at every place holding it, so what a chain of constructs rebuilds can
double at each step. `ConstructWork` is the one place that knows the step's totals: it asks the work policy about them,
and it builds a value once for all the fields that need it as the same class, so that they share it as fields copying a
value of their own class do.
"""

from collections.abc import Iterable
from typing import NamedTuple, TypeVar, cast

from pydantic import BaseModel

from pipelex.core.stuffs.repeated_values import RepeatsMeter
from pipelex.kernel.step_texts import StepTexts
from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work, is_work_policy_askable

_BuiltModel = TypeVar("_BuiltModel", bound=BaseModel)


class _RebuiltValue(NamedTuple):
    source: BaseModel
    """The value rebuilt, held so that no other object takes its `id` while the step runs."""

    built: BaseModel


class ConstructWork:
    """The texts and the copies of one construct step, shared by the composers of its nested tables."""

    def __init__(self) -> None:
        self.texts = StepTexts(place=WorkPlace.CONSTRUCT_TEXTS)
        self._copies_meter = RepeatsMeter()
        # By the `id` of the value and the class it was built as.
        self._rebuilt: dict[tuple[int, type[BaseModel]], _RebuiltValue] = {}

    def before_copies(self, *, values: Iterable[BaseModel]) -> None:
        """Say that each of these values is about to be written out and built again.

        Raises:
            WorkRefusedError: The work policy refuses the values the step writes out in all, these included.
        """
        if not is_work_policy_askable():
            return
        is_copying = False
        for value in values:
            self._copies_meter.add(value=value)
            is_copying = True
        if is_copying:
            check_work(place=WorkPlace.CONSTRUCT_COPIES, amounts={WorkMeasure.VALUES: self._copies_meter.written.values})

    def recall(self, *, source: BaseModel, target_class: type[_BuiltModel]) -> _BuiltModel | None:
        """The value built from `source` as `target_class` earlier in the step, or None."""
        rebuilt = self._rebuilt.get((id(source), target_class))
        return cast("_BuiltModel", rebuilt.built) if rebuilt is not None else None

    def remember(self, *, source: BaseModel, target_class: type[BaseModel], built: BaseModel) -> None:
        self._rebuilt[id(source), target_class] = _RebuiltValue(source=source, built=built)
