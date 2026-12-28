"""Load the stored values a step must read synchronously, through the content generator's leaf.

A text past the inline threshold travels as a reference (`pipelex.core.stuffs.stored_value_content`). Where a value is
read by a leaf, the leaf loads it: a PipeLLM or PipeStructure prompt renders in its content-generation leaf for that
reason. The other readers render in the step itself, which on a host runtime is workflow code that reads no storage: a
`PipeCondition` expression, a PipeImgGen prompt and negative prompt, a PipeJudge's evidence and questions, a PipeSearch
query, and a PipeCompose template or a construct's template fields. Such a reader finds the stored values its templates
read with `load_stored_values_read_from_memory`, which hands their URLs to the content generator's `load_stored_texts`
leaf and keeps the texts it returns on the contents, so they render synchronously afterwards.

Nothing is dispatched when every value read is inline or already loaded, which is the common case. When something is
loaded, the texts enter the workflow's history on a host runtime, where the payload codec moves any payload of 256 KiB
or more to storage. The design accepts that cost for these readers, whose rendered output enters the history anyway.
"""

import asyncio
from collections import Counter
from collections.abc import Collection, Mapping
from typing import Any, cast

from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.pipes.inputs.input_contract_check import InputContractBreak, make_input_contract_check
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.stuffs.exceptions import StoredValueUnreadableError
from pipelex.core.stuffs.json_content import JSONContent
from pipelex.core.stuffs.stored_value_walker import StoredValueAtPath, find_unloaded_stored_values
from pipelex.runtime_hub import get_content_generator
from pipelex.system.job_metadata import JobMetadata
from pipelex.system.telemetry.workflow_execution import get_workflow_execution
from pipelex.tools.misc.string_utils import get_root_from_dotted_path
from pipelex.tools.uri.uri_read_scope import UriReference
from pipelex.tools.uri.uri_text import count_parsed_url_text
from pipelex.tools.uri.url_text_budget import get_scoped_run_url_text_tally


async def load_stored_values_through_leaf(
    *, roots: Mapping[str, Any], read_paths: Collection[str] | None, job_metadata: JobMetadata, cogt_run_params: CogtRunParams
) -> int:
    """Load the stored values under the given roots that the reader reads, through the content generator's leaf.

    Each loaded text is kept on its content, whose fields are left unchanged, so a dump of it is still its reference.

    Args:
        roots: The values the reader reads, each keyed by its name: a stuff's content keyed by the stuff's name.
        read_paths: The dotted paths the reader reads through, so a stored value it never reads, such as a field beside
            the one it reads, is not loaded (`StoredValueAtPath.is_read_through`). ``None`` loads every stored value.
        job_metadata: The step's metadata, whose run's read scope the leaf authorizes each read against.
        cogt_run_params: The run's execution mode.

    Returns:
        The number of values loaded, 0 when nothing was dispatched.

    Raises:
        UriReadRefusedError: A stored value's URL is outside the run's read scope.
        UriTextRunBudgetError: A `JSON` value's parsed tree, counted as its text's bytes, would take the run's URL text
            past `[runtime.network] max_run_url_text_bytes`.
        StoredValueUnreadableError: A stored text is not a value of its content's kind.
    """
    with job_metadata.log_context():
        stored_values = _readable_stored_values(roots=roots, read_paths=read_paths)
        if not stored_values:
            return 0
        uri_references = _uri_references_of(stored_values=stored_values)
        loaded_texts = await get_content_generator().load_stored_texts(
            job_metadata=job_metadata, cogt_run_params=cogt_run_params, uri_references=uri_references
        )
        await _keep_loaded_texts(stored_values=stored_values, uri_references=uri_references, loaded_texts=loaded_texts)
        return len(stored_values)


async def check_input_contracts_through_leaf(
    *, roots: Mapping[str, Any], constrained_specs: Mapping[str, StuffSpec], job_metadata: JobMetadata, cogt_run_params: CogtRunParams
) -> InputContractBreak | None:
    """Check the entry pipe's constrained input contents through the content generator's ``check_input_contracts`` leaf.

    The leaf reads every stored value under the roots, then checks each value against its slot's contract, and answers the
    texts with the verdict. Each text is kept on its content, as ``load_stored_values_through_leaf`` keeps it, so code in
    this process reads it without reading it again, while a leaf the content is handed to in another process still gets
    the reference and reads it there; the leaf runs even when every value is inline, since the check's pattern searches
    spend a budget measured in wall time.

    Args:
        roots: The content of each constrained slot the run holds, by slot name.
        constrained_specs: The spec of each slot declaring contract facts or options, by slot name.
        job_metadata: The entry pipe's metadata, whose run's read scope the leaf authorizes each read against.
        cogt_run_params: The run's execution mode.

    Returns:
        The first value breaking its slot's contract, `None` when every value honours its slot's.

    Raises:
        UriReadRefusedError: A stored value's URL is outside the run's read scope.
        UriTextRunBudgetError: A `JSON` value's parsed tree, counted as its text's bytes, would take the run's URL text
            past `[runtime.network] max_run_url_text_bytes`.
        StoredValueUnreadableError: A stored text is not a value of its content's kind.
    """
    with job_metadata.log_context():
        stored_values = _readable_stored_values(roots=roots, read_paths=None)
        uri_references = _uri_references_of(stored_values=stored_values)
        input_contract_check = make_input_contract_check(roots=roots, constrained_specs=constrained_specs, uri_references=uri_references)
        verdict = await get_content_generator().check_input_contracts(
            job_metadata=job_metadata, cogt_run_params=cogt_run_params, input_contract_check=input_contract_check
        )
        await _keep_loaded_texts(stored_values=stored_values, uri_references=uri_references, loaded_texts=verdict.texts)
        return verdict.contract_break


