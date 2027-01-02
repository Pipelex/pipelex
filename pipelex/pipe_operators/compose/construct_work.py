"""What one construct step has rendered and rebuilt so far, its nested tables included.

A construct builds one structure from many fields, each resolved on its own: a template field renders a text, and a
`from` field whose value is of another class than its target is written out (`model_dump`) and built again as the target.
Writing a value out writes a part it shares again at every place holding it, so what a chain of constructs rebuilds can
double at each step. `ConstructWork` is the one place that knows the step's totals: it asks the work policy about them,
and it builds a value once for all the fields that need it as the same class, so that they share it as fields copying a
value of their own class do.

What a step builds again is a copy of values the run holds already, so it is also held to the run's repetition limits
before it is built (`before_copies`), and the step tells the run's graph which values it copied (`copies`).
"""

from collections.abc import Iterable
from typing import NamedTuple, TypeVar, cast

from pydantic import BaseModel

from pipelex.core.stuffs.repeated_values import Repeats, RepeatsMeter, ensure_measured_repeats_within_limits, measure_own_size
from pipelex.kernel.step_texts import StepTexts
from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work, is_work_policy_askable

CONSTRUCT_COPIES_SLOT = "the values a construct builds again as another type"
"""The values a `ConstructWork` refuses, as its error names them."""

_BuiltModel = TypeVar("_BuiltModel", bound=BaseModel)


class _RebuiltValue(NamedTuple):
    source: BaseModel
    """The value rebuilt, held so that no other object takes its `id` while the step runs."""

    built: BaseModel


class ConstructWork:
    """The texts and the copies of one construct step, shared by the composers of its nested tables."""

    def __init__(self) -> None:
        self.texts = StepTexts(place=WorkPlace.CONSTRUCT_TEXTS)
        self.copies: list[tuple[object, object]] = []
        """Each value a `from` field of the step read, with what the structure built holds of it."""
        self._copies_meter = RepeatsMeter()
        # What writing out the values built again writes, those written out only to check them left out.
        self._rebuilt_values = 0
        self._rebuilt_characters = 0
        # By the `id` of the value and the class it was built as.
        self._rebuilt: dict[tuple[int, type[BaseModel]], _RebuiltValue] = {}

    def before_copies(self, *, values: Iterable[BaseModel], checked_values: Iterable[BaseModel] = ()) -> None:
        """Say that each of these values is about to be written out and built again.

        Args:
            values: The values built again, one entry for each time one is.
            checked_values: The values written out once more, only to check that they fit, which the output does not hold.

        Raises:
            RepeatedValuesOverLimitError: The values the step builds again in all, these included, repeat more than the
                run's repetition limits allow.
            WorkRefusedError: The work policy refuses the values the step writes out in all, these included.
        """
        is_copying = False
        for value in values:
            written_before = self._copies_meter.written
            self._copies_meter.add(value=value)
            written = self._copies_meter.written
            self._rebuilt_values += written.values - written_before.values
            self._rebuilt_characters += written.characters - written_before.characters
            is_copying = True
        if not is_copying:
            return
        self._ensure_copies_within_limits()
        if is_work_policy_askable():
            for checked_value in checked_values:
                self._copies_meter.add(value=checked_value)
            check_work(place=WorkPlace.CONSTRUCT_COPIES, amounts={WorkMeasure.VALUES: self._copies_meter.written.values})

    def before_plain_copy(self, *, value: object) -> None:
        """Say that a plain list or mapping is about to be built again when the structure holding it is validated.

        Only the container is built again, its scalars with it, and it keeps the contents it holds, which count as one
        value each. Nothing is written out for it, so the work policy is asked nothing.

        Raises:
            RepeatedValuesOverLimitError: The values the step builds again in all, these included, repeat more than the
                run's repetition limits allow.
        """
        own_size = measure_own_size(value=value)
        self._rebuilt_values += own_size.values
        self._rebuilt_characters += own_size.characters
        self._ensure_copies_within_limits()

    def _ensure_copies_within_limits(self) -> None:
        ensure_measured_repeats_within_limits(
            repeats=Repeats(values=self._rebuilt_values, characters=self._rebuilt_characters), slot=CONSTRUCT_COPIES_SLOT
        )

    def recall(self, *, source: BaseModel, target_class: type[_BuiltModel]) -> _BuiltModel | None:
        """The value built from `source` as `target_class` earlier in the step, or None."""
        rebuilt = self._rebuilt.get((id(source), target_class))
        return cast("_BuiltModel", rebuilt.built) if rebuilt is not None else None

    def remember(self, *, source: BaseModel, target_class: type[BaseModel], built: BaseModel) -> None:
        self._rebuilt[id(source), target_class] = _RebuiltValue(source=source, built=built)
