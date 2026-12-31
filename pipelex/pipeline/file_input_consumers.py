"""Which operators will consume each input slot's files, found by walking the entry pipe statically.

Run setup uses it to refuse, before the run starts, a file input that is certain to reach a consumer
that cannot read its format. The walk starts from the entry pipe's input slots and follows them by
name through the controllers, the way the absence-taint analysis does (`PipeSequence.analyze_taint`),
resolving sub-pipes through the hub:

- **Sequence.** Steps are visited in order, and a slot a step overwrites stops being followed after
  that step. A step overwrites its result's name, and also whatever a nested sequence or condition
  outcome writes, since those run on the caller's memory; after a step that may write a name the
  walk cannot know, nothing more is followed. A step's batch parameters map the list slot to its
  item slot. A binding step makes its result stand for where the value it binds comes from: a single
  value, or the list one field of a single root holds, for the entry path it reads, a renamed copy
  for its root's own path, and a list gathered across items whose last field is itself a list for
  every item of that field, `cases[].transcripts` for `cases.transcripts` over a list root. A list
  gathered from a field that is not a list, `cases.attachment`, has no path a frame can say, so its
  result stops being followed. A dotted `batch_over` is such a binding followed by a batch over its
  result.
- **Parallel.** Every branch is visited.
- **Batch.** The list slot maps to the item slot, and the branch pipe is visited.
- **Condition.** Every outcome is visited, and whatever is found below it is conditional.
- **Liftable steps.** A step the absence-taint analysis marks as liftable may be skipped, so what it
  consumes is conditional too. The analysis's own verdicts are reused, never re-derived.
- **Opaque pipes.** A `PipeFunc`, a `PipeCompose`, a search pipe, any other operator, and an
  unresolved cross-package reference consume nothing as far as the walk knows: it never guesses.
- **Consumers.** A `PipeExtract` consumes its document input, and reads the formats of the model its
  extract choice resolves to. A `PipeLLM` consumes the documents its prompt references by variable
  path, and reads its resolved model's document types. A `PipeJudge` consumes the documents its prompt
  references by variable path, as a PipeLLM does, and reads its resolved judgment model's document
  types. A waterfall reads a format when any of its members reads it. A `PipeExtract` that asks for
  page views also needs a PDF, whatever its model reads, since page views are drawn from one. A `PipeStructure` whose
  input is a `Document` consumes it with no model and reads only an Excel workbook (`.xlsx`) or a CSV file, the rule
  the step applies when it runs; the refusal names its reader, `table_reader`, where a model is named. A `PipeDocGen`
  with a `template_input` consumes that input's file as its template, and reads only its own format: an `xlsx` step
  reads an Excel workbook, whatever its engine prints otherwise. Run setup also hands such a file to the engine's
  template checker (`pipelex.pipeline.doc_gen_template_inputs`).

The walk depends only on the library and the model deck, never on the input values.

**Office files.** When the runtime has a document converter, an Office file is accepted where the step would read its
PDF instead (`conversion_reason_for_step` in `pipelex.kernel.document_conversion_ops`, the rule the step applies too): by a consumer asking for page
views whose model may read a PDF, and by one whose models may not all read the file's format and some of which read
PDFs. The check returns those conversions, which setup only logs: the step decides again when it runs, and converts
then. Without a converter, a refusal a converter would have avoided says so.
"""

from collections.abc import Collection, Sequence
from enum import StrEnum
from typing import Any, Final, NamedTuple

from pydantic import BaseModel, ConfigDict, Field

from pipelex.cogt.doc_gen.exceptions import DocGenEngineMissingError, DocGenModelCapabilityError
from pipelex.cogt.exceptions import JudgmentModelMissingError, ModelChoiceNotFoundError, ModelNotFoundError
from pipelex.cogt.extract.extract_input import PAGE_VIEWS_FILE_ADVICE, PAGE_VIEWS_FILE_OR_CONVERTER_ADVICE, PAGE_VIEWS_RENDERER
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.cogt.models.exceptions import ModelReferenceParseError
from pipelex.cogt.models.model_reference import ModelReference, ModelReferenceKind
from pipelex.cogt.models.model_reference_specs import resolve_model_specs
from pipelex.config import get_config
from pipelex.core.concepts.file_format_sites import FILE_LIST_ITEM_SEGMENT, UNTRACKED_LIST, FileFormatReceiver, FileFormatSites
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.interpreter_hub import get_concept_library, get_native_concept, get_optional_pipe
from pipelex.kernel.document_conversion_ops import ConversionReason, conversion_reason_for_step
from pipelex.kernel.extract_ops import resolve_extract_setting
from pipelex.kernel.judgment_ops import judgment_setting_of_choice
from pipelex.kernel.llm_ops import resolve_llm_setting_for_object, resolve_llm_setting_for_text
from pipelex.kernel.prompt_references import DocumentReference
from pipelex.pipe_controllers.batch.pipe_batch import PipeBatch
from pipelex.pipe_controllers.binding.binding_step import BindingStep
from pipelex.pipe_controllers.condition.pipe_condition import PipeCondition
from pipelex.pipe_controllers.parallel.pipe_parallel import PipeParallel
from pipelex.pipe_controllers.sequence.pipe_sequence import PipeSequence
from pipelex.pipe_controllers.sub_pipe import SubPipe
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
from pipelex.pipe_operators.doc_gen.pipe_doc_gen import PipeDocGen
from pipelex.pipe_operators.extract.pipe_extract import PipeExtract
from pipelex.pipe_operators.judge.pipe_judge import PipeJudge
from pipelex.pipe_operators.llm.pipe_llm import PipeLLM
from pipelex.pipe_operators.structure.pipe_structure import PipeStructure
from pipelex.pipe_run.pipe_run_params import BatchParams
from pipelex.pipeline.exceptions import FileInputWalkBudgetError, PipelineInputFormatUnsupportedError
from pipelex.pipeline.input_normalizer import IdentifiedFileInput
from pipelex.runtime_hub import get_model_deck
from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work, is_work_policy_askable
from pipelex.tools.jinja2.item_paths import split_path_segments
from pipelex.tools.misc.filetype_utils import PDF_FORMAT_KEY, UNKNOWN_FILE_TYPE, describe_file_format, describe_format_keys
from pipelex.tools.misc.path_scoped_memo import PathScopedMemo
from pipelex.tools.tabular.table_reader import table_format_named_by
from pipelex.tools.tabular.table_records import TABLE_READER, TableFormat
from pipelex.tools.uri.resolved_uri import UriKind

# The segment of a consumed path that stands for any item of a list: `("transcripts", "[]")`
# is every item of `transcripts`. A field name never contains brackets, so it cannot collide. It is the segment a file-format
# receiver's path takes too, which the two share.
LIST_ITEM_SEGMENT: Final[str] = FILE_LIST_ITEM_SEGMENT

# How many looks, each at a step of a sequence or at a name a visit follows, count as one more pipe visited. Each is a small
# part of the work a visit is, but a visit of a long sequence makes one for every step, however few pipes the steps name.
_LOOKUPS_PER_VISIT: Final[int] = 1000

# A model reference resolves through presets, aliases and waterfalls in a handful of hops; this
# only stops a malformed deck that points a reference back at itself.
_MAX_PRESET_HOPS: Final[int] = 8

