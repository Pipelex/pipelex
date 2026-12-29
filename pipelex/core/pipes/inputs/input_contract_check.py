"""The entry pipe's input contract check, as a request a content generator answers beside the stored texts it reads.

The input gate checks a caller's value against the contract facts and options of its slot (`StuffSpec.contract_facts`,
`StuffSpec.choice_values`). Its pattern searches share budgets measured in wall time, so the check runs where wall time
is allowed: the content generator's ``check_input_contracts`` leaf, which first reads the stored texts the check needs,
as its ``load_stored_texts`` leaf reads them, then checks every value and answers the texts with the verdict. A runtime
that runs pipes as replayable workflow code runs that leaf as an activity, whose recorded result every replay reads back
the same; the in-process generator runs it in process. Either way the gate keeps the texts on its contents and raises the
refusal the verdict names.

Only a `Text` or a `Number` carries a value a slot's facts constrain (`carried_value`), so the request carries those
values alone, each as a plain `TextContent` or `NumberContent` holding only what the check reads (`_checked_value_of`):
a value of a concept refining `Text` or `Number` is an instance of a class the method's bundle generated, which a
process that never loaded the bundle cannot decode, and a stored text already loaded here holds its text in a private
attribute that no dump carries. So a value travels inline when this process holds it, a text it has loaded included,
and as a reference whose text the leaf reads otherwise. A stored value of another kind is still read, so the gate holds
it loaded as before, but has nothing to check.
"""

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator

from pipelex.core.concepts.contract_fact_projection import carried_field_name, carried_value, contract_break
from pipelex.core.pipes.run_input_threads import run_input_work
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.native_content import native_content_of
from pipelex.core.stuffs.number_content import NumberContent
from pipelex.core.stuffs.stored_value_content import STORED_VALUE_REFERENCE_FIELDS
from pipelex.core.stuffs.text_content import TextContent
from pipelex.language.contract_facts import PatternSearchBudget, charging_pattern_searches_to
from pipelex.system.work_policy import WorkMeasure, WorkPlace, WorkRefusal, check_work
from pipelex.tools.uri.uri_read_scope import UriReference

if TYPE_CHECKING:
    from pipelex.core.stuffs.stuff_content import StuffContent

#: Why a value the check could not read is refused rather than let through unchecked.
UNREAD_VALUE_MESSAGE = "its stored value could not be read to check it"


class InputContractSlot(BaseModel):
    """One constrained slot of the entry pipe: what its slot declares, and the values the caller gave it.

    Attributes:
        contract_facts: The slot's contract facts.
        choice_values: The slot's option values, `None` when it declares none.
        values: The slot's values that carry something to check, in order: one, or each item of a list, each as a
            plain `TextContent` or `NumberContent` holding only what the check reads (`_checked_value_of`).
    """

    model_config = ConfigDict(frozen=True)

    contract_facts: dict[str, Any] = Field(default_factory=dict)
    choice_values: list[str] | None = None
    values: list[TextContent | NumberContent]

    @field_validator("values", mode="after")
    @classmethod
    def _carry_each_value_as_its_native_class(cls, values: list[TextContent | NumberContent]) -> list[TextContent | NumberContent]:
        """Each value as the check carries it, so a worker that never loaded the method's bundle decodes it."""
        return [_checked_value_of(content=content) for content in values]


class InputContractCheck(BaseModel):
    """What the ``check_input_contracts`` leaf checks.

    Attributes:
        uri_references: The stored texts to read, as ``load_stored_texts`` reads them, one per URL.
        slots: The constrained slots, by slot name, in the entry pipe's order.
    """

    model_config = ConfigDict(frozen=True)

    uri_references: list[UriReference]
    slots: dict[str, InputContractSlot]


class InputContractBreak(BaseModel):
    """The first value found breaking its slot's contract.

    Attributes:
        input_name: The slot whose value breaks its contract.
        message: Why, as a sentence.
        field: The field of the content carrying the value, `text` or `number`.
        work_refusal: The work policy's refusal to search the value for its slot's pattern, `None` for any other break.
    """

    model_config = ConfigDict(frozen=True)

    input_name: str
    message: str
    field: str
    work_refusal: WorkRefusal | None = None


class InputContractVerdict(BaseModel):
    """What the ``check_input_contracts`` leaf answers.

    Attributes:
        texts: The stored texts read, decoded as UTF-8, in the order of the check's ``uri_references``.
        contract_break: The first value breaking its slot's contract, `None` when every value honours its slot's.
    """

    model_config = ConfigDict(frozen=True)

    texts: list[str]
    contract_break: InputContractBreak | None = None


