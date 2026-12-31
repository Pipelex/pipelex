"""The work policy: one question asked before costly work, which the plugin installed for it may answer with a refusal.

Some work costs memory or time in proportion to what a method or its inputs ask for. Before it spends either, the place
about to do such work asks :func:`check_work`, saying which place it is (:class:`WorkPlace`), what the work is about to
spend (:class:`WorkMeasure`) and for whom it is done. A plugin claims the answer for the whole process with
``PluginRegistrar.claim_work_policy``: it lets the work pass, or refuses it with a :class:`WorkRefusal`, which the place
raises as :class:`~pipelex.system.exceptions.WorkRefusedError`. Which work to refuse, and past which amount, is the
plugin's alone: this module holds no number. When no plugin claims the policy, every question passes at once.

**One synchronous call, for every kind of caller.** A place asks with the same plain call from synchronous code, from a
coroutine, from a worker thread and from an activity. A policy therefore answers from the request and from what it holds
in memory: it never blocks, awaits or reads a file, a socket or a clock, and it answers the same request the same way for
as long as its process lives, since a place may ask again about the same work.

**In replayed code, only the run's own policy.** An orchestrator that replays workflow code may replay it on a worker
whose policy holds another limit, and a refusal the first execution did not meet would depart from the recorded history.
So workflow code never asks the policy of its process. It asks the one its host opened for the run with
:func:`scoped_run_work_policy`, which answers from what the run carries.

**One process.** The policy is installed at boot in the process that booted the runtime, and a child process does not
hold it. A place that hands work to a subprocess asks before it starts it, in the parent.

The module sits below both hubs, like ``pipelex.system.telemetry.workflow_execution``, because the places asking are in
every layer, ``pipelex.tools`` included. ``RuntimeBoot`` installs the claimed policy and resets the slot on both teardown
paths.
"""

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from enum import StrEnum
from typing import NamedTuple, Protocol

from pydantic import BaseModel, ConfigDict, Field

from pipelex.system.caller_identity import CallerIdentity, get_current_caller_identity
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.telemetry.workflow_execution import get_workflow_execution