# The formats a PipeStructure reading a spreadsheet reads, by their format key.
TABLE_FORMAT_KEYS: Final[frozenset[str]] = frozenset[str](TableFormat)

# How a refusal names a web-page model's declaration among the formats it reads.
_WEB_PAGE_INPUT: Final[str] = "web_page"

# The advice of a refusal, by what the file or the step must change.
_FORMAT_ADVICE: Final[str] = "Give a file in a format its model reads, or use a model that reads this format."
_FORMAT_OR_CONVERTER_ADVICE: Final[str] = (
    "Give a file in a format its model reads, use a model that reads this format, or configure a document converter."
)
_TABLE_ADVICE: Final[str] = "Give an Excel workbook (.xlsx) or a CSV file (.csv) to a step reading a spreadsheet."
_PAGE_VIEWS_MODEL_ADVICE: Final[str] = "Use a model that reads PDFs, or remove page_views from the step."
_PAGE_VIEWS_FILE_AND_MODEL_ADVICE: Final[str] = "Give a PDF to a model that reads PDFs, or remove page_views from the step."


class _Frame:
    """What the variables a visit sees stand for, and the batches it is made inside of.

    A variable stands for the path, from an entry input slot, of the value it holds: `{"transcript": ("transcripts", "[]")}`
    inside a batch over `transcripts`. A sequence changes its frame as its steps store values, and most steps change nothing
    in it, so what tells two frames apart is kept until a variable's path does change.
    """

    def __init__(self, *, paths: dict[str, tuple[str, ...]], batched_lists: tuple[tuple[str, ...], ...] = ()) -> None:
        self._paths = paths
        # The lists the batches enclosing the frame iterate over, outermost first.
        self.batched_lists = batched_lists
        self._followed: frozenset[tuple[str, tuple[str, ...]]] | None = None

    def __len__(self) -> int:
        """How many variables are followed: none, and a visit can find nothing."""
        return len(self._paths)

    @property
    def followed(self) -> frozenset[tuple[str, tuple[str, ...]]]:
        """Every variable with its path, which equals another frame's when both follow the same."""
        if self._followed is None:
            self._followed = frozenset(self._paths.items())
        return self._followed

    def get(self, *, name: str) -> tuple[str, ...] | None:
        return self._paths.get(name)

    def copy(self) -> "_Frame":
        frame = _Frame(paths=dict(self._paths), batched_lists=self.batched_lists)
        frame._followed = self._followed
        return frame

    def follow(self, *, name: str, path: tuple[str, ...]) -> bool:
        """Have the variable stand for this path, and tell whether that changed the frame."""
        if self._paths.get(name) == path:
            return False
        self._paths[name] = path
        self._followed = None
        return True

    def stop_following(self, *, names: Collection[str]) -> bool:
        """Follow these variables no more, and tell whether that changed the frame."""
        followed_names = [name for name in names if name in self._paths] if len(names) < len(self._paths) else self._paths.keys() & names
        for name in followed_names:
            del self._paths[name]
        if followed_names:
            self._followed = None
        return bool(followed_names)

    def inside_batch(self, *, batch_params: BatchParams) -> "_Frame":
        """The frame a batch's branch sees: the item slot stands for an item of the list slot, when that is tracked.

        The frame also records the list the batch iterates over, so a step slot found in the branch is judged at setup only
        when that list holds an item (`FileFormatReceiver.batched_lists`): over an empty list no branch runs, and a value the
        branches share reaches none of them.
        """
        paths = dict(self._paths)
        paths.pop(batch_params.input_item_stuff_name, None)
        list_path = _tracked_path(frame=self, variable_path=batch_params.input_list_stuff_name)
        if list_path:
            paths[batch_params.input_item_stuff_name] = (*list_path, LIST_ITEM_SEGMENT)
        return _Frame(paths=paths, batched_lists=(*self.batched_lists, list_path or UNTRACKED_LIST))


class FileConsumerKind(StrEnum):
    """How an operator consumes a file."""

    EXTRACT = "extract"
    LLM_DOCUMENT = "llm_document"
    JUDGMENT_DOCUMENT = "judgment_document"
    TABLE_READ = "table_read"
    DOC_GEN_TEMPLATE = "doc_gen_template"

    @property
    def model_type(self) -> ModelType | None:
        """The type of the model that reads the file, None for a step that reads it with no model."""
        match self:
            case FileConsumerKind.EXTRACT:
                return ModelType.TEXT_EXTRACTOR
            case FileConsumerKind.LLM_DOCUMENT:
                return ModelType.LLM
            case FileConsumerKind.JUDGMENT_DOCUMENT:
                return ModelType.JUDGMENT
            case FileConsumerKind.TABLE_READ:
                return None
            case FileConsumerKind.DOC_GEN_TEMPLATE:
                return ModelType.DOC_GEN

    @property
    def is_doc_gen_template(self) -> bool:
        """Whether the consumer fills the file as its template, which run setup also hands to the engine's checker."""
        match self:
            case FileConsumerKind.DOC_GEN_TEMPLATE:
                return True
            case FileConsumerKind.EXTRACT | FileConsumerKind.LLM_DOCUMENT | FileConsumerKind.JUDGMENT_DOCUMENT | FileConsumerKind.TABLE_READ:
                return False


class FileInputConsumer(BaseModel):
    """One operator that consumes the files of an entry input slot, with what its model reads."""

    model_config = ConfigDict(frozen=True)

    slot_name: str
    """The entry pipe's input slot the files come from."""

    consumed_path: tuple[str, ...]
    """The path, from the slot, of what the operator consumes: `("transcripts", "[]")` is every item."""

    pipe_ref: str
    pipe_code: str
    kind: FileConsumerKind

    model: str | None
    """The model the consumer resolves to: a concrete handle, or the waterfall it names. `None` when unresolved."""

    readable_formats: frozenset[str] | None
    """The format keys the model reads; `None` when the model could not be resolved, which makes the consumer opaque."""

    formats_read_by_every_model: frozenset[str] | None = None
    """The format keys every model that may serve reads, a waterfall's members all; `None` when unresolved.

    A step reads an Office file as its PDF when one of its models may not read the file's format, so the union above
    says whether the file can be read at all and this says whether it is converted first.
    """

    reads_web_pages: bool
    """Whether the model fetches a web page itself from an http(s) URL, which is then not format-checked."""

    is_conditional: bool
    """Whether the consumer is reached through a condition or a liftable step, so it may not run at all."""

    asks_for_page_views: bool
    """Whether the consumer also draws its file's pages as images, which only a PDF allows, whatever its model reads."""

    doc_gen_step: PipeDocGen | None = Field(default=None, exclude=True, repr=False)
    """The `PipeDocGen` step itself, for a consumer that fills the file as its template, so that run setup checks the step
    the walk reached: a step looked up again by its `pipe_ref` could miss a dependency package's step, whose library key
    carries the package's alias, or find a host step that shares its domain and code. Never serialized."""

    @property
    def model_type(self) -> ModelType | None:
        return self.kind.model_type

    @property
    def display_consumed_path(self) -> str:
        """The consumed path as a caller reads it: `transcripts[]`, `case.attachment`."""
        rendered = ""
        for segment in self.consumed_path:
            if segment == LIST_ITEM_SEGMENT:
                rendered += LIST_ITEM_SEGMENT
            elif rendered:
                rendered += f".{segment}"
            else:
                rendered = segment
        return rendered

    @property
    def listed_formats(self) -> set[str]:
        """What a refusal says the model reads: its file formats, and web pages when it fetches them."""
        listed_formats = set(self.readable_formats or ())
        if self.reads_web_pages:
            listed_formats.add(_WEB_PAGE_INPUT)
        return listed_formats

    @property
    def verb_phrase(self) -> str:
        """How a refusal says what the pipe does with the file."""
        match self.kind:
            case FileConsumerKind.EXTRACT:
                return "extracts it with"
            case FileConsumerKind.LLM_DOCUMENT | FileConsumerKind.JUDGMENT_DOCUMENT:
                return "gives it to"
            case FileConsumerKind.TABLE_READ:
                return "reads a table from it"
            case FileConsumerKind.DOC_GEN_TEMPLATE:
                return "fills it as its template with"

    def covers(self, *, file_input_path: tuple[str | int, ...]) -> bool:
        """Whether a file at this path in the inputs is among what the consumer consumes.

        A list index matches the item segment, and a consumed path covers everything below it, so
        `transcripts` covers `transcripts[2]` and `case` covers `case.attachment`.
        """
        normalized_path = tuple(LIST_ITEM_SEGMENT if isinstance(segment, int) else segment for segment in file_input_path)
        return normalized_path[: len(self.consumed_path)] == self.consumed_path


