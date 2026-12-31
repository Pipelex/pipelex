"""The static walk that finds, for each input slot of an entry pipe, the operators that will consume its files.

It follows the slots by name through the controllers, the way the absence-taint analysis does: a
sequence visits its steps in order and stops following a slot a step overwrites, a batch maps the
list slot to its item slot, a parallel visits every branch, and a condition or a liftable step makes
whatever lies below it conditional. A `PipeFunc`, a `PipeCompose` or an unresolved pipe consumes
nothing as far as the walk knows. A `PipeExtract` consumes its document input with the formats its
resolved model reads, and a `PipeLLM` the documents its prompt references, by dotted path.
"""

from collections.abc import Callable

import pytest
from pytest_mock import MockerFixture

from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.cogt.models.model_reference_specs import resolve_model_specs
from pipelex.config import get_config
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.interpreter_hub import get_library_manager, get_required_pipe
from pipelex.kernel.llm_ops import resolve_llm_setting_for_object, resolve_llm_setting_for_text
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.pipe_controllers.sequence.pipe_sequence import PipeSequence
from pipelex.pipeline import file_input_consumers as file_input_consumers_module
from pipelex.pipeline.exceptions import FileInputWalkBudgetError
from pipelex.pipeline.file_input_consumers import FileConsumerKind, FileInputConsumer, collect_file_input_consumers
from pipelex.runtime_hub import get_model_deck
from pipelex.system.registries.func_registry import pipe_func

PDF_ONLY_MODEL = "pypdfium2-extract-pdf"
DOCLING_MODEL = "docling-extract-text"
TEXT_ONLY_LLM = "gemini-3.5-flash-lite"
DOCLING_FORMATS = frozenset({"pdf", "docx", "pptx", "xlsx", "html", "md", "csv", "txt", "vtt", "eml", "image"})

_EXTRACTORS_MTHDS = f"""
[pipe.extract_pdf]
type = "PipeExtract"
description = "Extract a transcript with a model reading PDF only"
inputs = {{ transcript = "Document" }}
output = "Page[]"
model = "{PDF_ONLY_MODEL}"

[pipe.extract_any]
type = "PipeExtract"
description = "Extract a transcript with a model reading Office files too"
inputs = {{ transcript = "Document" }}
output = "Page[]"
model = "{DOCLING_MODEL}"
"""


@pipe_func()
def file_consumers_replace_transcript(working_memory: WorkingMemory) -> DocumentContent:
    return DocumentContent(url=working_memory.get_stuff_as_document(name="transcript").url)


def _bundle(*, domain: str, pipes: str) -> str:
    return f'domain = "{domain}"\ndescription = "File input consumers test"\n{pipes}\n{_EXTRACTORS_MTHDS}'


def _consumers(*, load_empty_library: Callable[[], str], domain: str, pipes: str) -> dict[str, list[FileInputConsumer]]:
    """Load the bundle into a fresh library and walk its `main` pipe."""
    library_id = load_empty_library()
    blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=_bundle(domain=domain, pipes=pipes))
    get_library_manager().load_from_blueprints(library_id=library_id, blueprints=[blueprint])
    return collect_file_input_consumers(get_required_pipe(pipe_code=f"{domain}.main"))


def _summary(consumers: list[FileInputConsumer]) -> list[tuple[str, str, bool]]:
    return sorted((consumer.pipe_code, consumer.display_consumed_path, consumer.is_conditional) for consumer in consumers)


