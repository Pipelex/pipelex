from collections.abc import Awaitable, Callable, Coroutine
from functools import wraps
from typing import Any, ParamSpec, Protocol, TypeVar

from pipelex.cogt.content_generation.assignment_models import (
    AudioConversionAssignment,
    JudgmentAssignment,
    SearchAssignment,
    SpeechGenAssignment,
    TranscriptionAssignment,
)
from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.cogt.content_generation.exceptions import AudioGeneratorMisconfiguredError, FileHeadReaderMisconfiguredError
from pipelex.cogt.doc_gen.doc_gen_setting import DocGenSetting
from pipelex.cogt.doc_gen.document_composition import DocumentComposition
from pipelex.cogt.extract.extract_input import ExtractInput
from pipelex.cogt.extract.extract_job_components import ExtractJobConfig, ExtractJobParams
from pipelex.cogt.img_gen.img_gen_job_components import ImgGenJobConfig, ImgGenJobParams
from pipelex.cogt.img_gen.img_gen_prompt import ImgGenPrompt
from pipelex.cogt.judgment.judgment_models import JudgmentOutcome
from pipelex.cogt.llm.llm_generation import LLMObjectGeneration, LLMObjectListGeneration, LLMTextGeneration
from pipelex.cogt.llm.llm_setting import LLMSetting
from pipelex.cogt.llm.unrendered_llm_prompt import UnrenderedLLMPrompt
from pipelex.core.pipes.inputs.input_contract_check import InputContractCheck, InputContractVerdict
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.page_content import PageContent
from pipelex.core.stuffs.search_result_content import SearchResultContent
from pipelex.core.stuffs.transcript_content import TranscriptContent
from pipelex.system.job_metadata import JobMetadata
from pipelex.tools.audio_conversion.exceptions import AudioConverterMisconfiguredError
from pipelex.tools.audio_conversion.readable_audio import ReadableAudio
from pipelex.tools.document_conversion.exceptions import DocumentConverterMisconfiguredError
from pipelex.tools.document_conversion.readable_pdf import ReadablePdf
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.tools.tabular.exceptions import TableReaderMisconfiguredError
from pipelex.tools.tabular.table_records import TableRecords
from pipelex.tools.tabular.table_selector import TableSelector
from pipelex.tools.templating.templating_style import TemplatingStyle
from pipelex.tools.typing.pydantic_utils import BaseModelTypeVar
from pipelex.tools.uri.file_heads import FileHead
from pipelex.tools.uri.uri_read_scope import UriReference

F = TypeVar("F", bound=Callable[..., Awaitable[Any]])
P = ParamSpec("P")
R = TypeVar("R")


def update_job_metadata(func: Callable[P, Coroutine[Any, Any, R]]) -> Callable[P, Coroutine[Any, Any, R]]:
    @wraps(func)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        # Attempt to get job_metadata from kwargs or from args
        job_metadata = kwargs.get("job_metadata")
        if job_metadata is None:
            msg = "job_metadata argument is required for this decorated function."
            raise RuntimeError(msg)

        if not isinstance(job_metadata, JobMetadata):
            msg = "The job_metadata argument must be of type JobMetadata."
            raise TypeError(msg)

        job_metadata.content_generation_job_id = func.__name__

        return await func(*args, **kwargs)

    return wrapper


