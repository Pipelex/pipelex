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

from collections.abc import Collection, Iterable, Iterator, Mapping
from types import UnionType
from typing import Any, NamedTuple, TypeVar, Union, cast, get_args, get_origin

from pydantic import BaseModel

from pipelex.core.stuffs.repeated_values import Repeats, RepeatsMeter, ensure_measured_repeats_within_limits, measure_own_size
from pipelex.kernel.step_texts import StepTexts
from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work, is_work_policy_askable
from pipelex.tools.typing.annotation_utils import unwrap_optional_and_annotated

CONSTRUCT_COPIES_SLOT = "the values a construct builds again as another type"
"""The values a `ConstructWork` refuses, as its error names them."""

_BuiltModel = TypeVar("_BuiltModel", bound=BaseModel)


class _RebuiltValue(NamedTuple):
    source: BaseModel
    """The value rebuilt, held so that no other object takes its `id` while the step runs."""

    built: BaseModel


def _type_building_again(*, container: object, annotation: Any) -> Any:
    """The arm of a field's type that builds a plain list or mapping again when it is validated, or None when it is kept as it is.

    Pydantic builds a container again for a type naming one, and hands it over untouched to `Any`.
    """
    unwrapped = unwrap_optional_and_annotated(annotation=annotation)
    arms = get_args(unwrapped) if get_origin(unwrapped) in {Union, UnionType} else (unwrapped,)
    for arm in arms:
        arm_type = unwrap_optional_and_annotated(annotation=arm)
        built_class = get_origin(arm_type) or arm_type
        if not isinstance(built_class, type) or built_class is object:
            continue
        is_named = issubclass(built_class, (Mapping, BaseModel))
        if is_named if isinstance(container, Mapping) else issubclass(built_class, Collection) and not is_named:
            return arm_type
    return None


def _typed_parts(*, container: object, built_type: Any) -> Iterator[tuple[object, Any]]:
    """Each part of a container its type names a type for, with that type."""
    type_args = [arg for arg in get_args(built_type) if arg is not Ellipsis]
    if isinstance(container, Mapping):
        mapping = cast("Mapping[object, object]", container)
        if isinstance(built_type, type) and issubclass(built_type, BaseModel):
            for name, part in mapping.items():
                field_info = built_type.model_fields.get(name) if isinstance(name, str) else None
                if field_info is not None:
                    yield part, field_info.annotation
        elif len(type_args) == 2:
            for part in mapping.values():
                yield part, type_args[1]
    elif type_args:
        for index_part, part in enumerate(cast("Iterable[object]", container)):
            yield part, type_args[min(index_part, len(type_args) - 1)]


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

    def before_plain_copy(self, *, value: object, annotation: Any) -> None:
        """Say that a plain list or mapping is about to be built again when the structure holding it is validated.

        The container is built again, its scalars with it, and so is each list or mapping inside it that the field's type
        names a type for, at every place holding it. Whatever else it holds is kept, and counts as one value. Nothing is
        written out for it, so the work policy is asked nothing.

        Args:
            value: The list or mapping handed over to the field.
            annotation: The type of the field. One that admits anything keeps the value as it is, which counts nothing.

        Raises:
            RepeatedValuesOverLimitError: The values the step builds again in all, these included, repeat more than the
                run's repetition limits allow.
        """
        stack: list[tuple[object, Any]] = [(value, annotation)]
        is_outermost = True
        while stack:
            container, container_annotation = stack.pop()
            if isinstance(container, (str, bytes, bytearray, BaseModel)) or not isinstance(container, Collection):
                continue
            built_type = _type_building_again(container=cast("object", container), annotation=container_annotation)
            if built_type is None:
                continue
            own_size = measure_own_size(value=cast("object", container))
            # The container holding an inner one counted the one value it is.
            self._rebuilt_values += own_size.values if is_outermost else own_size.values - 1
            self._rebuilt_characters += own_size.characters
            is_outermost = False
            self._ensure_copies_within_limits()
            stack.extend(_typed_parts(container=cast("object", container), built_type=built_type))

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