def make_input_contract_check(
    *, roots: Mapping[str, Any], constrained_specs: Mapping[str, StuffSpec], uri_references: list[UriReference]
) -> InputContractCheck:
    """The check of the given contents of constrained slots, with the stored texts the leaf is to read first.

    Args:
        roots: The content of each constrained slot the run holds, by slot name.
        constrained_specs: The spec of each slot declaring contract facts or options, by slot name.
        uri_references: The stored texts under the roots still to read, one per URL.
    """
    slots: dict[str, InputContractSlot] = {}
    for input_name, root_content in roots.items():
        stuff_spec = constrained_specs[input_name]
        contents: list[Any] = list(cast("ListContent[StuffContent]", root_content).items) if isinstance(root_content, ListContent) else [root_content]
        slots[input_name] = InputContractSlot(
            contract_facts=stuff_spec.contract_facts,
            choice_values=stuff_spec.choice_values,
            values=[content for content in contents if isinstance(content, TextContent | NumberContent)],
        )
    return InputContractCheck(uri_references=uri_references, slots=slots)


def _checked_value_of(*, content: TextContent | NumberContent) -> TextContent | NumberContent:
    """The value as the check carries it: a plain `TextContent` or `NumberContent`, inline when this process holds its value.

    A content of a class the method's bundle generated would not decode in another process, and a stored text loaded
    here would arrive there as a reference with no text, so neither is carried as it is. A number is rebuilt as the
    native class (`native_content_of`); a text keeps only its value or its reference, since a loaded text's value is in a
    private attribute the native rebuild would not carry.
    """
    if isinstance(content, NumberContent):
        return native_content_of(content=content, native_class=NumberContent)
    if content.is_loaded:
        return TextContent(text=content.require_text())
    return TextContent.model_validate({field_name: getattr(content, field_name) for field_name in STORED_VALUE_REFERENCE_FIELDS})


def find_input_contract_break(*, check: InputContractCheck, texts: list[str]) -> InputContractBreak | None:
    """The first value of the check breaking its slot's contract facts or options, reading each stored text from the texts.

    Blocking work, which `check_input_contracts_with_texts` runs in the run-input pool under the run's inputs' budget.
    The values of one slot share one search budget, so a long list of values that each fall just under the per-value
    limit cannot spend it once per item; the first value checked past it is refused. A value whose text the check does
    not hold is refused rather than let through unchecked.

    Raises:
        WorkRefusedError: The work policy refuses to check as much.
    """
    texts_by_url = {uri_reference.uri: text for uri_reference, text in zip(check.uri_references, texts, strict=True)}
    nb_values = 0
    nb_characters = 0
    for input_name, slot in check.slots.items():
        pattern_budget = PatternSearchBudget.for_input()
        options = frozenset(slot.choice_values or ())
        # A text the slot holds again meets the same verdict, so it is checked once.
        honoured_texts: set[str] = set()
        for content in slot.values:
            checked_value: Any = content
            message: str | None = None
            work_refusal: WorkRefusal | None = None
            if isinstance(content, TextContent) and not content.is_loaded:
                stored_text = texts_by_url.get(content.url) if content.url is not None else None
                if stored_text is None:
                    message = UNREAD_VALUE_MESSAGE
                else:
                    checked_value = stored_text
            if message is None:
                plain_value = carried_value(value=checked_value)
                if isinstance(plain_value, str):
                    if plain_value in honoured_texts:
                        continue
                    honoured_texts.add(plain_value)
                    nb_characters += len(plain_value)
                nb_values += 1
                check_work(place=WorkPlace.INPUT_CONTRACT_CHECK, amounts={WorkMeasure.ITEMS: nb_values, WorkMeasure.CHARACTERS: nb_characters})
                # A text found among the options needs no search of their list, which a refusal alone shows.
                choice_values = None if plain_value in options else slot.choice_values
                found = contract_break(value=checked_value, facts=slot.contract_facts, choice_values=choice_values, pattern_budget=pattern_budget)
                if found is not None:
                    message = found.message
                    if found.work_refusal is not None:
                        work_refusal = WorkRefusal(reason=found.work_refusal.reason, advice=found.work_refusal.advice)
            if message is not None:
                return InputContractBreak(input_name=input_name, message=message, field=carried_field_name(value=content), work_refusal=work_refusal)
    return None


async def check_input_contracts_with_texts(*, check: InputContractCheck, texts: list[str], run_budget: PatternSearchBudget) -> InputContractVerdict:
    """Check every value of the check, its stored texts read already, and answer the texts with the verdict.

    The check runs off the event loop, with the pattern searches of every slot charged to the run's inputs' budget, so
    neither more values nor more slots let it take longer than that budget.

    Args:
        check: What to check.
        texts: The stored texts the check names, read, in the order of its ``uri_references``.
        run_budget: The budget the pattern searches of every slot share, the run's inputs' budget.
    """
    with charging_pattern_searches_to(budget=run_budget):
        contract_break_found = await run_input_work(find_input_contract_break, check=check, texts=texts)
    return InputContractVerdict(texts=texts, contract_break=contract_break_found)