class _ResolvedModel(NamedTuple):
    """What a consumer's model reference resolved to."""

    model: str
    specs: list[InferenceModelSpec]


class FileInputWalk(NamedTuple):
    """What one walk of an entry pipe found for its file inputs."""

    consumers_by_slot: dict[str, list[FileInputConsumer]]
    """The operators that will consume each entry input slot's files, by slot name."""
    receivers_by_slot: dict[str, list[FileFormatReceiver]]
    """The slots of steps certain to run that receive each entry input slot's value, or part of it, and state file formats."""


def collect_file_input_consumers(entry_pipe: PipeAbstract) -> dict[str, list[FileInputConsumer]]:
    """For each input slot of the entry pipe, the operators that will consume its files (`walk_file_inputs`)."""
    return walk_file_inputs(entry_pipe).consumers_by_slot


def walk_file_inputs(entry_pipe: PipeAbstract) -> FileInputWalk:
    """For each input slot of the entry pipe, the operators that will consume its files and the step slots that receive them.

    Must run while the pipe's library is loaded: sub-pipes are resolved through the hub, and models
    through the model deck. A slot that reaches no consumer or no receiver has no entry.

    Args:
        entry_pipe: The pipe a run starts from.

    Returns:
        The consumers and the receivers, by entry input slot name, in the order the walk found them.
    """
    frame = _Frame(paths={input_name: (input_name,) for input_name in entry_pipe.inputs.root})
    walk = _ConsumerWalk(entry_pipe=entry_pipe, max_visits=get_config().interpreter.method_limits.max_file_input_walk_visits)
    _visit(pipe=entry_pipe, frame=frame, is_conditional=False, visiting=frozenset(), walk=walk)
    consumers_by_slot: dict[str, list[FileInputConsumer]] = {}
    # Two paths can reach one step with the same consumption, through different variables naming the same input: it is
    # one consumer, kept where the walk found it first. Distinct pipes can share a `pipe_ref`, a host's and a dependency's,
    # so a consumer is the same one only when everything the checks read of it is, the PipeDocGen step by identity.
    seen_consumers: set[tuple[Any, ...]] = set()
    for consumer in walk.consumers:
        identity: tuple[Any, ...] = (
            consumer.slot_name,
            consumer.consumed_path,
            consumer.pipe_ref,
            consumer.pipe_code,
            consumer.kind,
            consumer.model,
            _sorted_formats(formats=consumer.readable_formats),
            _sorted_formats(formats=consumer.formats_read_by_every_model),
            consumer.reads_web_pages,
            consumer.is_conditional,
            consumer.asks_for_page_views,
            id(consumer.doc_gen_step),
        )
        if identity in seen_consumers:
            continue
        seen_consumers.add(identity)
        consumers_by_slot.setdefault(consumer.slot_name, []).append(consumer)
    receivers_by_slot: dict[str, list[FileFormatReceiver]] = {}
    for receiver in walk.receivers:
        receivers_by_slot.setdefault(receiver.consumed_path[0], []).append(receiver)
    return FileInputWalk(consumers_by_slot=consumers_by_slot, receivers_by_slot=receivers_by_slot)


def _sorted_formats(*, formats: frozenset[str] | None) -> tuple[str, ...] | None:
    return None if formats is None else tuple(sorted(formats))


class ForeseenConversion(NamedTuple):
    """An Office file run setup expects a step to read as its PDF, which setup logs and the step decides again."""

    input_path: str
    pipe_code: str
    format_key: str
    reason: ConversionReason


class _ConsumerRefusal(NamedTuple):
    """Why a consumer cannot take a file, as the run's refusal states it."""

    sentence: str
    advice: str
    format_param: str
    model_param: str | None


#: How many of the violations it found a refusal writes out, before it says how many more there are.
MAX_REFUSALS_WRITTEN = 1000