class WorkPlace(StrEnum):
    """The places that ask the work policy, each named by the work it is about to do.

    A name is part of the plugin contract, and a caller reads it in a refusal: a policy keys its rules by it. A new
    place adds its member in the change that makes it ask, saying what each amount it states counts.
    """

    # Fetching a method package from its repository. ITEMS: how many files it holds, stated before any is downloaded.
    # BYTES: their size as written, stated once they are downloaded, before they are written.
    METHOD_PACKAGE_FETCH = "method_package_fetch"

    # Copying the value a binding step of a sequence binds. VALUES: the values the run's bindings copied in all.
    VALUE_BINDING = "value_binding"

    # Starting the branches of a batch or a parallel. ITEMS: the branches the run started in all. VALUES: the values copied for them in all.
    BRANCH_FAN_OUT = "branch_fan_out"

    # Starting one branch beside those at work. ITEMS: the branches of the run at work at once. VALUES: the values they started with a copy of.
    LIVE_BRANCHES = "live_branches"

    # Parsing a stored JSON text into a value. VALUES: the JSON values, an object's keys left out, of every tree the run parsed so in this process.
    STORED_JSON_PARSE = "stored_json_parse"

    # Keeping in a run's memory what its steps gave and the stored texts it read. VALUES: the values given and parsed in all, a shared
    # part counted at each step that gives it. CHARACTERS: the texts they hold, and the texts read, in all.
    RUN_MEMORY = "run_memory"

    # Checking the inputs of a run against what its method declares of them. ITEMS: the values checked. CHARACTERS: the texts they hold.
    INPUT_CONTRACT_CHECK = "input_contract_check"

    # Searching one text for the `pattern` its site declares. CHARACTERS: those of the text. COMPARISONS: those characters times the
    # comparisons each takes at the widest place of the pattern, such as a class listing hundreds of characters, and those the engine
    # makes once to prepare the search of a long repetition.
    PATTERN_SEARCH = "pattern_search"

    # Compiling the `pattern` facts a method declares. ITEMS: the different patterns of one load. CHARACTERS: what they hold together
    # once the engine wrote them out, each repeated part copied and groups by the thousand counted for the time they take.
    # Outside a load, those of the one pattern about to be compiled.
    PATTERN_COMPILE = "pattern_compile"

    # Writing out a run's output for a person to read. CHARACTERS: about what its stored values write, counted at each place that
    # holds one: a text counts its characters, any other value one.
    STORED_OUTPUT_RENDERING = "stored_output_rendering"

    # Reading back the trace events of a run. BYTES: the size of the events read. ITEMS: how many events, when known before they are decoded.
    TRACE_EVENTS_READ = "trace_events_read"

    # Reading what a function run in another process sent back. VALUES: the values of the memory it returned. BYTES: the size of the report of its
    # failure. Each question states one of them.
    FUNCTION_RESPONSE_READ = "function_response_read"

    # Recording a prompt, a completion, or a pipe's inputs or output on a trace span. CHARACTERS: about what the run's spans hold
    # in all, with this content whole even when it is then cut: a text counts its characters, any other value one.
    SPAN_CONTENT = "span_content"

    # Cloning the repository a method package is fetched from. BYTES: what git has downloaded of it so far, packed as it was
    # sent: the commit, its directory listings, then the files brought in. Asked before git starts, 0 at first, and several
    # times a second while it runs.
    METHOD_REPOSITORY_CLONE = "method_repository_clone"

    # Fetching on a miss a package a method calls by address. ITEMS: how many such fetches this caller has running or
    # waiting for their turn in the process, this one included.
    METHOD_FETCH_QUEUE = "method_fetch_queue"

    # Reading the text of a PDF with the built-in extraction. ITEMS: the pages of the document. CHARACTERS: those the pages read
    # hold, the next one's included, with what lies outside a page's edges, which is read and left out. SECONDS: the time the
    # pages read so far took, the one being read included: this place also asks each second a page takes.
    PDF_TEXT = "pdf_text"

    # Keeping the images of one extraction, read from a PDF or named by an extraction model's answer. ITEMS: the images, each place
    # that shows one counted. BYTES: what they hold, the same image counted once. SECONDS: the time taken to read or fetch them so far.
    # A PDF's extraction also asks before it looks for images in each page, and each second it looks, with those it kept: 0 in a
    # document that has none.
    EXTRACTED_IMAGES = "extracted_images"

    # Reading the PDF a document converter answers for an Office file, as it arrives. BYTES: those kept, the next ones included.
    CONVERTED_PDF = "converted_pdf"

    # Reading the files one printed document names: images, stylesheets, fonts. ITEMS: the files, the next one included. BYTES: what
    # those read hold.
    PRINT_FILES = "print_files"

    # Printing a document. ITEMS: how many prints this caller has working or waiting in the process, this one included, stated as
    # the print starts. BYTES: what the files read for those prints hold together, stated then and as each file is read,
    # its template or one it names, with it.
    DOCUMENT_PRINTS = "document_prints"

    # Opening a zip archive, such as an Office file. ITEMS: the entries its directory lists, or a few more.
    ARCHIVE_ENTRIES = "archive_entries"

    # Writing the formulas a workbook states once for several cells in each of those cells. BYTES: the text written, the next
    # cell's included.
    FILLED_FORMULAS = "filled_formulas"

    # Building the structure classes of a library's concepts, its packages' included. ITEMS: the concepts built, each with the
    # fields and hints it holds and the concepts it refines, those it inherits counted again at each concept.
    CONCEPT_CLASSES = "concept_classes"

    # Parsing the Python a method ships, without running it. BYTES: the source parsed. ITEMS: the files parsed. ITEM_BYTES: the source of
    # the file about to be parsed, whose syntax tree is held whole.
    PYTHON_PARSE = "python_parse"

    # Finding the declared names close to those that name nothing. ITEMS: the pairs of a missing name and a declared one.
    CLOSE_NAMES = "close_names"

    # Writing a crate where each concept holds what it inherits. ITEMS: the JSON values of the fields and hints copied to the
    # concepts inheriting them, at each. CHARACTERS: their texts and keys, counted the same way.
    CRATE_NORMALIZATION = "crate_normalization"

    # Reporting the hints a method misplaces. ITEMS: the warnings written. CHARACTERS: their messages and the names locating them.
    HINT_WARNINGS = "hint_warnings"

    # Describing the forms of a method's pipes, its input forms and its output forms each in all. ITEMS: the JSON values
    # their descriptors write, at each place that holds them. CHARACTERS: their texts and keys, counted the same way.
    PIPE_FORMS = "pipe_forms"

    # Writing the input and output schemas of a method's pipes. ITEMS: the JSON values written, at each place that holds them.
    # CHARACTERS: their texts and keys, counted the same way.
    PIPE_IO_CONTRACTS = "pipe_io_contracts"

    # Checking a run's input files against the steps that read them. ITEMS: the pairs of one file and one step reading it.
    FILE_INPUT_CHECKS = "file_input_checks"

    # Reading the example files a method's manifest names. ITEMS: the files read. BYTES: their size.
    MANIFEST_EXAMPLES = "manifest_examples"

    # Numbering the images and documents one prompt presents. ITEMS: how many the prompt references, a file listed twice counted twice,
    # with the images the `with_images` filter found, or a loop printed, once its templates are rendered. Every document a loop could
    # print counts, printed or not, since each may have to be converted before the render.
    PROMPT_FILES = "prompt_files"

    # Rendering the template fields of one construct. ITEMS: the fields rendered. CHARACTERS: the texts they rendered to, all kept together.
    CONSTRUCT_TEXTS = "construct_texts"

    # Rebuilding values as another concept's structure in one construct. VALUES: the values written out for it, a shared part at each place.
    CONSTRUCT_COPIES = "construct_copies"

    # Rendering the questions of one judgment. ITEMS: the questions rendered. CHARACTERS: the texts they rendered to, all kept together.
    JUDGMENT_QUESTIONS = "judgment_questions"

    # Describing the inputs of a document step for its template. ITEMS: the fields and items described, at each place that holds them.
    # CHARACTERS: their names, titles and descriptions, counted the same way; or, asked alone, the text of a refusal naming the step's lists.
    INPUT_SHAPES = "input_shapes"

    # Writing one value out as indented JSON or as Markdown. CHARACTERS: the text written, its indentation included, a list's items together.
    STRUCTURED_TEXT = "structured_text"