class TestFileInputConsumers:
    def test_a_sequence_step_consumes_the_input(self, load_empty_library: Callable[[], str]):
        pipes = """
[pipe.main]
type = "PipeSequence"
description = "Extract the transcript"
inputs = { transcript = "Document" }
output = "Page[]"
steps = [{ pipe = "extract_pdf", result = "pages" }]
"""
        consumers = _consumers(load_empty_library=load_empty_library, domain="fic_seq", pipes=pipes)

        (consumer,) = consumers["transcript"]
        assert consumer.pipe_code == "extract_pdf"
        assert consumer.consumed_path == ("transcript",)
        assert consumer.model == PDF_ONLY_MODEL
        assert consumer.readable_formats == frozenset({"pdf"})
        assert consumer.reads_web_pages is False
        assert consumer.is_conditional is False

    def test_a_slot_overwritten_before_the_consumer_is_not_followed(self, load_empty_library: Callable[[], str]):
        pipes = """
[pipe.main]
type = "PipeSequence"
description = "Replace the transcript, then extract it"
inputs = { transcript = "Document" }
output = "Page[]"
steps = [
    { pipe = "replace_transcript", result = "transcript" },
    { pipe = "extract_pdf", result = "pages" },
]

[pipe.replace_transcript]
type = "PipeFunc"
description = "Replace the transcript with another document"
inputs = { transcript = "Document" }
output = "Document"
function_name = "tests.integration.pipelex.pipeline.test_file_input_consumers.file_consumers_replace_transcript"
"""
        consumers = _consumers(load_empty_library=load_empty_library, domain="fic_overwrite", pipes=pipes)

        assert consumers.get("transcript", []) == []

    @pytest.mark.parametrize(
        ("domain", "main_inputs", "converter_pipe"),
        [
            (
                "fic_nested_overwrite",
                'transcript = "Document"',
                """
[pipe.convert_transcript]
type = "PipeSequence"
description = "Convert the transcript in place"
inputs = { transcript = "Document" }
output = "Document"
steps = [{ pipe = "replace_transcript", result = "transcript" }]
""",
            ),
            (
                "fic_condition_overwrite",
                'transcript = "Document", mode = "Text"',
                """
[pipe.convert_transcript]
type = "PipeCondition"
description = "Convert the transcript in place when asked to"
inputs = { transcript = "Document", mode = "Text" }
output = "Document"
expression = "mode"
default_outcome = "fail"

[pipe.convert_transcript.outcomes]
convert = "convert_in_place"

[pipe.convert_in_place]
type = "PipeSequence"
description = "Convert the transcript in place"
inputs = { transcript = "Document" }
output = "Document"
steps = [{ pipe = "replace_transcript", result = "transcript" }]
""",
            ),
        ],
    )
    def test_a_slot_a_nested_controller_overwrites_is_not_followed(
        self, load_empty_library: Callable[[], str], domain: str, main_inputs: str, converter_pipe: str
    ):
        """A nested sequence or a condition outcome runs on the caller's working memory, so what its steps write overwrites the caller's slots."""
        pipes = f"""
[pipe.main]
type = "PipeSequence"
description = "Convert the transcript, then extract it"
inputs = {{ {main_inputs} }}
output = "Page[]"
steps = [
    {{ pipe = "convert_transcript", result = "converted" }},
    {{ pipe = "extract_pdf", result = "pages" }},
]
{converter_pipe}
[pipe.replace_transcript]
type = "PipeFunc"
description = "Replace the transcript with another document"
inputs = {{ transcript = "Document" }}
output = "Document"
function_name = "tests.integration.pipelex.pipeline.test_file_input_consumers.file_consumers_replace_transcript"
"""
        consumers = _consumers(load_empty_library=load_empty_library, domain=domain, pipes=pipes)

        assert consumers.get("transcript", []) == []

    def test_a_batch_step_maps_the_list_slot_to_its_item_slot(self, load_empty_library: Callable[[], str]):
        pipes = """
[pipe.main]
type = "PipeSequence"
description = "Extract every transcript"
inputs = { transcripts = "Document[]" }
output = "Page[]"
steps = [{ pipe = "extract_pdf", batch_over = "transcripts", batch_as = "transcript", result = "pages" }]
"""
        consumers = _consumers(load_empty_library=load_empty_library, domain="fic_batch_step", pipes=pipes)

        assert _summary(consumers["transcripts"]) == [("extract_pdf", "transcripts[]", False)]
        assert "transcript" not in consumers

    @pytest.mark.parametrize(
        ("root_name", "root_concept", "steps", "expected_summary"),
        [
            pytest.param(
                "case",
                "Case",
                ['{ pipe = "extract_pdf", batch_over = "case.transcripts", batch_as = "transcript", result = "pages" }'],
                [("extract_pdf", "case.transcripts[]", False)],
                id="one-list-field-of-a-single-root",
            ),
            pytest.param(
                "cases",
                "Case[]",
                ['{ pipe = "extract_pdf", batch_over = "cases.transcripts", batch_as = "transcript", result = "pages" }'],
                [("extract_pdf", "cases[].transcripts[]", False)],
                id="a-list-field-of-every-item-of-a-list-root",
            ),
            pytest.param(
                "cases",
                "Case[]",
                [
                    '{ from = "cases.transcripts", result = "case_transcripts" }',
                    '{ pipe = "extract_pdf", batch_over = "case_transcripts", batch_as = "transcript", result = "pages" }',
                ],
                [("extract_pdf", "cases[].transcripts[]", False)],
                id="an-explicit-binding-then-a-batch",
            ),
            pytest.param(
                "case",
                "Case",
                ['{ pipe = "extract_pdf", batch_over = "case.folders.transcripts", batch_as = "transcript", result = "pages" }'],
                [("extract_pdf", "case.folders[].transcripts[]", False)],
                id="a-list-field-of-every-item-of-a-list-field",
            ),
            pytest.param(
                "cases",
                "Case[]",
                ['{ pipe = "extract_pdf", batch_over = "cases.attachment", batch_as = "transcript", result = "pages" }'],
                [],
                id="a-single-field-gathered-across-items",
            ),
        ],
    )
    def test_a_bound_list_maps_its_items_to_where_they_come_from(
        self,
        load_empty_library: Callable[[], str],
        root_name: str,
        root_concept: str,
        steps: list[str],
        expected_summary: list[tuple[str, str, bool]],
    ):
        """A dotted `batch_over` binds its path, then batches over the bound list, as an explicit binding then a batch does.

        A list whose last field is itself a list holds the items of that field, wherever the path crossed a list before it, so
        the batch maps its item to every item of that field. A list gathered from a single field of every item has no path the
        walk can give its items, so it is not followed.
        """
        pipes = f"""
[concept.Folder]
description = "A folder of a case file"

[concept.Folder.structure]
transcripts = {{ type = "list", item_type = "concept", item_concept_ref = "native.Document", description = "Its transcripts", required = true }}

[concept.Case]
description = "A case file"

[concept.Case.structure]
transcripts = {{ type = "list", item_type = "concept", item_concept_ref = "native.Document", description = "Its transcripts", required = true }}
attachment = {{ type = "concept", concept_ref = "native.Document", description = "Its attachment", required = true }}
folders = {{ type = "list", item_type = "concept", item_concept_ref = "Folder", description = "Its folders", required = true }}

[pipe.main]
type = "PipeSequence"
description = "Extract every transcript of the case files"
inputs = {{ {root_name} = "{root_concept}" }}
output = "Page[]"
steps = [{", ".join(steps)}]
"""
        consumers = _consumers(load_empty_library=load_empty_library, domain="fic_bound_list", pipes=pipes)

        assert _summary(consumers.get(root_name, [])) == expected_summary
        assert set(consumers) <= {root_name}

    def test_a_standalone_pipe_batch_maps_the_list_slot_to_its_item_slot(self, load_empty_library: Callable[[], str]):
        pipes = """
[pipe.main]
type = "PipeBatch"
description = "Extract every transcript"
inputs = { transcripts = "Document[]" }
output = "Page[]"
branch_pipe_code = "extract_pdf"
input_list_name = "transcripts"
input_item_name = "transcript"
"""
        consumers = _consumers(load_empty_library=load_empty_library, domain="fic_batch", pipes=pipes)

        assert _summary(consumers["transcripts"]) == [("extract_pdf", "transcripts[]", False)]

    def test_every_parallel_branch_is_visited(self, load_empty_library: Callable[[], str]):
        pipes = """
[concept.BothExtractions]
description = "The transcript extracted by two models"

[concept.BothExtractions.structure]
pdf_pages = { type = "list", item_type = "concept", item_concept_ref = "native.Page", description = "Pages read as PDF", required = true }
any_pages = { type = "list", item_type = "concept", item_concept_ref = "native.Page", description = "Pages read by any format", required = true }

[pipe.main]
type = "PipeParallel"
description = "Extract the transcript twice"
inputs = { transcript = "Document" }
output = "BothExtractions"
branches = [
    { pipe = "extract_pdf", result = "pdf_pages" },
    { pipe = "extract_any", result = "any_pages" },
]
add_each_output = true
"""
        consumers = _consumers(load_empty_library=load_empty_library, domain="fic_parallel", pipes=pipes)

        assert _summary(consumers["transcript"]) == [("extract_any", "transcript", False), ("extract_pdf", "transcript", False)]

    def test_a_consumer_below_a_condition_is_conditional(self, load_empty_library: Callable[[], str]):
        pipes = """
[pipe.main]
type = "PipeCondition"
description = "Extract the transcript in one mode only"
inputs = { mode = "Text", transcript = "Document" }
output = "Page[]"
expression = "mode"
default_outcome = "extract_any"

[pipe.main.outcomes]
pdf = "extract_pdf"
"""
        consumers = _consumers(load_empty_library=load_empty_library, domain="fic_condition", pipes=pipes)

        assert _summary(consumers["transcript"]) == [("extract_any", "transcript", True), ("extract_pdf", "transcript", True)]

    def test_a_liftable_step_is_conditional(self, load_empty_library: Callable[[], str]):
        pipes = """
[pipe.main]
type = "PipeSequence"
description = "Extract the transcript when there is one"
inputs = { transcript = "Document?" }
output = "Page[]"
steps = [{ pipe = "extract_pdf", result = "pages" }]
"""
        consumers = _consumers(load_empty_library=load_empty_library, domain="fic_liftable", pipes=pipes)

        assert _summary(consumers["transcript"]) == [("extract_pdf", "transcript", True)]

    def test_a_nested_sequence_is_followed(self, load_empty_library: Callable[[], str]):
        pipes = """
[pipe.main]
type = "PipeSequence"
description = "Delegate to an inner sequence"
inputs = { transcript = "Document" }
output = "Page[]"
steps = [{ pipe = "inner", result = "pages" }]

[pipe.inner]
type = "PipeSequence"
description = "Extract the transcript"
inputs = { transcript = "Document" }
output = "Page[]"
steps = [{ pipe = "extract_pdf", result = "inner_pages" }]
"""
        consumers = _consumers(load_empty_library=load_empty_library, domain="fic_nested", pipes=pipes)

        assert _summary(consumers["transcript"]) == [("extract_pdf", "transcript", False)]

    def test_pipe_func_and_pipe_compose_are_opaque(self, load_empty_library: Callable[[], str]):
        pipes = """
[pipe.main]
type = "PipeSequence"
description = "Hand the transcript to opaque pipes only"
inputs = { transcript = "Document" }
output = "Text"
steps = [
    { pipe = "replace_transcript", result = "other_transcript" },
    { pipe = "compose_note", result = "note" },
]

[pipe.replace_transcript]
type = "PipeFunc"
description = "Replace the transcript with another document"
inputs = { transcript = "Document" }
output = "Document"
function_name = "tests.integration.pipelex.pipeline.test_file_input_consumers.file_consumers_replace_transcript"

[pipe.compose_note]
type = "PipeCompose"
description = "Compose a note about the transcript"
inputs = { transcript = "Document" }
output = "Text"
template = "A note about $transcript"
"""
        consumers = _consumers(load_empty_library=load_empty_library, domain="fic_opaque", pipes=pipes)

        assert consumers.get("transcript", []) == []

    def test_a_pipe_structure_reading_a_spreadsheet_consumes_it_with_its_reader(self, load_empty_library: Callable[[], str]):
        """A PipeStructure whose input is a Document reads it with no model; one whose input is Text consumes no file."""
        pipes = """
[concept.BudgetLine]
description = "One line of a budget"
[concept.BudgetLine.structure]
item = { type = "text", required = true, description = "What is bought" }

[pipe.main]
type = "PipeSequence"
description = "Read the budget"
inputs = { budget = "Document" }
output = "BudgetLine[]"
steps = [{ pipe = "read_budget", result = "lines" }]

[pipe.read_budget]
type = "PipeStructure"
description = "Read the budget's lines"
inputs = { budget = "Document" }
output = "BudgetLine[]"
"""
        consumers = _consumers(load_empty_library=load_empty_library, domain="fic_table", pipes=pipes)

        (consumer,) = consumers["budget"]
        assert consumer.pipe_code == "read_budget"
        assert consumer.kind is FileConsumerKind.TABLE_READ
        assert consumer.model == "table_reader"
        assert consumer.readable_formats == frozenset({"xlsx", "csv"})
        assert consumer.is_conditional is False

    def test_an_unresolved_pipe_is_opaque(self, load_empty_library: Callable[[], str], mocker: MockerFixture):
        """A cross-package reference whose package is not loaded resolves to nothing, and the walk never guesses past it."""
        pipes = """
[pipe.main]
type = "PipeSequence"
description = "Extract the transcript"
inputs = { transcript = "Document" }
output = "Page[]"
steps = [{ pipe = "extract_pdf", result = "pages" }]
"""
        mthds_content = _bundle(domain="fic_unresolved", pipes=pipes)
        library_id = load_empty_library()
        get_library_manager().load_from_blueprints(
            library_id=library_id, blueprints=[MthdsParser.make_pipelex_bundle_blueprint(mthds_content=mthds_content)]
        )
        entry_pipe = get_required_pipe(pipe_code="fic_unresolved.main")
        mocker.patch.object(file_input_consumers_module, "get_optional_pipe", return_value=None)

        assert collect_file_input_consumers(entry_pipe) == {}

    def test_a_pipe_llm_consumes_the_documents_its_prompt_references(self, load_empty_library: Callable[[], str]):
        """An item reference reached through a batch, and a list reference: the prompt names each by its variable path."""
        pipes = """
[pipe.main]
type = "PipeSequence"
description = "Summarize every transcript, then compare them all"
inputs = { transcripts = "Document[]" }
output = "Text"
steps = [
    { pipe = "summarize_transcript", batch_over = "transcripts", batch_as = "transcript", result = "summaries" },
    { pipe = "compare_transcripts", result = "comparison" },
]

[pipe.summarize_transcript]
type = "PipeLLM"
description = "Summarize one transcript"
inputs = { transcript = "Document" }
output = "Text"
prompt = "Summarize this transcript: $transcript"

[pipe.compare_transcripts]
type = "PipeLLM"
description = "Compare the transcripts"
inputs = { transcripts = "Document[]", summaries = "Text[]" }
output = "Text"
prompt = "Compare these transcripts: $transcripts, given their summaries: $summaries"
"""
        consumers = _consumers(load_empty_library=load_empty_library, domain="fic_llm", pipes=pipes)

        assert _summary(consumers["transcripts"]) == [("compare_transcripts", "transcripts", False), ("summarize_transcript", "transcripts[]", False)]
        expected_formats: set[str] = set()
        for llm_setting in (resolve_llm_setting_for_text(), resolve_llm_setting_for_object()):
            for model_spec in resolve_model_specs(model_reference=llm_setting.model, model_type=ModelType.LLM):
                expected_formats |= model_spec.supported_document_types
        for consumer in consumers["transcripts"]:
            assert consumer.kind == FileConsumerKind.LLM_DOCUMENT
            assert consumer.readable_formats == frozenset(expected_formats)
            assert consumer.covers(file_input_path=("transcripts", 1))
            assert not consumer.covers(file_input_path=("notes", 1))

    def test_a_document_printed_in_a_loop_is_a_conditional_consumer(self, load_empty_library: Callable[[], str]):
        """The loop decides, once it runs, which items it prints, so a format no model reads is no reason to refuse the run at setup."""
        pipes = """
[concept.Claim]
description = "A claim"
[concept.Claim.structure]
form = { type = "concept", concept_ref = "native.Document", description = "The form" }
annexes = { type = "list", item_type = "concept", item_concept_ref = "native.Document", description = "The annexes" }

[pipe.main]
type = "PipeLLM"
description = "Read every claim"
inputs = { claims = "Claim[]" }
output = "Text"
prompt = "{% for claim in claims %}{{ claim.form }}{% for annex in claim.annexes %}{{ annex }}{% endfor %}{% endfor %}"
"""
        consumers = _consumers(load_empty_library=load_empty_library, domain="fic_loop", pipes=pipes)

        assert _summary(consumers["claims"]) == [("main", "claims[].annexes[]", True), ("main", "claims[].form", True)]
        assert any(consumer.covers(file_input_path=("claims", 1, "form")) for consumer in consumers["claims"])
        assert any(consumer.covers(file_input_path=("claims", 0, "annexes", 2)) for consumer in consumers["claims"])

    def test_a_pipe_judge_consumes_the_documents_its_prompt_references(self, load_empty_library: Callable[[], str], mocker: MockerFixture):
        """The prompt presents the documents it references by variable path, a single document and a list alike, as a PipeLLM's does."""
        model_deck = get_model_deck()
        judgment_model = model_deck.judgment_aliases["default-judgment"]
        judgment_specs = model_deck.inference_models.root[ModelType.JUDGMENT]
        booted_spec = judgment_specs[judgment_model]
        mocker.patch.dict(judgment_specs, {judgment_model: booted_spec.model_copy(update={"inputs": ["text", "images", "pdf"]})})
        pipes = """
[pipe.main]
type = "PipeJudge"
description = "Judge whether a claim is complete"
inputs = { form = "Document", scans = "Document[]", note = "Text", photo = "Image" }
output = "YesNo"
model = "@default-judgment"
prompt = "The signed claim form: $form, the scans attached to it: $scans, and a photo of the damage: $photo"
question = "Is this claim complete, given $note?"
"""
        consumers = _consumers(load_empty_library=load_empty_library, domain="fic_judge", pipes=pipes)

        assert set(consumers) == {"form", "scans"}
        assert _summary(consumers["form"]) == [("main", "form", False)]
        assert _summary(consumers["scans"]) == [("main", "scans", False)]
        for consumer in (*consumers["form"], *consumers["scans"]):
            assert consumer.kind == FileConsumerKind.JUDGMENT_DOCUMENT
            assert consumer.pipe_ref == "fic_judge.main"
            assert consumer.model == judgment_model
            assert consumer.readable_formats == frozenset({"pdf"})
        assert consumers["scans"][0].covers(file_input_path=("scans", 0))
        assert not consumers["scans"][0].covers(file_input_path=("form",))

    def test_a_prompt_whose_model_reads_no_documents_consumes_nothing(self, load_empty_library: Callable[[], str], mocker: MockerFixture):
        """A model reading no documents at all is the method author's choice, so there is no caller's format to refuse."""
        llm_specs = get_model_deck().inference_models.root[ModelType.LLM]
        booted_spec = llm_specs[TEXT_ONLY_LLM]
        mocker.patch.dict(llm_specs, {TEXT_ONLY_LLM: booted_spec.model_copy(update={"inputs": ["text"]})})
        pipes = f"""
[pipe.main]
type = "PipeLLM"
description = "Summarize a transcript with a model reading text only"
inputs = {{ transcript = "Document" }}
output = "Text"
model = "{TEXT_ONLY_LLM}"
prompt = "Summarize this transcript: $transcript"
"""
        consumers = _consumers(load_empty_library=load_empty_library, domain="fic_text_only", pipes=pipes)

        assert not any(consumers.values())

    def test_a_document_the_prompt_reads_from_no_entry_input_is_not_followed(self, load_empty_library: Callable[[], str]):
        """A prompt's document that an earlier step produced is no file the caller sends."""
        pipes = """
[pipe.main]
type = "PipeSequence"
description = "Make a new document from the transcript, then summarize the new one"
inputs = { transcript = "Document" }
output = "Text"
steps = [
    { pipe = "replace_transcript", result = "fresh_document" },
    { pipe = "summarize_fresh_document", result = "summary" },
]

[pipe.replace_transcript]
type = "PipeFunc"
description = "Make a new document from the transcript"
inputs = { transcript = "Document" }
output = "Document"
function_name = "tests.integration.pipelex.pipeline.test_file_input_consumers.file_consumers_replace_transcript"

[pipe.summarize_fresh_document]
type = "PipeLLM"
description = "Summarize the new document"
inputs = { fresh_document = "Document" }
output = "Text"
prompt = "Summarize this document: $fresh_document"
"""
        consumers = _consumers(load_empty_library=load_empty_library, domain="fic_untracked", pipes=pipes)

        assert not any(consumers.values())

    def test_a_waterfall_reads_a_format_when_any_member_reads_it(self, load_empty_library: Callable[[], str], mocker: MockerFixture):
        mocker.patch.dict(get_model_deck().extract_waterfalls, {"fic-mixed-extractors": [PDF_ONLY_MODEL, DOCLING_MODEL]})
        pipes = """
[pipe.main]
type = "PipeExtract"
description = "Extract the transcript with a waterfall"
inputs = { transcript = "Document" }
output = "Page[]"
model = "~fic-mixed-extractors"
"""
        consumers = _consumers(load_empty_library=load_empty_library, domain="fic_waterfall", pipes=pipes)

        (consumer,) = consumers["transcript"]
        # Its members are different models, so the consumer names the waterfall as the pipe writes it, sigil included.
        assert consumer.model == "~fic-mixed-extractors"
        assert consumer.readable_formats == DOCLING_FORMATS