def check_file_inputs_against_consumers(
    *, consumers_by_slot: dict[str, list[FileInputConsumer]], file_inputs: list[IdentifiedFileInput], can_convert_documents: bool
) -> list[ForeseenConversion]:
    """Refuse a run whose file inputs are certain to reach a consumer that cannot take them.

    Each file input is compared with the certain consumers that cover it: a consumer reached through a condition or a
    liftable step may never run, so it is left to the operator's own check. A consumer that asks for page views needs a
    PDF whatever its model reads; beyond that, a file of a known format is compared with what the model reads, a model
    that could not be resolved being opaque, and a web-page model given an http(s) URL fetching the page itself. Every
    violation is counted, and the first ones are written out together (`MAX_REFUSALS_WRITTEN`). When the runtime converts
    documents, an Office file a certain consumer will read as its PDF is accepted, and returned. A `PipeDocGen` step filling
    an input's file as its template is left to the check of the templates a run supplies, which judges the file from its
    bytes rather than its label.

    Every file is compared with every consumer of its input, so asynchronous code runs this in a worker thread.

    Args:
        consumers_by_slot: The consumers of the run's entry pipe, by entry input slot (`collect_file_input_consumers`).
        file_inputs: The run's file inputs with the formats run setup established
            (`collect_file_inputs`).
        can_convert_documents: Whether the runtime has a document converter, which turns an Office file into a PDF.

    Returns:
        The conversions certain consumers will run, in the order of the inputs, for setup to log.

    Raises:
        PipelineInputFormatUnsupportedError: If any file input is certain to reach a consumer that cannot take it.
        WorkRefusedError: The work policy refuses the comparisons.
    """
    foreseen_conversions: list[ForeseenConversion] = []
    if not file_inputs:
        return foreseen_conversions
    if is_work_policy_askable():
        comparison_count = sum(len(consumers_by_slot.get(str(file_input.path[0]), [])) for file_input in file_inputs)
        check_work(place=WorkPlace.FILE_INPUT_CHECKS, amounts={WorkMeasure.ITEMS: comparison_count})
    written_refusals: list[_ConsumerRefusal] = []
    refusal_count = 0
    # The code's parameters name one violation, the first, which the message lists among the others: its file is named
    # by the root input, as `input`, and the path down to it, as the location's `field`.
    first_violation: tuple[IdentifiedFileInput, _ConsumerRefusal] | None = None
    for file_input in file_inputs:
        slot_name = str(file_input.path[0])
        for consumer in consumers_by_slot.get(slot_name, []):
            if consumer.is_conditional or not consumer.covers(file_input_path=file_input.path):
                continue
            if consumer.kind.is_doc_gen_template:
                # The format established here is the caller's label or a sniff of the file's head, either of which can
                # call a workbook something else: a template's format is judged from its whole bytes by the check of the
                # templates a run supplies (`pipelex.pipeline.doc_gen_template_inputs`), which runs next.
                continue
            conversion_reason = _conversion_reason(file_input=file_input, consumer=consumer)
            if conversion_reason is not None and can_convert_documents:
                foreseen_conversions.append(
                    ForeseenConversion(
                        input_path=file_input.display_path,
                        pipe_code=consumer.pipe_code,
                        # A conversion reason is found only for a file of a known format.
                        format_key=file_input.format_key or UNKNOWN_FILE_TYPE,
                        reason=conversion_reason,
                    )
                )
                continue
            # Without a converter, a refusal a converter would have avoided says so.
            converter_would_help = conversion_reason is not None
            refusal = _page_views_refusal(file_input=file_input, consumer=consumer, converter_would_help=converter_would_help) or _format_refusal(
                file_input=file_input, consumer=consumer, converter_would_help=converter_would_help
            )
            if refusal is None:
                continue
            refusal_count += 1
            if refusal_count <= MAX_REFUSALS_WRITTEN:
                written_refusals.append(refusal)
            if first_violation is None:
                first_violation = (file_input, refusal)
    if first_violation is not None:
        sentences = [refusal.sentence for refusal in written_refusals]
        unwritten_count = refusal_count - len(written_refusals)
        if unwritten_count:
            sentences.append(f"And {unwritten_count} more of the same kind.")
        msg = " ".join([*sentences, *dict.fromkeys(refusal.advice for refusal in written_refusals)])
        violating_input, first_refusal = first_violation
        raise PipelineInputFormatUnsupportedError(msg, input_name=str(violating_input.path[0]), field=violating_input.display_path).with_params(
            format=first_refusal.format_param, model=first_refusal.model_param
        )
    return foreseen_conversions


def _conversion_reason(*, file_input: IdentifiedFileInput, consumer: FileInputConsumer) -> ConversionReason | None:
    """Why the consumer would read this file as its PDF given a document converter, `None` when it would not.

    The step's own rule, `conversion_reason_for_step`, applied to what the walk knows of the consumer's models, so a file
    setup accepts is one the step converts, and a file whose page views setup refuses is never converted at the step.
    """
    return conversion_reason_for_step(
        format_key=file_input.format_key,
        formats_read_by_some_model=consumer.readable_formats,
        formats_read_by_every_model=consumer.formats_read_by_every_model,
        asks_for_page_views=consumer.asks_for_page_views,
    )


def _page_views_refusal(*, file_input: IdentifiedFileInput, consumer: FileInputConsumer, converter_would_help: bool) -> _ConsumerRefusal | None:
    """Why a consumer asking for page views cannot draw them from this file, `None` when it can or may.

    A file of a known format other than PDF cannot. A PDF can and a file of unknown format, a URL that declares no type
    above all, may, unless the consumer's model reads no PDF: that step gives page views for nothing it reads, whatever
    the file declares.
    """
    if not consumer.asks_for_page_views:
        return None
    format_key = file_input.format_key
    reads_no_pdf = consumer.readable_formats is not None and PDF_FORMAT_KEY not in consumer.readable_formats
    if format_key is not None and format_key != PDF_FORMAT_KEY:
        return _ConsumerRefusal(
            sentence=(
                f"Input '{file_input.display_path}' is {describe_file_format(format_key=format_key, mime_type=file_input.mime_type)}: "
                f"pipe '{consumer.pipe_code}' asks for page views, which are drawn from a PDF."
            ),
            advice=_page_views_file_advice(reads_no_pdf=reads_no_pdf, converter_would_help=converter_would_help),
            format_param=format_key,
            model_param=consumer.model if reads_no_pdf else PAGE_VIEWS_RENDERER,
        )
    if not reads_no_pdf:
        return None
    return _ConsumerRefusal(
        sentence=(
            f"Input '{file_input.display_path}': pipe '{consumer.pipe_code}' asks for page views, which are drawn from a PDF, "
            f"and model '{consumer.model}' reads {describe_format_keys(format_keys=consumer.listed_formats)}."
        ),
        advice=_PAGE_VIEWS_MODEL_ADVICE,
        format_param=format_key or UNKNOWN_FILE_TYPE,
        model_param=consumer.model,
    )


def _page_views_file_advice(*, reads_no_pdf: bool, converter_would_help: bool) -> str:
    if reads_no_pdf:
        return _PAGE_VIEWS_FILE_AND_MODEL_ADVICE
    if converter_would_help:
        return PAGE_VIEWS_FILE_OR_CONVERTER_ADVICE
    return PAGE_VIEWS_FILE_ADVICE


def _format_refusal(*, file_input: IdentifiedFileInput, consumer: FileInputConsumer, converter_would_help: bool) -> _ConsumerRefusal | None:
    """Why this consumer's model cannot read this file, `None` when it can or when that cannot be known."""
    format_key = file_input.format_key
    if format_key is None or consumer.readable_formats is None:
        return None
    if consumer.reads_web_pages and _is_http_url(uri_kind=file_input.uri_kind):
        return None
    if format_key in consumer.readable_formats:
        return None
    file_format = describe_file_format(format_key=format_key, mime_type=file_input.mime_type)
    match consumer.kind:
        case FileConsumerKind.TABLE_READ:
            # A CSV file is often declared with a type naming no table format, which the step then judges by the file's
            # name, reading its bytes too (`table_format_key_of`): a name naming a table format leaves it to the step.
            if file_input.file_name is not None and table_format_named_by(file_name=file_input.file_name) is not None:
                return None
            return _ConsumerRefusal(
                sentence=(
                    f"Input '{file_input.display_path}' is {file_format}: "
                    f"pipe '{consumer.pipe_code}' {consumer.verb_phrase}, and reads {describe_format_keys(format_keys=consumer.listed_formats)} only."
                ),
                advice=_TABLE_ADVICE,
                format_param=format_key,
                model_param=consumer.model,
            )
        case FileConsumerKind.EXTRACT | FileConsumerKind.LLM_DOCUMENT | FileConsumerKind.JUDGMENT_DOCUMENT | FileConsumerKind.DOC_GEN_TEMPLATE:
            pass
    return _ConsumerRefusal(
        sentence=(
            f"Input '{file_input.display_path}' is {file_format}: "
            f"pipe '{consumer.pipe_code}' {consumer.verb_phrase} model '{consumer.model}', "
            f"which reads {describe_format_keys(format_keys=consumer.listed_formats)}."
        ),
        advice=_FORMAT_OR_CONVERTER_ADVICE if converter_would_help else _FORMAT_ADVICE,
        format_param=format_key,
        model_param=consumer.model,
    )


