"""Makes the stand-ins of a dry run on mock inputs for the texts its method's values point at (`pipelex.system.read_stand_ins`)."""

import json
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from typing import Any, cast

from pydantic import BaseModel

from pipelex.cogt.content_generation.dry_run_factory import DryRunFactory
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.core.stuffs.json_content import JSONContent
from pipelex.core.stuffs.stored_value_output import find_unloaded_values_of_output
from pipelex.core.stuffs.text_content import TextContent
from pipelex.system.read_stand_ins import ReadStandIns, get_read_stand_ins, scoped_read_stand_ins
from pipelex.tools.uri.data_url_exceptions import DataUrlError
from pipelex.tools.uri.uri_text import get_stand_in_text


def make_read_stand_ins(*, given_inputs: WorkingMemory | None = None) -> ReadStandIns:
    """The texts of a mock `Text` and of a mock `JSON`, built as those of declared inputs are.

    They fill no slot of the method, so each is seeded from its class alone and is the same on every dry run.

    Args:
        given_inputs: The inputs the caller gave the run, before its mocks join them: the addresses in them are read.
    """
    text_content = DryRunFactory.build_mock(DryRunFactory.make_dry_run_factory(TextContent), factory_use_construct=True)
    json_content = DryRunFactory.build_mock(DryRunFactory.make_dry_run_factory(JSONContent), factory_use_construct=True)
    return ReadStandIns(
        text=text_content.require_text(),
        json_text=json.dumps(json_content.require_json_obj()),
        given_addresses=frozenset(_iter_given_strings(given_inputs=given_inputs)) if given_inputs is not None else frozenset(),
    )


def _iter_given_strings(*, given_inputs: WorkingMemory) -> Iterator[str]:
    """Every string the caller gave in the inputs, at any depth, each part of them walked once.

    What the method wrote about them is not the caller's: an input's concept, and a field left to the default its concept
    declares, which a content does not count among the fields it was given (`model_fields_set`).
    """
    seen_ids: set[int] = set()
    pending: list[Any] = [stuff.content for stuff in given_inputs.root.values()]
    while pending:
        current = pending.pop()
        if isinstance(current, str):
            yield current
            continue
        if not isinstance(current, (BaseModel, dict, list, tuple)) or id(cast("object", current)) in seen_ids:
            continue
        seen_ids.add(id(cast("object", current)))
        if isinstance(current, BaseModel):
            pending.extend(getattr(current, field_name) for field_name in current.model_fields_set)
        elif isinstance(current, dict):
            given_mapping = cast("dict[Any, Any]", current)
            pending.extend(given_mapping.keys())
            pending.extend(given_mapping.values())
        else:
            pending.extend(cast("list[Any] | tuple[Any, ...]", current))


def give_stand_ins_to_output(*, pipe_output: PipeOutput) -> None:
    """Give the output of a run on stand-ins the text of each value it holds by an address, so the output
    renders with them once the run is over, whatever MIME type a value declares. The addresses the caller gave are
    left to that reader, and so is a URL in a form this runtime does not read, which it describes.
    """
    main_stuff = pipe_output.working_memory.get_optional_main_stuff()
    if get_read_stand_ins() is None or main_stuff is None:
        return
    for stored_value in find_unloaded_values_of_output(content=main_stuff.content):
        content = stored_value.content
        if content.url is None:
            continue
        is_json = isinstance(content, JSONContent)
        try:
            stand_in = get_stand_in_text(uri=content.url, is_json=is_json)
        except (DataUrlError, ValueError):
            continue
        if stand_in is not None:
            content.accept_loaded_value(value=json.loads(stand_in) if is_json else stand_in)


@contextmanager
def standing_in_for_reads() -> Generator[None, None, None]:
    """Run a validation's dry run on stand-ins for the texts its method's values name by an address."""
    with scoped_read_stand_ins(read_stand_ins=make_read_stand_ins()):
        yield