class WorkMeasure(StrEnum):
    """What an amount counts. The place's own entry in :class:`WorkPlace` says of what."""

    BYTES = "bytes"
    CHARACTERS = "characters"
    # Comparisons of one character with another, for work whose time follows both a text and what it is compared with.
    COMPARISONS = "comparisons"
    ITEMS = "items"
    # The bytes of the one item about to be worked on, for work whose cost follows its largest item. The one measure that is no running total.
    ITEM_BYTES = "item_bytes"
    # Whole seconds the work has already taken, for work whose end nothing tells beforehand.
    SECONDS = "seconds"
    # The values of a tree of values: each object, list, mapping, mapping key and scalar it holds.
    VALUES = "values"


class WorkRequest(NamedTuple):
    """What a policy is asked: the work about to be done, what it is about to spend, and for whom.

    Attributes:
        place: The place asking.
        amounts: What the work will have spent in all if it goes on, by measure: the total of the piece of work, what it
            already spent included, never the increment alone, `ITEM_BYTES` apart, which is one item's. A place states
            every amount it knows before it spends it, so a measure may be absent.
        caller_identity: The caller the work is done for, or None when the host stated none.
    """

    place: WorkPlace
    amounts: Mapping[WorkMeasure, int]
    caller_identity: CallerIdentity | None