def _is_http_url(*, uri_kind: UriKind) -> bool:
    match uri_kind:
        case UriKind.HTTP_URL:
            return True
        case UriKind.LOCAL_PATH | UriKind.PIPELEX_STORAGE | UriKind.BASE64_DATA_URL:
            return False


class _VisitKey(NamedTuple):
    """What a visit of a pipe depends on besides the path it was reached by, so one key is visited once."""

    visit_key: str
    followed: frozenset[tuple[str, tuple[str, ...]]]
    batched_lists: tuple[tuple[str, ...], ...]
    is_conditional: bool


class _ConsumerWalk:
    """One walk of an entry pipe: the consumers it found, and what it remembers so that it visits each pipe once.

    A pipe reached along several paths with the same frame finds the same consumers each time, so it is visited once
    (`PathScopedMemo`), and what a step writes and which steps may be skipped are computed once per pipe. The walk is bounded
    all the same, since frames themselves can differ along every path: past `max_visits` visits, the method is refused. A
    visit goes through every step of a sequence and may follow many names, so those it looks at count too, many of them as
    one visit.
    """

    def __init__(self, *, entry_pipe: PipeAbstract, max_visits: int) -> None:
        self.consumers: list[FileInputConsumer] = []
        self.receivers: list[FileFormatReceiver] = []
        # A slot reached along several paths with the same path from the entry and inside the same batches is one receiver,
        # kept where it was found first; the slot's spec is compared by identity, since distinct pipes can share a code, a
        # host's and a dependency's. The batches are part of the key: a step reached in a batch runs only when its lists
        # hold an item, so it must not hide the same step reached outside it, which runs whatever they hold.
        self.receiver_keys: set[tuple[tuple[str, ...], int, tuple[tuple[str, ...], ...]]] = set()
        self.visit_memo: PathScopedMemo[_VisitKey, None] = PathScopedMemo()
        self.writes_memo: PathScopedMemo[str, _Writes] = PathScopedMemo()
        self.entry_pipe = entry_pipe
        self._max_visits = max_visits
        self._nb_visits = 0
        self._nb_pending_lookups = 0
        # The steps a run may skip, by the pipe holding them, since a pipe is visited once per frame.
        self._liftable_refs: dict[int, frozenset[str]] = {}

    def liftable_refs_of(self, *, pipe: PipeSequence | PipeParallel) -> frozenset[str]:
        """The refs of the steps or branches of the pipe that a run may skip, as the absence-taint analysis tells them."""
        liftable_refs = self._liftable_refs.get(id(pipe))
        if liftable_refs is None:
            liftable_steps = pipe.analyze_taint().liftable_steps if isinstance(pipe, PipeSequence) else pipe.analyze_branch_taint().liftable_steps
            liftable_refs = frozenset(liftable_step.pipe_ref for liftable_step in liftable_steps)
            self._liftable_refs[id(pipe)] = liftable_refs
        return liftable_refs

    def count_lookups(self, *, nb_lookups: int) -> None:
        """Count looks at steps and at followed names, many of which make one visit (`_LOOKUPS_PER_VISIT`)."""
        nb_visits, self._nb_pending_lookups = divmod(self._nb_pending_lookups + nb_lookups, _LOOKUPS_PER_VISIT)
        self.count_visits(nb_visits=nb_visits)

    def count_visits(self, *, nb_visits: int) -> None:
        """Count pipes visited, refusing the method once the walk passes its budget."""
        self._nb_visits += nb_visits
        if self._nb_visits > self._max_visits:
            msg = (
                f"Finding which steps of '{self.entry_pipe.pipe_ref}' read the run's file inputs would visit more than "
                f"{self._max_visits} pipes, the most this runtime visits for one run."
            )
            raise FileInputWalkBudgetError(msg, pipe_ref=self.entry_pipe.pipe_ref, budget=self._max_visits)


def _visit(*, pipe: PipeAbstract, frame: _Frame, is_conditional: bool, visiting: frozenset[str], walk: _ConsumerWalk) -> None:
    """Visit one pipe with the frame of tracked variables it sees, recording the consumers it holds.

    A pipe already visited with the same frame and conditionality, under a path that agrees with what that visit read, is
    not visited again: it would record the same consumers.
    """
    walk.visit_memo.touch(node=pipe.visit_key)
    if pipe.visit_key in visiting or not frame:
        return
    walk.count_lookups(nb_lookups=len(frame))
    walk.visit_memo.recall_or_compute(
        key=_VisitKey(visit_key=pipe.visit_key, followed=frame.followed, batched_lists=frame.batched_lists, is_conditional=is_conditional),
        path=visiting,
        compute=lambda: _visit_pipe(pipe=pipe, frame=frame, is_conditional=is_conditional, visiting=visiting | {pipe.visit_key}, walk=walk),
    )


def _visit_pipe(*, pipe: PipeAbstract, frame: _Frame, is_conditional: bool, visiting: frozenset[str], walk: _ConsumerWalk) -> None:
    """The visit `_visit` makes once per pipe, frame and conditionality; `visiting` already holds the pipe."""
    walk.count_visits(nb_visits=1)
    if pipe is not walk.entry_pipe and not is_conditional:
        _record_file_format_receivers(pipe=pipe, frame=frame, walk=walk)
    if isinstance(pipe, PipeSequence):
        _visit_sequence(sequence=pipe, frame=frame, is_conditional=is_conditional, visiting=visiting, walk=walk)
    elif isinstance(pipe, PipeParallel):
        liftable_refs = walk.liftable_refs_of(pipe=pipe)
        for sub_pipe in pipe.parallel_sub_pipes:
            _visit_sub_pipe(sub_pipe=sub_pipe, frame=frame, is_conditional=is_conditional, liftable_refs=liftable_refs, visiting=visiting, walk=walk)
    elif isinstance(pipe, PipeBatch):
        if branch_pipe := get_optional_pipe(pipe_code=pipe.branch_pipe_code):
            _visit(
                pipe=branch_pipe,
                frame=frame.inside_batch(batch_params=pipe.batch_params),
                is_conditional=is_conditional,
                visiting=visiting,
                walk=walk,
            )
    elif isinstance(pipe, PipeCondition):
        for outcome_pipe_code in sorted(pipe.pipe_dependencies()):
            if outcome_pipe := get_optional_pipe(pipe_code=outcome_pipe_code):
                _visit(pipe=outcome_pipe, frame=frame, is_conditional=True, visiting=visiting, walk=walk)
    elif isinstance(pipe, PipeExtract):
        _record_extract_consumer(pipe_extract=pipe, frame=frame, is_conditional=is_conditional, consumers=walk.consumers)
    elif isinstance(pipe, PipeLLM):
        _record_llm_document_consumers(pipe_llm=pipe, frame=frame, is_conditional=is_conditional, consumers=walk.consumers)
    elif isinstance(pipe, PipeJudge):
        _record_judgment_document_consumers(pipe_judge=pipe, frame=frame, is_conditional=is_conditional, consumers=walk.consumers)
    elif isinstance(pipe, PipeStructure) and pipe.reads_document():
        _record_table_read_consumer(pipe_structure=pipe, frame=frame, is_conditional=is_conditional, consumers=walk.consumers)
    elif isinstance(pipe, PipeDocGen):
        _record_doc_gen_template_consumer(pipe_doc_gen=pipe, frame=frame, is_conditional=is_conditional, consumers=walk.consumers)