def _shared_levels_pipes(*, depth: int) -> str:
    """A chain of sequences in which each level calls the next level twice, the last level extracting the transcript."""
    level_pipes: list[str] = []
    for level_index in range(depth):
        next_pipe = "extract_pdf" if level_index == depth - 1 else f"level_{level_index + 1}"
        pipe_code = "main" if level_index == 0 else f"level_{level_index}"
        level_pipes.append(f"""
[pipe.{pipe_code}]
type = "PipeSequence"
description = "Call the next level twice"
inputs = {{ transcript = "Document" }}
output = "Page[]"
steps = [{{ pipe = "{next_pipe}", result = "first_pages" }}, {{ pipe = "{next_pipe}", result = "pages" }}]
""")
    return "".join(level_pipes)


class TestFileInputConsumersSharedSteps:
    def test_a_step_called_from_several_places_is_one_consumer(self, load_empty_library: Callable[[], str], mocker: MockerFixture):
        """Each level calls the next twice: the walk visits each level once and finds the extractor once."""
        visit_spy = mocker.spy(file_input_consumers_module, "_visit_pipe")
        consumers = _consumers(load_empty_library=load_empty_library, domain="fic_shared_levels", pipes=_shared_levels_pipes(depth=12))

        (consumer,) = consumers["transcript"]
        assert consumer.pipe_code == "extract_pdf"
        assert consumer.consumed_path == ("transcript",)
        # The twelve sequences and the extractor, each once.
        assert visit_spy.call_count == 13

    def test_a_walk_past_its_budget_refuses_the_method(self, load_empty_library: Callable[[], str], mocker: MockerFixture):
        method_limits = get_config().interpreter.method_limits
        mocker.patch.object(method_limits, "max_file_input_walk_visits", 5)

        with pytest.raises(FileInputWalkBudgetError) as exc_info:
            _consumers(load_empty_library=load_empty_library, domain="fic_walk_budget", pipes=_shared_levels_pipes(depth=12))

        assert exc_info.value.budget == 5
        assert exc_info.value.pipe_ref == "fic_walk_budget.main"

    def test_a_step_repeated_in_a_sequence_is_looked_at_once_while_what_it_reads_stays_the_same(
        self, load_empty_library: Callable[[], str], mocker: MockerFixture
    ):
        """The same step twenty times over the transcript, then again once the transcript stands for the annex."""
        visit_spy = mocker.spy(file_input_consumers_module, "_visit_sub_pipe")
        extract_steps = ",\n    ".join(['{ pipe = "extract_pdf", result = "pages" }'] * 20)
        pipes = f"""
[pipe.main]
type = "PipeSequence"
description = "Extract the transcript many times, then the annex"
inputs = {{ transcript = "Document", annex = "Document" }}
output = "Page[]"
steps = [
    {extract_steps},
    {{ from = "annex", result = "transcript" }},
    {extract_steps}
]
"""
        consumers = _consumers(load_empty_library=load_empty_library, domain="fic_repeated_step", pipes=pipes)

        assert _summary(consumers["transcript"]) == [("extract_pdf", "transcript", False)]
        assert _summary(consumers["annex"]) == [("extract_pdf", "annex", False)]
        assert visit_spy.call_count == 2

    def test_a_branch_that_overwrites_an_input_leaves_the_other_branches_reading_the_file(self, load_empty_library: Callable[[], str]):
        """The step both branches call reads the file only in the branch that has not overwritten it."""
        pipes = """
[pipe.main]
type = "PipeParallel"
description = "Extract the transcript, and the annex beside what replaces the transcript"
inputs = { transcript = "Document", annex = "Document" }
output = "Composite"
branches = [
    { pipe = "extract_replacement", result = "replacement_pages" },
    { pipe = "extract_pdf", result = "transcript_pages" }
]

[pipe.extract_replacement]
type = "PipeSequence"
description = "Extract the annex, replace the transcript, then extract it"
inputs = { transcript = "Document", annex = "Document" }
output = "Page[]"
steps = [
    { pipe = "extract_annex", result = "annex_pages" },
    { pipe = "replace_transcript", result = "transcript" },
    { pipe = "extract_pdf", result = "pages" }
]

[pipe.extract_annex]
type = "PipeExtract"
description = "Extract the annex"
inputs = { annex = "Document" }
output = "Page[]"
model = "@default-text-from-pdf"

[pipe.replace_transcript]
type = "PipeFunc"
description = "Replace the transcript with another document"
inputs = { transcript = "Document" }
output = "Document"
function_name = "tests.integration.pipelex.pipeline.test_file_input_consumers.file_consumers_replace_transcript"
"""
        consumers = _consumers(load_empty_library=load_empty_library, domain="fic_overwriting_branch", pipes=pipes)

        assert _summary(consumers["transcript"]) == [("extract_pdf", "transcript", False)]
        assert _summary(consumers["annex"]) == [("extract_annex", "annex", False)]

    def test_the_steps_a_run_may_skip_are_worked_out_once_for_a_shared_sequence(self, load_empty_library: Callable[[], str], mocker: MockerFixture):
        """A sequence run over several lists is visited for each of them, its analysis made once."""
        nb_lists = 6
        inputs = ", ".join(f'transcripts_{index} = "Document[]"' for index in range(nb_lists))
        steps = ",\n    ".join(
            f'{{ pipe = "read_one", batch_over = "transcripts_{index}", batch_as = "transcript", result = "texts" }}' for index in range(nb_lists)
        )
        pipes = f"""
[pipe.main]
type = "PipeSequence"
description = "Read every transcript of every list"
inputs = {{ {inputs} }}
output = "Text[]"
steps = [
    {steps}
]

[pipe.read_one]
type = "PipeSequence"
description = "Read one transcript"
inputs = {{ transcript = "Document" }}
output = "Text"
steps = [{{ pipe = "extract_pdf", result = "pages" }}, {{ pipe = "tell", result = "text" }}]

[pipe.tell]
type = "PipeCompose"
description = "Tell the pages"
inputs = {{ pages = "Page[]" }}
output = "Text"
template = "$pages"
"""
        library_id = load_empty_library()
        blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=_bundle(domain="fic_shared_sequence", pipes=pipes))
        get_library_manager().load_from_blueprints(library_id=library_id, blueprints=[blueprint])
        taint_spy = mocker.spy(PipeSequence, "analyze_taint")

        consumers = collect_file_input_consumers(get_required_pipe(pipe_code="fic_shared_sequence.main"))

        assert {slot_name: _summary(found) for slot_name, found in consumers.items()} == {
            f"transcripts_{index}": [("extract_pdf", f"transcripts_{index}[]", False)] for index in range(nb_lists)
        }
        assert taint_spy.call_count == 2

    def test_the_steps_looked_at_count_in_the_budget_of_the_walk(self, load_empty_library: Callable[[], str], mocker: MockerFixture):
        """A long sequence naming one pipe makes few visits, and the walk still goes through each of its steps."""
        steps = ",\n    ".join(['{ pipe = "extract_pdf", result = "pages" }'] * 60)
        pipes = f"""
[pipe.main]
type = "PipeSequence"
description = "Extract the transcript many times"
inputs = {{ transcript = "Document" }}
output = "Page[]"
steps = [
    {steps}
]
"""
        mocker.patch.object(get_config().interpreter.method_limits, "max_file_input_walk_visits", 5)
        consumers = _consumers(load_empty_library=load_empty_library, domain="fic_long_sequence", pipes=pipes)
        assert _summary(consumers["transcript"]) == [("extract_pdf", "transcript", False)]

        mocker.patch.object(file_input_consumers_module, "_LOOKUPS_PER_VISIT", 10)
        with pytest.raises(FileInputWalkBudgetError):
            _consumers(load_empty_library=load_empty_library, domain="fic_long_sequence", pipes=pipes)