def _readable_stored_values(*, roots: Mapping[str, Any], read_paths: Collection[str] | None) -> list[StoredValueAtPath]:
    """The stored values under the roots that the reader reads and that a URL names, to read through the leaf."""
    return [stored_value for stored_value in find_unloaded_stored_values(roots=roots, read_paths=read_paths) if stored_value.content.url is not None]


def _uri_references_of(*, stored_values: list[StoredValueAtPath]) -> list[UriReference]:
    """The references the leaf reads the stored values from: one per URL, naming where the first value it names sits, in
    the values' order.

    The leaf answers one text per reference, which a host runtime writes out in its result, so a URL that many values
    name is asked for once, and its text is kept on each of them (`_keep_loaded_texts`).
    """
    first_values: dict[str, StoredValueAtPath] = {}
    for stored_value in stored_values:
        first_values.setdefault(cast("str", stored_value.content.url), stored_value)
    json_tree_counts = Counter(stored_value.content.url for stored_value in stored_values if isinstance(stored_value.content, JSONContent))
    return [
        UriReference(uri=url, position=stored_value.position, input_name=stored_value.input_name, json_tree_count=json_tree_counts[url])
        for url, stored_value in first_values.items()
    ]


async def _keep_loaded_texts(*, stored_values: list[StoredValueAtPath], uri_references: list[UriReference], loaded_texts: list[str]) -> None:
    """Keep the text the leaf read at each URL on every content naming it, whose fields are left unchanged, so a dump of
    it is still its reference.

    Raises:
        UriTextRunBudgetError: A `JSON` value's parsed text would take the run past its URL text total.
        WorkRefusedError: The work policy refuses what the run would hold in all.
        StoredValueUnreadableError: A stored text is not a value of its content's kind.
    """
    texts_by_url = {uri_reference.uri: loaded_text for uri_reference, loaded_text in zip(uri_references, loaded_texts, strict=True)}
    if get_workflow_execution() is not None and (tally := get_scoped_run_url_text_tally()) is not None:
        # In this process the read counted the texts the run holds. Workflow code receives them from a leaf in another, which
        # counted its own call alone, so the run's total is kept here. A text only parsed into JSON values is not kept itself.
        kept_urls = {stored_value.content.url for stored_value in stored_values if not isinstance(stored_value.content, JSONContent)}
        kept_texts = [loaded_text for url, loaded_text in texts_by_url.items() if url in kept_urls]
        if kept_texts:
            tally.ask_to_hold(values=len(kept_texts), characters=sum(len(kept_text) for kept_text in kept_texts))
    for stored_value in stored_values:
        loaded_text = texts_by_url[cast("str", stored_value.content.url)]
        if isinstance(stored_value.content, JSONContent):
            # The leaf counted each URL's text once; each JSON value parsing it keeps a tree of its own, counted again.
            await count_parsed_url_text(text=loaded_text, position=stored_value.position, input_name=stored_value.input_name)
        try:
            if isinstance(stored_value.content, JSONContent) and get_workflow_execution() is None:
                await asyncio.to_thread(stored_value.content.accept_loaded_text, text=loaded_text)
            else:
                # A text is kept as it is, and workflow code, which starts no thread, parses in place.
                stored_value.content.accept_loaded_text(text=loaded_text)
        except StoredValueUnreadableError as exc:
            # The refusal names the input, as a load in this process names it (`load_stored_value`).
            exc.with_input(input_name=stored_value.input_name)
            raise


async def load_stored_values_read_from_memory(
    *, memory: WorkingMemory, read_paths: Collection[str], job_metadata: JobMetadata, cogt_run_params: CogtRunParams
) -> int:
    """Load, through the content generator's leaf, the stored values of the memory that a reader's templates read.

    The templates render against the memory afterwards, in the step, over the texts kept on the contents. A stored value
    beside what the paths read, such as a sibling field or a stuff no template names, is not loaded, and paths reading
    only inline values dispatch nothing.

    Args:
        memory: The step's working memory, whose stuffs the paths start from, each by its name or an alias of it.
        read_paths: The dotted paths through which the reader's templates read (`detect_jinja2_read_paths`), computed
            once per pipe. A path whose root names no stuff, such as a run parameter or an extra context value, reads
            nothing from the memory.
        job_metadata: The step's metadata, whose run's read scope the leaf authorizes each read against.
        cogt_run_params: The run's execution mode.

    Returns:
        The number of values loaded, 0 when nothing was dispatched.

    Raises:
        UriReadRefusedError: A stored value's URL is outside the run's read scope.
        StoredValueUnreadableError: A stored text is not a value of its content's kind.
    """
    with job_metadata.log_context():
        read_contents: dict[str, Any] = {}
        for read_name in sorted({get_root_from_dotted_path(read_path) for read_path in read_paths}):
            read_stuff = memory.get_optional_stuff(name=read_name)
            if read_stuff is not None:
                read_contents[read_name] = read_stuff.content
        return await load_stored_values_through_leaf(
            roots=read_contents, read_paths=read_paths, job_metadata=job_metadata, cogt_run_params=cogt_run_params
        )