def _visit_sequence(*, sequence: PipeSequence, frame: _Frame, is_conditional: bool, visiting: frozenset[str], walk: _ConsumerWalk) -> None:
    liftable_refs = walk.liftable_refs_of(pipe=sequence)
    typed_flow = sequence.build_typed_flow() if any(isinstance(step, BindingStep) for step in sequence.sequential_sub_pipes) else None
    step_frame = frame.copy()
    # The steps visited since the frame last changed, by the pipe each names and what it batches over: visiting the same one
    # again would find what it found.
    visited_steps: set[tuple[str, str | None, str | None]] = set()
    for step_index, sub_pipe in enumerate(sequence.sequential_sub_pipes):
        walk.count_lookups(nb_lookups=1)
        if isinstance(sub_pipe, BindingStep):
            # A binding stores a copy of the value at its path, and its result stands for where that value comes from, built
            # on the path its root stands for: a single value, a renamed copy or one list field of a single root is at the
            # entry path it reads, and a list whose last field is itself a list, gathered across the items of a list root or
            # of a list crossed before it, holds the items of that field, `("cases", "[]", "transcripts")` for
            # `cases.transcripts` over a list root. A batch over the result, a dotted `batch_over` included, then maps its
            # item to that path followed by the item segment, which covers a file at `cases[1].transcripts[0]`. A list
            # gathered from a field that is not a list, `cases.attachment`, holds values sitting at `cases[].attachment`
            # rather than at the items of one path, which a frame cannot say, since it maps a slot to the value at one path
            # and a batch's item to that path's items, so its result stops being followed.
            derivation = typed_flow.binding_derivations.get(step_index) if typed_flow is not None else None
            root_path = step_frame.get(name=sub_pipe.root_name)
            provenance_path = derivation.provenance_path(item_segment=LIST_ITEM_SEGMENT) if derivation is not None else None
            is_frame_changed = (
                step_frame.stop_following(names=(sub_pipe.output_name,))
                if root_path is None or provenance_path is None
                else step_frame.follow(name=sub_pipe.output_name, path=(*root_path, *provenance_path))
            )
            if is_frame_changed:
                visited_steps.clear()
            continue
        batch_params = sub_pipe.batch_params
        step_key = (
            sub_pipe.pipe_code,
            batch_params.input_list_stuff_name if batch_params else None,
            batch_params.input_item_stuff_name if batch_params else None,
        )
        step_pipe: PipeAbstract | None
        if step_key in visited_steps:
            step_pipe = get_optional_pipe(pipe_code=sub_pipe.pipe_code)
        else:
            visited_steps.add(step_key)
            step_pipe = _visit_sub_pipe(
                sub_pipe=sub_pipe, frame=step_frame, is_conditional=is_conditional, liftable_refs=liftable_refs, visiting=visiting, walk=walk
            )
        # Whatever the step writes into the flow overwrites the slot of that name: later steps read
        # the step's result there, not the input, so it stops being followed.
        step_writes = _sub_pipe_writes(sub_pipe=sub_pipe, step_pipe=step_pipe, visiting=frozenset(), walk=walk)
        if step_writes.may_write_any:
            return
        if step_frame.stop_following(names=step_writes.names):
            visited_steps.clear()


class _Writes(NamedTuple):
    """The names a step may write into the working memory of the sequence that runs it."""

    names: frozenset[str]
    may_write_any: bool
    """Whether it may write a name the walk cannot know statically, after which nothing is followed."""


_NO_WRITES: Final[_Writes] = _Writes(names=frozenset(), may_write_any=False)
_ANY_WRITES: Final[_Writes] = _Writes(names=frozenset(), may_write_any=True)


def _sub_pipe_writes(*, sub_pipe: SubPipe, step_pipe: PipeAbstract | None, visiting: frozenset[str], walk: _ConsumerWalk) -> _Writes:
    """What a controller's step writes into the memory it runs on: its result, and whatever its pipe writes there.

    A batched step runs every item on a copy of the memory, and only its result comes back.
    """
    result_names = frozenset({sub_pipe.output_name}) if sub_pipe.output_name else frozenset[str]()
    if sub_pipe.batch_params:
        return _Writes(names=result_names, may_write_any=False)
    if step_pipe is None:
        return _ANY_WRITES
    pipe_writes = _pipe_writes(pipe=step_pipe, visiting=visiting, walk=walk)
    return _Writes(names=result_names | pipe_writes.names, may_write_any=pipe_writes.may_write_any)


def _pipe_writes(*, pipe: PipeAbstract, visiting: frozenset[str], walk: _ConsumerWalk) -> _Writes:
    """What a pipe writes into the memory it runs on, besides its own result, which its caller names.

    A sequence runs its steps on that memory and a condition runs its outcome on it, so what they
    write lands in the caller's memory too. A parallel runs its branches on copies and writes back
    only its branch results, when it adds each of them. A batch runs on copies. An operator writes
    only its result. Computed once per pipe for the walk, under a path that agrees with what it read.
    """
    walk.writes_memo.touch(node=pipe.visit_key)
    if pipe.visit_key in visiting:
        return _NO_WRITES
    return walk.writes_memo.recall_or_compute(
        key=pipe.visit_key, path=visiting, compute=lambda: _compute_pipe_writes(pipe=pipe, visiting=visiting | {pipe.visit_key}, walk=walk)
    )


def _compute_pipe_writes(*, pipe: PipeAbstract, visiting: frozenset[str], walk: _ConsumerWalk) -> _Writes:
    """The writes `_pipe_writes` remembers for a pipe; `visiting` already holds it."""
    if isinstance(pipe, PipeSequence):
        return _merge_writes(
            writes=[
                _Writes(names=frozenset({sub_pipe.output_name}), may_write_any=False)
                if isinstance(sub_pipe, BindingStep)
                else _sub_pipe_writes(sub_pipe=sub_pipe, step_pipe=get_optional_pipe(pipe_code=sub_pipe.pipe_code), visiting=visiting, walk=walk)
                for sub_pipe in pipe.sequential_sub_pipes
            ]
        )
    if isinstance(pipe, PipeCondition):
        # The alias a condition adds is named after the value its expression renders to.
        if pipe.add_alias_from_expression_to:
            return _ANY_WRITES
        outcome_writes: list[_Writes] = []
        for outcome_pipe_code in pipe.pipe_dependencies():
            outcome_pipe = get_optional_pipe(pipe_code=outcome_pipe_code)
            outcome_writes.append(_pipe_writes(pipe=outcome_pipe, visiting=visiting, walk=walk) if outcome_pipe else _ANY_WRITES)
        return _merge_writes(writes=outcome_writes)
    if isinstance(pipe, PipeParallel) and pipe.add_each_output:
        return _Writes(names=frozenset(branch.output_name for branch in pipe.parallel_sub_pipes if branch.output_name), may_write_any=False)
    return _NO_WRITES


def _merge_writes(*, writes: list[_Writes]) -> _Writes:
    return _Writes(
        names=frozenset[str]().union(*(step_writes.names for step_writes in writes)),
        may_write_any=any(step_writes.may_write_any for step_writes in writes),
    )