class WorkRefusal(BaseModel):
    """A policy's refusal, in sentences written for the caller, who reads both."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: str = Field(min_length=1, description="Which limit the work met, as a complete sentence.")
    advice: str = Field(min_length=1, description="What to change so that the work passes, as a complete sentence.")


class WorkPolicyFn(Protocol):
    """A plugin's work policy: the request in, a refusal or None out, None letting the work pass.

    Called synchronously, from any thread and possibly from several at once, on the event loop included, so it neither
    blocks nor awaits. A refusal is returned, never raised: an exception it raises is a fault of the plugin's and reaches
    the place as it is, so the work does not go on.
    """

    def __call__(self, request: WorkRequest, /) -> WorkRefusal | None: ...


class WorkPolicySlot:
    """Process-global slot holding the policy a plugin claimed, or None, which lets every work pass."""

    def __init__(self) -> None:
        self._policy: WorkPolicyFn | None = None

    def install(self, *, policy: WorkPolicyFn) -> None:
        self._policy = policy

    def reset(self) -> None:
        self._policy = None

    def current(self) -> WorkPolicyFn | None:
        return self._policy


work_policy_slot = WorkPolicySlot()

_run_work_policy: ContextVar[WorkPolicyFn | None] = ContextVar("run_work_policy", default=None)


@contextmanager
def scoped_run_work_policy(*, policy: WorkPolicyFn) -> Generator[None, None, None]:
    """Have `policy` answer the questions the workflow code of one run asks inside the block.

    For a host whose orchestrator replays its workflow code, which opens it around the run. The policy answers from the
    request and from what travels with the run, such as its start argument, and from nothing the process holds: a replay
    of the run, on whichever worker, must receive the same answers. Outside workflow code it is never asked, and the
    process's own policy answers as ever.
    """
    token = _run_work_policy.set(policy)
    try:
        yield
    finally:
        _run_work_policy.reset(token)


def _policy_to_ask() -> WorkPolicyFn | None:
    """The policy that answers the current code: in workflow code the run's own, anywhere else the process's."""
    if get_workflow_execution() is None:
        return work_policy_slot.current()
    return _run_work_policy.get()


def has_work_policy() -> bool:
    """Whether a plugin answers in this process, so a place that no workflow code reaches can skip measuring what only the question needs."""
    return work_policy_slot.current() is not None


def is_work_policy_askable() -> bool:
    """Whether somebody answers the current code: in workflow code the run's own policy, anywhere else the process's.

    For a place reached both from a process that runs a pipe and from an orchestrator's workflow code, such as a pipe
    controller: it skips the count and the question together.
    """
    return _policy_to_ask() is not None


def check_work(
    *,
    place: WorkPlace,
    amounts: Mapping[WorkMeasure, int],
    caller_identity: CallerIdentity | None = None,
) -> None:
    """Ask the work policy whether the work about to be done may go on; return when it may.

    Args:
        place: The place asking.
        amounts: What the work will have spent in all if it goes on, by measure. A loop states its running total with
            the next step included.
        caller_identity: The caller the work is done for. None reads the ambient one, which a pipe run, a run's setup and
            a validation hold; a place running outside them passes the one its job metadata names.

    Raises:
        WorkRefusedError: The policy refuses the work.
    """
    policy = _policy_to_ask()
    if policy is None:
        return
    request = WorkRequest(place=place, amounts=amounts, caller_identity=caller_identity or get_current_caller_identity())
    refusal = policy(request)
    if refusal is None:
        return
    stated_amounts = ", ".join(f"{measure}={amount}" for measure, amount in amounts.items())
    msg = f"The work policy refused '{place}' ({stated_amounts}): {refusal.reason} {refusal.advice}"
    raise WorkRefusedError(msg, place=place, reason=refusal.reason, advice=refusal.advice)