class ContentGeneratorProtocol(Protocol):
    """Content-generation seam between operators and the cogt leaves.

    Every leaf-dispatching method takes ``cogt_run_params`` (the cogt slice of the run params,
    sliced off ``PipeRunParams`` by the operator). Implementations stamp it onto the assignment
    they build, so the leaf sees the same ``run_mode`` on any backend — inline or inside a
    Temporal activity. The two search methods take a pre-built assignment instead; the operator
    stamps ``cogt_run_params`` at assignment construction.

    **The LLM entry points render their prompt.** ``make_llm_text``, ``make_object`` and ``make_object_list`` take an
    :class:`~pipelex.cogt.llm.unrendered_llm_prompt.UnrenderedLLMPrompt`: the templates, the working memory they read
    with its stored values still references, and the files the operator registered. The implementation loads every
    stored value that memory holds under the run's read scope (``job_metadata.run_metadata.read_scope``), renders the
    prompt with :func:`~pipelex.kernel.llm_prompt_content.render_llm_prompt`, generates, and returns the rendered prompt
    beside what it generated, since the operator records it in the trace. On a host runtime this is where the activity
    boundary falls: workflow code reads no storage, so a stored text is read only inside the activity.

    **The leaves that produce a text store it past the inline threshold.** ``make_llm_text`` returns its text as a
    content, stored under ``{storage_scope}/generated/`` and carried as its reference when it is past
    ``[runtime.storage] inline_text_max_bytes``, and a `MarkdownContent` when ``output_mime_type`` is ``text/markdown``;
    ``make_extract_pages`` stores each page's text the same way. A dry run stores nothing
    (:mod:`pipelex.core.stuffs.stored_value_storer`).
    """

    def make_llm_text(
        self,
        *,
        job_metadata: JobMetadata,
        cogt_run_params: CogtRunParams,
        llm_setting_main: LLMSetting,
        unrendered_prompt: UnrenderedLLMPrompt,
        output_mime_type: str,
    ) -> Coroutine[Any, Any, LLMTextGeneration]: ...

    def make_object(
        self,
        *,
        job_metadata: JobMetadata,
        cogt_run_params: CogtRunParams,
        object_class: type[BaseModelTypeVar],
        llm_setting_for_object: LLMSetting,
        unrendered_prompt: UnrenderedLLMPrompt,
    ) -> Coroutine[Any, Any, LLMObjectGeneration[BaseModelTypeVar]]: ...

    def make_object_list(
        self,
        *,
        job_metadata: JobMetadata,
        cogt_run_params: CogtRunParams,
        object_class: type[BaseModelTypeVar],
        llm_setting_for_object_list: LLMSetting,
        unrendered_prompt: UnrenderedLLMPrompt,
        nb_items: int | None = None,
    ) -> Coroutine[Any, Any, LLMObjectListGeneration[BaseModelTypeVar]]: ...

    def make_single_image(
        self,
        *,
        job_metadata: JobMetadata,
        cogt_run_params: CogtRunParams,
        img_gen_handle: str,
        img_gen_prompt: ImgGenPrompt,
        img_gen_job_params: ImgGenJobParams | None = None,
        img_gen_job_config: ImgGenJobConfig | None = None,
    ) -> Coroutine[Any, Any, ImageContent]: ...

    def make_image_list(
        self,
        *,
        job_metadata: JobMetadata,
        cogt_run_params: CogtRunParams,
        img_gen_handle: str,
        img_gen_prompt: ImgGenPrompt,
        nb_images: int,
        img_gen_job_params: ImgGenJobParams | None = None,
        img_gen_job_config: ImgGenJobConfig | None = None,
    ) -> Coroutine[Any, Any, list[ImageContent]]: ...

    def make_templated_text(
        self,
        *,
        job_metadata: JobMetadata,
        cogt_run_params: CogtRunParams,
        context: dict[str, Any],
        template: str,
        templating_style: TemplatingStyle | None = None,
        template_category: TemplateCategory | None = None,
    ) -> Coroutine[Any, Any, str]: ...

    def load_stored_texts(
        self,
        *,
        job_metadata: JobMetadata,
        cogt_run_params: CogtRunParams,
        uri_references: list[UriReference],
    ) -> Coroutine[Any, Any, list[str]]:
        """Read the texts stored at the given URLs, under the run's read scope, for workflow code that must read them.

        A leaf operation, since it reads storage: workflow code that needs a stored value synchronously, a
        `PipeCondition` expression reading a stored text, hands the URLs here and keeps the texts the leaf returns on
        the contents (`accept_loaded_text`). The texts then enter the workflow's history, which is acceptable for the
        rare value it is. Each URL is authorized against ``job_metadata.run_metadata.read_scope`` before it is read, and
        a refusal names its reference's position.

        Returns:
            The texts, decoded as UTF-8, in the order of the references.
        """
        ...

    def read_file_heads(
        self,
        *,
        job_metadata: JobMetadata,  # ruff: ignore[unused-method-argument] - the default refuses whatever it is given
        cogt_run_params: CogtRunParams,  # ruff: ignore[unused-method-argument]
        uri_references: list[UriReference],  # ruff: ignore[unused-method-argument]
    ) -> Coroutine[Any, Any, list[FileHead | None]]:
        """Read the first bytes of the stored, local and http(s) files at the given URLs, under the run's read scope.

        A leaf operation, since it reads storage, the filesystem and the network: a step checking the files it produced
        against its output's `file_formats` (`pipelex.pipe_operators.produced_file_formats`), or the files a nested step
        receives against its slots' (`PipeReadingStoredInputs`), which on a host runtime runs in workflow code, hands the
        URLs here. Every URL is authorized against ``job_metadata.run_metadata.read_scope`` before any is read, a refusal
        being the method's (``security.method_url_refused``), and each head comes back with the media type its read
        reports: a stored object's recorded type, or an http(s) response's `Content-Type`, read through the runtime's
        guarded fetch, its first bytes only (`pipelex.tools.uri.file_heads`). This body is what a content generator gets
        that does not implement it, a host runtime's included until it does: the step asked for a read its orchestrator
        cannot run, a fault of the deployment, whose orchestrator plugin predates the leaf.

        Returns:
            The head of each reference, in their order, `None` for a data URL, whose bytes the step decodes itself.

        Raises:
            FileHeadReaderMisconfiguredError: This content generator does not read file heads.
        """
        msg = (
            f"The content generator '{type(self).__name__}' cannot read the first bytes of a file, which a step judging file formats asked for: "
            "update the plugin providing the orchestrator, or run on an orchestrator whose content generator reads file heads."
        )
        raise FileHeadReaderMisconfiguredError(msg)

    def check_input_contracts(
        self,
        *,
        job_metadata: JobMetadata,
        cogt_run_params: CogtRunParams,
        input_contract_check: InputContractCheck,
    ) -> Coroutine[Any, Any, InputContractVerdict]:
        """Read the stored texts the entry pipe's input check needs, then check every value against its slot's contract.

        A leaf operation, since the check's pattern searches share budgets measured in wall time, which workflow code
        must not depend on: the entry pipe's input gate hands its constrained values here and raises the refusal the
        verdict names. The texts are read as ``load_stored_texts`` reads them, under the run's read scope, and come back
        with the verdict, so the gate keeps them on its contents, as ``load_stored_texts`` leaves them. The
        pattern searches of every slot share the run's inputs' budget, ``max_run_input_pattern_search_seconds``.

        Returns:
            The texts, in the order of the check's ``uri_references``, and the first value breaking its slot's contract.
        """
        ...

    def make_render_page_views(
        self,
        *,
        job_metadata: JobMetadata,
        cogt_run_params: CogtRunParams,
        extract_input: ExtractInput,
        extract_handle: str,
        extract_job_params: ExtractJobParams | None = None,
        extract_job_config: ExtractJobConfig | None = None,
    ) -> Coroutine[Any, Any, list[ImageContent]]: ...

    def make_rendered_document(
        self,
        *,
        job_metadata: JobMetadata,
        cogt_run_params: CogtRunParams,
        composition: DocumentComposition,
        doc_gen_setting: DocGenSetting,
    ) -> Coroutine[Any, Any, DocumentContent]:
        """Print a `PipeDocGen` step's composed document on the engine `doc_gen_setting` names and store it: the step's print stage."""
        ...

    def make_readable_pdf(
        self,
        *,
        job_metadata: JobMetadata,  # ruff: ignore[unused-method-argument] - the default refuses whatever it is given
        cogt_run_params: CogtRunParams,  # ruff: ignore[unused-method-argument]
        source_uri: str,  # ruff: ignore[unused-method-argument]
        format_key: str,  # ruff: ignore[unused-method-argument]
        input_name: str | None,  # ruff: ignore[unused-method-argument]
    ) -> Coroutine[Any, Any, ReadablePdf]:
        """The PDF a step reads in place of an Office file: the one kept beside it, or one converted and kept.

        A leaf operation, since it reads and writes storage and calls the converter: a host runtime's content generator
        dispatches it as it dispatches every other leaf. This body is what a content generator gets that does not
        implement it, a host runtime's included until it does: the step asked for a conversion its orchestrator cannot
        run, a fault of the deployment, which configured a converter its orchestrator cannot reach.

        Raises:
            DocumentConverterMisconfiguredError: This content generator does not convert documents.
        """
        msg = (
            f"The content generator '{type(self).__name__}' cannot convert Office files to PDF, and a document converter is configured: "
            "unset [runtime.document_conversion] backend, or run on an orchestrator whose content generator converts."
        )
        raise DocumentConverterMisconfiguredError(msg)

    def read_table(
        self,
        *,
        job_metadata: JobMetadata,  # ruff: ignore[unused-method-argument] - the default refuses whatever it is given
        cogt_run_params: CogtRunParams,  # ruff: ignore[unused-method-argument]
        source_uri: str,  # ruff: ignore[unused-method-argument]
        mime_type: str | None,  # ruff: ignore[unused-method-argument]
        file_name: str | None,  # ruff: ignore[unused-method-argument]
        input_name: str | None,  # ruff: ignore[unused-method-argument]
        field_names: list[str],  # ruff: ignore[unused-method-argument]
        row_field: str | None,  # ruff: ignore[unused-method-argument]
        table_selector: TableSelector,  # ruff: ignore[unused-method-argument]
    ) -> Coroutine[Any, Any, TableRecords]:
        """The records a `PipeStructure` step reads from one table of a spreadsheet `Document`, as plain data.

        A leaf operation, since it reads storage: a host runtime's content generator dispatches it as it dispatches every
        other leaf, and returns the records, never the file's bytes. ``mime_type`` and ``file_name`` are the document's
        declarations, which judge its format when its bytes do not; ``field_names`` are the row concept's fields the
        columns match, ``row_field`` the one that receives each row's position, and ``table_selector`` the step's choice
        of the rows of a workbook: an Excel Table or a named range by its name, a range on a sheet, or neither, for the
        workbook's only Table. This body is what a content generator gets that does not implement
        it, a host runtime's included until it does: the step asked for a read its orchestrator cannot run, a fault of
        the deployment, whose orchestrator plugin predates the read.

        Raises:
            TableReaderMisconfiguredError: This content generator does not read tables.
        """
        msg = (
            f"The content generator '{type(self).__name__}' cannot read a table from a document, which a PipeStructure step asked for: "
            "update the plugin providing the orchestrator, or run on an orchestrator whose content generator reads tables."
        )
        raise TableReaderMisconfiguredError(msg)

    def make_extract_pages(
        self,
        *,
        job_metadata: JobMetadata,
        cogt_run_params: CogtRunParams,
        extract_input: ExtractInput,
        extract_handle: str,
        extract_job_params: ExtractJobParams,
        extract_job_config: ExtractJobConfig,
    ) -> Coroutine[Any, Any, list[PageContent]]: ...

    def make_search_sourced_answer(
        self,
        search_assignment: SearchAssignment,
    ) -> Coroutine[Any, Any, SearchResultContent]: ...

    def make_search_structured(
        self,
        *,
        output_structure_class: type[BaseModelTypeVar],
        search_assignment: SearchAssignment,
    ) -> Coroutine[Any, Any, BaseModelTypeVar]: ...

    def make_judgment_answers(
        self,
        judgment_assignment: JudgmentAssignment,
    ) -> Coroutine[Any, Any, dict[str, JudgmentOutcome]]: ...

    def make_transcript(
        self,
        transcription_assignment: TranscriptionAssignment,  # ruff: ignore[unused-method-argument] - the default refuses whatever it is given
    ) -> Coroutine[Any, Any, TranscriptContent]:
        """The transcript of one recording, by a transcription model.

        A leaf operation: a host runtime's content generator dispatches it as it dispatches every other leaf, and returns
        the transcript, a plain native model. This body is what a content generator gets that does not implement it, a
        host runtime's included until it does: the step asked for a transcription its orchestrator cannot run, a fault
        of the deployment, whose orchestrator plugin predates the transcription family.

        Raises:
            AudioGeneratorMisconfiguredError: This content generator does not transcribe.
        """
        msg = (
            f"The content generator '{type(self).__name__}' cannot transcribe a recording, which a step asked for: "
            "update the plugin providing the orchestrator, or run on an orchestrator whose content generator transcribes."
        )
        raise AudioGeneratorMisconfiguredError(msg)

    def make_speech_audio(
        self,
        speech_gen_assignment: SpeechGenAssignment,  # ruff: ignore[unused-method-argument] - the default refuses whatever it is given
    ) -> Coroutine[Any, Any, AudioContent]:
        """The `Audio` of a text spoken by a speech generation model, stored, pointing at the stored file.

        A leaf operation, since it writes storage: a host runtime's content generator dispatches it as it dispatches
        every other leaf, and returns the `Audio`, never its bytes. This body is what a content generator gets that does
        not implement it, a host runtime's included until it does: the step asked for speech its orchestrator cannot
        generate, a fault of the deployment, whose orchestrator plugin predates the speech generation family.

        Raises:
            AudioGeneratorMisconfiguredError: This content generator does not generate speech.
        """
        msg = (
            f"The content generator '{type(self).__name__}' cannot generate speech, which a step asked for: "
            "update the plugin providing the orchestrator, or run on an orchestrator whose content generator speaks."
        )
        raise AudioGeneratorMisconfiguredError(msg)

    def make_readable_audio(
        self,
        conversion_assignment: AudioConversionAssignment,  # ruff: ignore[unused-method-argument] - the default refuses whatever it is given
    ) -> Coroutine[Any, Any, ReadableAudio]:
        """The recording a step reads or delivers in place of the one it has: converted, found kept, or its length measured.

        A leaf operation, since it reads and writes storage and calls the audio converter: a host runtime's content
        generator dispatches it as it dispatches every other leaf, and gets back the recording's URI, never its bytes. This
        body is what a content generator gets that does not implement it, a host runtime's included until it does: the
        step asked for a conversion its orchestrator cannot run, a fault of the deployment, which configured an audio
        converter its orchestrator cannot reach.

        Raises:
            AudioConverterMisconfiguredError: This content generator does not convert audio.
        """
        msg = (
            f"The content generator '{type(self).__name__}' cannot convert or measure a recording, and an audio converter is configured: "
            "unset [runtime.audio_conversion] backend, or run on an orchestrator whose content generator converts audio."
        )
        raise AudioConverterMisconfiguredError(msg)