def _visit_sub_pipe(
    *,
    sub_pipe: SubPipe,
    frame: _Frame,
    is_conditional: bool,
    liftable_refs: frozenset[str],
    visiting: frozenset[str],
    walk: _ConsumerWalk,
) -> PipeAbstract | None:
    """Visit a controller's step or branch, returning the pipe it resolved to, `None` when unresolved."""
    step_pipe = get_optional_pipe(pipe_code=sub_pipe.pipe_code)
    if step_pipe is None:
        return None
    step_frame = frame.inside_batch(batch_params=sub_pipe.batch_params) if sub_pipe.batch_params else frame
    _visit(
        pipe=step_pipe,
        frame=step_frame,
        is_conditional=is_conditional or step_pipe.pipe_ref in liftable_refs,
        visiting=visiting,
        walk=walk,
    )
    return step_pipe


def _record_file_format_receivers(*, pipe: PipeAbstract, frame: _Frame, walk: _ConsumerWalk) -> None:
    """Record each input slot of a step certain to run that receives a tracked value and has file formats to check it by.

    A slot reads the memory variable of its own name, so a slot whose name the frame tracks receives that entry path's
    value. A conditional step is not recorded: it may not run, and a check before the run must not refuse a file only a
    step that never runs would.
    """
    for slot_name, stuff_spec in pipe.inputs.root.items():
        consumed_path = frame.get(name=slot_name)
        if consumed_path is None:
            continue
        receiver_key = (consumed_path, id(stuff_spec), frame.batched_lists)
        if receiver_key in walk.receiver_keys:
            continue
        sites = FileFormatSites.make_from_stuff_spec(stuff_spec=stuff_spec)
        if sites.is_empty:
            continue
        walk.receiver_keys.add(receiver_key)
        walk.receivers.append(FileFormatReceiver(consumed_path=consumed_path, sites=sites, pipe_code=pipe.code, batched_lists=frame.batched_lists))


def _tracked_path(*, frame: _Frame, variable_path: str) -> tuple[str, ...] | None:
    """The entry path a dotted variable path stands for, when its root is tracked: `case.attachment` → `("case", "attachment")`."""
    root_name, *field_names = split_path_segments(path=variable_path)
    if root_path := frame.get(name=root_name):
        return (*root_path, *field_names)
    return None


def _record_extract_consumer(*, pipe_extract: PipeExtract, frame: _Frame, is_conditional: bool, consumers: list[FileInputConsumer]) -> None:
    # An Image input is an image by the setup check, and an extractor that reads no images is the
    # method author's choice of model, not the caller's input: only a document input is followed.
    if not pipe_extract.document_stuff_name:
        return
    consumed_path = _tracked_path(frame=frame, variable_path=pipe_extract.document_stuff_name)
    if consumed_path is None:
        return
    resolved_model = _resolve_extract_model(pipe_extract=pipe_extract)
    readable_formats: frozenset[str] | None = None
    formats_read_by_every_model: frozenset[str] | None = None
    reads_web_pages = False
    if resolved_model is not None:
        readable_formats = frozenset[str]().union(*(model_spec.readable_formats_for_extract for model_spec in resolved_model.specs))
        formats_read_by_every_model = _formats_read_by_every_model(
            formats_by_model=[model_spec.readable_formats_for_extract for model_spec in resolved_model.specs]
        )
        reads_web_pages = any(model_spec.is_web_page_supported_for_extract for model_spec in resolved_model.specs)
    consumers.append(
        FileInputConsumer(
            slot_name=consumed_path[0],
            consumed_path=consumed_path,
            pipe_ref=pipe_extract.pipe_ref,
            pipe_code=pipe_extract.code,
            kind=FileConsumerKind.EXTRACT,
            model=resolved_model.model if resolved_model else None,
            readable_formats=readable_formats,
            formats_read_by_every_model=formats_read_by_every_model,
            reads_web_pages=reads_web_pages,
            is_conditional=is_conditional,
            asks_for_page_views=pipe_extract.should_include_page_views,
        )
    )


def _record_table_read_consumer(*, pipe_structure: PipeStructure, frame: _Frame, is_conditional: bool, consumers: list[FileInputConsumer]) -> None:
    # A PipeStructure reading a spreadsheet reads its single Document input with no model, and reads only the table
    # formats: the reader stands where a model is named, so a refusal reads as every other consumer's does.
    consumed_path = _tracked_path(frame=frame, variable_path=pipe_structure.source_input_name)
    if consumed_path is None:
        return
    consumers.append(
        FileInputConsumer(
            slot_name=consumed_path[0],
            consumed_path=consumed_path,
            pipe_ref=pipe_structure.pipe_ref,
            pipe_code=pipe_structure.code,
            kind=FileConsumerKind.TABLE_READ,
            model=TABLE_READER,
            readable_formats=TABLE_FORMAT_KEYS,
            formats_read_by_every_model=TABLE_FORMAT_KEYS,
            reads_web_pages=False,
            is_conditional=is_conditional,
            asks_for_page_views=False,
        )
    )


def _record_doc_gen_template_consumer(*, pipe_doc_gen: PipeDocGen, frame: _Frame, is_conditional: bool, consumers: list[FileInputConsumer]) -> None:
    """Record the step as the consumer of its template input's file, which it reads in its own format alone."""
    if pipe_doc_gen.template_input is None:
        return
    consumed_path = _tracked_path(frame=frame, variable_path=pipe_doc_gen.template_input)
    if consumed_path is None:
        return
    model: str | None
    readable_formats: frozenset[str] | None
    try:
        model = pipe_doc_gen.resolve_engine().model
        readable_formats = frozenset({pipe_doc_gen.doc_gen_format.suffix})
    except (
        DocGenEngineMissingError,
        DocGenModelCapabilityError,
        ModelChoiceNotFoundError,
        ModelNotFoundError,
        ModelReferenceParseError,
    ):
        # The method's load resolved it, so only an engine gone since lands here: run setup's check of the step's template
        # resolves the engine again, and refuses the run there, before any step starts.
        model = None
        readable_formats = None
    consumers.append(
        FileInputConsumer(
            slot_name=consumed_path[0],
            consumed_path=consumed_path,
            pipe_ref=pipe_doc_gen.pipe_ref,
            pipe_code=pipe_doc_gen.code,
            kind=FileConsumerKind.DOC_GEN_TEMPLATE,
            model=model,
            readable_formats=readable_formats,
            formats_read_by_every_model=readable_formats,
            reads_web_pages=False,
            is_conditional=is_conditional,
            asks_for_page_views=False,
            doc_gen_step=pipe_doc_gen,
        )
    )


def _record_llm_document_consumers(*, pipe_llm: PipeLLM, frame: _Frame, is_conditional: bool, consumers: list[FileInputConsumer]) -> None:
    prompt_spec = pipe_llm.llm_prompt_spec
    document_references = [*(prompt_spec.user_document_references or []), *(prompt_spec.system_document_references or [])]
    if not document_references:
        return
    _record_document_consumers(
        document_references=document_references,
        resolved_model=_resolve_llm_model(pipe_llm=pipe_llm),
        kind=FileConsumerKind.LLM_DOCUMENT,
        pipe=pipe_llm,
        frame=frame,
        is_conditional=is_conditional,
        consumers=consumers,
    )


def _record_judgment_document_consumers(*, pipe_judge: PipeJudge, frame: _Frame, is_conditional: bool, consumers: list[FileInputConsumer]) -> None:
    # The prompt presents the documents it references, as a PipeLLM's does, and an input reaches the
    # judging model only through a template, so a document input the prompt does not reference is not
    # sent: only the prompt's references are followed.
    document_references = pipe_judge.prompt_content.document_references or []
    if not document_references:
        return
    _record_document_consumers(
        document_references=document_references,
        resolved_model=_resolve_judgment_model(pipe_judge=pipe_judge),
        kind=FileConsumerKind.JUDGMENT_DOCUMENT,
        pipe=pipe_judge,
        frame=frame,
        is_conditional=is_conditional,
        consumers=consumers,
    )


def _record_document_consumers(
    *,
    document_references: Sequence[DocumentReference],
    resolved_model: _ResolvedModel | None,
    kind: FileConsumerKind,
    pipe: PipeAbstract,
    frame: _Frame,
    is_conditional: bool,
    consumers: list[FileInputConsumer],
) -> None:
    """Record one consumer for each document a prompt presents that comes from a tracked entry input.

    A prompt-shaped operator hands its documents to its model as files, so each reference whose root is
    tracked consumes that input's files, read by the formats the model reads.
    """
    readable_formats: frozenset[str] | None = None
    formats_read_by_every_model: frozenset[str] | None = None
    if resolved_model is not None:
        readable_formats = frozenset[str]().union(*(model_spec.supported_document_types for model_spec in resolved_model.specs))
        formats_read_by_every_model = _formats_read_by_every_model(
            formats_by_model=[model_spec.supported_document_types for model_spec in resolved_model.specs]
        )
    # A model that reads no documents at all is the method author's choice of model, which the load or
    # the worker reports as a capability error: there is no caller's format to refuse.
    if not readable_formats:
        return
    for document_reference in document_references:
        consumed_path = _tracked_path(frame=frame, variable_path=document_reference.variable_path)
        # A document read from the items of a list is sent only if the template prints it, which a loop may not do for each
        is_reference_conditional = is_conditional or document_reference.is_read_from_items
        if consumed_path is None:
            continue
        consumers.append(
            FileInputConsumer(
                slot_name=consumed_path[0],
                consumed_path=consumed_path,
                pipe_ref=pipe.pipe_ref,
                pipe_code=pipe.code,
                kind=kind,
                model=resolved_model.model if resolved_model else None,
                readable_formats=readable_formats,
                formats_read_by_every_model=formats_read_by_every_model,
                reads_web_pages=False,
                is_conditional=is_reference_conditional,
                asks_for_page_views=False,
            )
        )


def _formats_read_by_every_model(*, formats_by_model: list[set[str]]) -> frozenset[str]:
    """The formats every model reads, what a step reads without converting whichever model serves it."""
    if not formats_by_model:
        return frozenset()
    return frozenset[str](formats_by_model[0]).intersection(*formats_by_model[1:])


def _resolve_judgment_model(*, pipe_judge: PipeJudge) -> _ResolvedModel | None:
    """The model a PipeJudge's choice resolves to, through the deck chain and any preset, `None` when unresolvable."""
    try:
        model_reference = judgment_setting_of_choice(judgment_choice=pipe_judge.judgment_choice, pipe_code=pipe_judge.code).model
    except (JudgmentModelMissingError, ModelChoiceNotFoundError, ModelReferenceParseError):
        return None
    return _resolved_model(model_reference=model_reference, model_type=ModelType.JUDGMENT)


def _resolve_extract_model(*, pipe_extract: PipeExtract) -> _ResolvedModel | None:
    """The model a PipeExtract's choice resolves to, through the deck chain and any preset, `None` when unresolvable."""
    model_deck = get_model_deck()
    try:
        model_reference = resolve_extract_setting(extract_choice=pipe_extract.extract_choice).model
        for _hop in range(_MAX_PRESET_HOPS):
            if not _is_preset(model_reference=model_reference):
                break
            model_reference = model_deck.get_extract_setting(extract_choice=model_reference).model
    except (ModelChoiceNotFoundError, ModelReferenceParseError):
        return None
    return _resolved_model(model_reference=model_reference, model_type=ModelType.TEXT_EXTRACTOR)


def _resolve_llm_model(*, pipe_llm: PipeLLM) -> _ResolvedModel | None:
    """The model a PipeLLM's documents reach, `None` when unresolvable.

    Which of its two settings serves the prompt depends on its output: a single text goes to the
    text setting, anything else to the object setting. A text output can still be generated as a
    list when a step asks for several, so a pipe whose output is text reaches both, and reads a
    format when either model reads it.
    """
    llm_for_text_choice = pipe_llm.llm_choices.for_text if pipe_llm.llm_choices else None
    llm_for_object_choice = pipe_llm.llm_choices.for_object if pipe_llm.llm_choices else None
    try:
        object_model = resolve_llm_setting_for_object(llm_choice=llm_for_object_choice, llm_choice_for_text=llm_for_text_choice).model
        model_references = [object_model]
        if get_concept_library().is_compatible(
            tested_concept=pipe_llm.output.concept,
            wanted_concept=get_native_concept(native_concept=NativeConceptCode.TEXT),
            strict=True,
        ):
            text_model = resolve_llm_setting_for_text(llm_choice=llm_for_text_choice).model
            model_references = [text_model] if text_model == object_model else [text_model, object_model]
        model_references = [_resolve_llm_presets(model_reference=model_reference) for model_reference in model_references]
    except (ModelChoiceNotFoundError, ModelReferenceParseError):
        return None
    model_specs: list[InferenceModelSpec] = []
    for model_reference in model_references:
        model_specs.extend(resolve_model_specs(model_reference=model_reference, model_type=ModelType.LLM))
    if not model_specs:
        return None
    return _ResolvedModel(model=_display_model(model_references=model_references, model_specs=model_specs), specs=model_specs)


def _resolve_llm_presets(*, model_reference: str) -> str:
    model_deck = get_model_deck()
    for _hop in range(_MAX_PRESET_HOPS):
        if not _is_preset(model_reference=model_reference):
            break
        model_reference = model_deck.get_llm_setting(llm_choice=model_reference).model
    return model_reference


def _is_preset(*, model_reference: str) -> bool:
    match ModelReference.parse(model_reference).kind:
        case ModelReferenceKind.PRESET:
            return True
        case ModelReferenceKind.ALIAS | ModelReferenceKind.WATERFALL | ModelReferenceKind.HANDLE:
            return False


def _resolved_model(*, model_reference: str, model_type: ModelType) -> _ResolvedModel | None:
    model_specs = resolve_model_specs(model_reference=model_reference, model_type=model_type)
    if not model_specs:
        return None
    return _ResolvedModel(model=_display_model(model_references=[model_reference], model_specs=model_specs), specs=model_specs)


def _display_model(*, model_references: list[str], model_specs: list[InferenceModelSpec]) -> str:
    """How a message names the model: its concrete handle when there is one, else the references as written."""
    spec_names = sorted({model_spec.name for model_spec in model_specs})
    if len(spec_names) == 1:
        return spec_names[0]
    return " or ".join(model_references)
