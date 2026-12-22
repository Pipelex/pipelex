from typing import Any

from pydantic import BaseModel, Field, field_validator
from typing_extensions import override

from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.cogt.doc_gen.doc_gen_setting import DocGenSetting
from pipelex.cogt.doc_gen.document_composition import DocumentComposition
from pipelex.cogt.document.prompt_document import PromptDocumentUri
from pipelex.cogt.extract.extract_input import ExtractInput
from pipelex.cogt.extract.extract_job_components import ExtractJobConfig, ExtractJobParams
from pipelex.cogt.image.prompt_image import PromptImageUri
from pipelex.cogt.img_gen.img_gen_job_components import ImgGenJobConfig, ImgGenJobParams
from pipelex.cogt.img_gen.img_gen_prompt import ImgGenPrompt
from pipelex.cogt.judgment.judgment_models import JudgmentPrompt, JudgmentQuestion
from pipelex.cogt.judgment.judgment_setting import JudgmentSetting
from pipelex.cogt.llm.llm_job_components import LLMJobParams
from pipelex.cogt.llm.llm_prompt import LLMPrompt
from pipelex.cogt.llm.llm_setting import LLMSetting
from pipelex.cogt.search.search_setting import SearchSetting
from pipelex.cogt.speech_gen.speech_gen_job import SpeechGenJobParams
from pipelex.cogt.speech_gen.speech_gen_models import SpeechOutputFormat
from pipelex.cogt.speech_gen.speech_gen_setting import SpeechGenSetting
from pipelex.cogt.transcription.transcription_job import TranscriptionJobParams
from pipelex.cogt.transcription.transcription_setting import TranscriptionSetting
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.native_content import native_content_of
from pipelex.core.stuffs.stored_value_content import generation_schema
from pipelex.system.job_metadata import JobMetadata
from pipelex.tools.audio_conversion.audio_converter_protocol import AudioTarget
from pipelex.tools.audio_conversion.readable_audio import AudioConversionPurpose
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.tools.tabular.table_selector import TableSelector
from pipelex.tools.templating.templating_style import TemplatingStyle
from pipelex.tools.typing.json_schema_cache import json_schema_of
from pipelex.tools.uri.uri_read_scope import UriReference


class LLMAssignment(BaseModel):
    job_metadata: JobMetadata
    cogt_run_params: CogtRunParams
    llm_setting: LLMSetting
    llm_prompt: LLMPrompt

    @classmethod
    def make_from_prompt(
        cls,
        *,
        job_metadata: JobMetadata,
        cogt_run_params: CogtRunParams,
        llm_setting: LLMSetting,
        llm_prompt: LLMPrompt,
    ) -> "LLMAssignment":
        """Factory method for creating LLMAssignment from existing prompt."""
        return cls(
            job_metadata=job_metadata,
            cogt_run_params=cogt_run_params,
            llm_setting=llm_setting,
            llm_prompt=llm_prompt,
        )

    def clone_with_new_prompt(self, new_prompt: LLMPrompt) -> "LLMAssignment":
        return LLMAssignment(
            job_metadata=self.job_metadata,
            cogt_run_params=self.cogt_run_params,
            llm_setting=self.llm_setting,
            llm_prompt=new_prompt,
        )

    @property
    def desc(self) -> str:
        description = "LLMAssignment:"
        description += f"\n  llm_setting: {self.llm_setting}\n"
        description += f"\n  llm_prompt: {self.llm_prompt}\n"
        return description

    @override
    def __str__(self) -> str:
        return self.desc

    @property
    def llm_handle(self) -> str:
        return self.llm_setting.model

    def referenced_uris(self) -> list[UriReference]:
        """The URLs the leaf reads for this assignment, which it authorizes against the run's read scope."""
        return self.llm_prompt.referenced_uris()

    @property
    def llm_job_params(self) -> LLMJobParams:
        return self.llm_setting.make_llm_job_params()


class ObjectAssignment(BaseModel):
    object_class_name: str
    object_class_schema: dict[str, Any]
    llm_assignment_for_object: LLMAssignment
    # Fixed list size for object-list generation (None = leaf mock falls back to
    # `inference.dry_run.nb_list_items`). Carried on the assignment so the leaf mock
    # preserves fixed-size list lengths on any backend (eng review D11). ge=0: a negative
    # count must fail loud at construction, not silently mock an empty list.
    nb_items: int | None = Field(default=None, ge=0)

    @property
    def cogt_run_params(self) -> CogtRunParams:
        """Delegates to the nested LLM assignment — single copy, no duplication."""
        return self.llm_assignment_for_object.cogt_run_params

    def referenced_uris(self) -> list[UriReference]:
        """The URLs the leaf reads for this assignment: those of the nested LLM assignment."""
        return self.llm_assignment_for_object.referenced_uris()

    @staticmethod
    def make_for_class(
        object_class: type[BaseModel],
        *,
        llm_assignment: LLMAssignment,
        nb_items: int | None = None,
    ) -> "ObjectAssignment":
        # The schema a model generates from, and a leaf with no class in hand rebuilds the class from: a stored-value
        # content's value alone, never its reference (`generation_schema`).
        with generation_schema():
            object_class_schema = json_schema_of(model_class=object_class)
        return ObjectAssignment(
            object_class_name=object_class.__name__,
            object_class_schema=object_class_schema,
            llm_assignment_for_object=llm_assignment,
            nb_items=nb_items,
        )


class ImgGenAssignment(BaseModel):
    job_metadata: JobMetadata
    cogt_run_params: CogtRunParams
    img_gen_handle: str
    img_gen_prompt: ImgGenPrompt
    img_gen_job_params: ImgGenJobParams
    img_gen_job_config: ImgGenJobConfig
    nb_images: int

    def referenced_uris(self) -> list[UriReference]:
        """The URLs the leaf reads for this assignment, which it authorizes against the run's read scope."""
        return self.img_gen_prompt.referenced_uris()


class TemplatingAssignment(BaseModel):
    job_metadata: JobMetadata
    cogt_run_params: CogtRunParams
    context: dict[str, Any]
    template: str
    templating_style: TemplatingStyle | None = None
    category: TemplateCategory

    def referenced_uris(self) -> list[UriReference]:
        """None: rendering a template reads no URL, whatever the context carries."""
        return []


class ExtractAssignment(BaseModel):
    job_metadata: JobMetadata
    cogt_run_params: CogtRunParams
    extract_handle: str
    extract_input: ExtractInput
    extract_job_params: ExtractJobParams
    extract_job_config: ExtractJobConfig

    def referenced_uris(self) -> list[UriReference]:
        """The URLs the leaf reads for this assignment, which it authorizes against the run's read scope."""
        return self.extract_input.referenced_uris()


class RenderPageViewsAssignment(BaseModel):
    """Serializable unit for rendering a document's pages as images.

    ``input_name`` is the input the document came from, as a caller writes it, which a failed fetch of its URL names.
    """

    job_metadata: JobMetadata
    cogt_run_params: CogtRunParams
    document_uri: str
    page_views_dpi: int
    input_name: str | None = None

    def referenced_uris(self) -> list[UriReference]:
        """The URL the leaf reads for this assignment: the document whose pages it renders."""
        return [UriReference(uri=self.document_uri, position="the document to render as page views")]


class DocumentConversionAssignment(BaseModel):
    """Serializable unit for the PDF a step reads in place of an Office file: found kept, or made by a conversion.

    ``format_key`` is the source's format as run setup established it, one the runtime converts; ``input_name`` is the
    document's input path or prompt variable, which a failed conversion names.
    """

    job_metadata: JobMetadata
    cogt_run_params: CogtRunParams
    source_uri: str
    format_key: str
    input_name: str | None = None

    def referenced_uris(self) -> list[UriReference]:
        """The URL the leaf reads for this assignment: the Office file it converts, or whose kept PDF it looks up."""
        return [UriReference(uri=self.source_uri, position="the document to convert to PDF")]


class AudioConversionAssignment(BaseModel):
    """Serializable unit for the recording a step reads or delivers in place of the one it has: converted, or measured.

    ``source_format`` is the recording's format key as the step established it, None when unknown; ``target`` what it
    is converted into, or None when the step only needs its length measured; ``purpose`` whether the conversion feeds
    a model, kept beside its source and reused, or is the speech a step delivers, stored as its output; ``input_name``
    the recording's input, which a refusal names.
    """

    job_metadata: JobMetadata
    cogt_run_params: CogtRunParams
    audio: AudioContent
    source_format: str | None = None
    target: AudioTarget | None = None
    purpose: AudioConversionPurpose = Field(strict=False)
    input_name: str | None = None

    @field_validator("audio", mode="after")
    @classmethod
    def _carry_the_recording_as_its_native_class(cls, audio: AudioContent) -> AudioContent:
        """The recording as a plain `AudioContent`, so a worker that never loaded the method's bundle decodes it."""
        return native_content_of(content=audio, native_class=AudioContent)

    def referenced_uris(self) -> list[UriReference]:
        """The URL the leaf reads for this assignment: the recording it converts or measures."""
        return [UriReference(uri=self.audio.url, position="the recording to convert", input_name=self.input_name)]


class TableReadAssignment(BaseModel):
    """Serializable unit for reading one table of a spreadsheet `Document` into records, a `PipeStructure` step's read.

    ``mime_type`` and ``file_name`` are what the document declares, which judge its format when its bytes do not;
    ``input_name`` is the step's input, which a refusal names. ``field_names`` are the row concept's flat fields, which
    the columns are matched to, ``row_field`` the one that receives each row's position, and ``table_selector`` the
    step's choice of the rows of a workbook: an Excel Table or a named range by its name, a range on a sheet, or neither,
    for the workbook's only Table.
    """

    job_metadata: JobMetadata
    cogt_run_params: CogtRunParams
    source_uri: str
    mime_type: str | None = None
    file_name: str | None = None
    input_name: str | None = None
    field_names: list[str]
    row_field: str | None = None
    table_selector: TableSelector = Field(default_factory=TableSelector)

    def referenced_uris(self) -> list[UriReference]:
        """The URL the leaf reads for this assignment: the spreadsheet it reads the table from."""
        return [UriReference(uri=self.source_uri, position="the spreadsheet to read a table from")]


class RenderDocumentAssignment(BaseModel):
    """Serializable unit for a single document print: the composed document and the engine that prints it.

    ``doc_gen_setting.model`` is the resolved handle of the ``doc_gen`` model, which is also the routing key.
    """

    job_metadata: JobMetadata
    cogt_run_params: CogtRunParams
    composition: DocumentComposition
    doc_gen_setting: DocGenSetting

    def referenced_uris(self) -> list[UriReference]:
        """The URLs the leaf reads for this assignment: the images the composed document names."""
        return self.composition.referenced_uris()


class SearchAssignment(BaseModel):
    """Serializable unit for a single web-search leaf call.

    Carries everything the framework-agnostic ``search_generate`` core needs to rebuild the
    ``SearchJob`` on the other side of the Temporal boundary: the rendered ``query``, the fully
    resolved ``search_setting`` (its ``model`` is the resolved provider handle, also the routing
    key), and the per-call domain/date overrides. Mirrors ``LLMAssignment`` for the LLM leaf.
    """

    job_metadata: JobMetadata
    cogt_run_params: CogtRunParams
    query: str
    search_setting: SearchSetting
    include_domains: list[str] | None = None
    exclude_domains: list[str] | None = None
    from_date: str | None = None
    to_date: str | None = None

    @property
    def search_handle(self) -> str:
        return self.search_setting.model

    def referenced_uris(self) -> list[UriReference]:
        """None: a web search reads no URL a value carries; the provider fetches what it finds."""
        return []


class SearchObjectAssignment(BaseModel):
    """Structured-search counterpart of ``ObjectAssignment``.

    Ships the output structure's JSON schema (not the live class) across the boundary so the
    activity can reconstruct a throwaway class via ``SchemaToModelFactory`` for the provider call.
    The submitter re-validates the returned dict against the original class.
    """

    output_class_name: str
    output_class_schema: dict[str, Any]
    search_assignment: SearchAssignment

    @property
    def cogt_run_params(self) -> CogtRunParams:
        """Delegates to the nested search assignment — single copy, no duplication."""
        return self.search_assignment.cogt_run_params

    def referenced_uris(self) -> list[UriReference]:
        """The URLs the leaf reads for this assignment: those of the nested search assignment, which are none."""
        return self.search_assignment.referenced_uris()

    @staticmethod
    def make_for_class(
        output_class: type[BaseModel],
        *,
        search_assignment: SearchAssignment,
    ) -> "SearchObjectAssignment":
        with generation_schema():
            output_class_schema = json_schema_of(model_class=output_class)
        return SearchObjectAssignment(
            output_class_name=output_class.__name__,
            output_class_schema=output_class_schema,
            search_assignment=search_assignment,
        )


class JudgmentAssignment(BaseModel):
    """Serializable unit for a single judgment leaf call.

    Carries everything the framework-agnostic ``judgment_generate`` core needs to rebuild the
    ``JudgmentJob`` on the other side of a distributed boundary: the prompt the questions are asked
    over, with the images and documents it presents, the questions themselves, and the fully resolved
    ``judgment_setting`` (its ``model`` is the resolved provider handle, also the routing key). Mirrors
    ``SearchAssignment`` for the search leaf.

    Unlike the structured-search leaf, there is no schema to ship and no dynamic class to rebuild:
    a judgment's outcomes are plain models of this package's own, so they cross a boundary as they are.
    """

    job_metadata: JobMetadata
    cogt_run_params: CogtRunParams
    prompt: JudgmentPrompt
    questions: dict[str, JudgmentQuestion] = Field(min_length=1)
    judgment_setting: JudgmentSetting

    @property
    def judgment_handle(self) -> str:
        return self.judgment_setting.model

    def referenced_uris(self) -> list[UriReference]:
        """The URLs the leaf reads for this assignment: the prompt's files given by URI, never a URL its text carries."""
        uri_references = [
            UriReference(uri=image.uri, position=f"image {index} of the prompt")
            for index, image in enumerate(self.prompt.images, start=1)
            if isinstance(image, PromptImageUri)
        ]
        uri_references.extend(
            UriReference(uri=document.uri, position=f"document {index} of the prompt")
            for index, document in enumerate(self.prompt.documents, start=1)
            if isinstance(document, PromptDocumentUri)
        )
        return uri_references


class TranscriptionAssignment(BaseModel):
    """Serializable unit for a single transcription leaf call.

    Carries everything the framework-agnostic ``transcription_generate`` core needs to rebuild the
    ``TranscriptionJob`` on the other side of a distributed boundary: the recording, by its URL, what the step asks of
    the transcript, and the fully resolved ``transcription_setting`` (its ``model`` is the resolved provider handle,
    also the routing key). A transcript is a plain native model, so it crosses a boundary as it is.
    """

    job_metadata: JobMetadata
    cogt_run_params: CogtRunParams
    audio: AudioContent
    job_params: TranscriptionJobParams
    transcription_setting: TranscriptionSetting
    # The input the recording is, which a refusal to read it names, when the caller knows it.
    audio_input_name: str | None = None

    @field_validator("audio", mode="after")
    @classmethod
    def _carry_the_recording_by_its_own_url(cls, audio: AudioContent) -> AudioContent:
        """The recording travels as a plain `AudioContent` without its public URL, read by the URL its leaf authorizes.

        It is rebuilt as the native class first (`native_content_of`): a concept refining `Audio` generates a class the
        run alone registers, which a worker that never loaded the method's bundle could not decode.

        A caller may choose an `Audio`'s public URL, which the input normalizer keeps on an http(s) input and on every input
        when relocation is off, so it may name another file than the recording. It is not authorized either: a local storage
        provider signs it as a ``file://`` URI, which a run with a read scope would refuse though it names the run's own
        recording. A worker reads the recording by its URL, as a prompt's image is read, and never needs the public link.
        """
        native_audio = native_content_of(content=audio, native_class=AudioContent)
        if native_audio.public_url is None:
            return native_audio
        return native_audio.model_copy(update={"public_url": None})

    @property
    def transcription_handle(self) -> str:
        return self.transcription_setting.model

    def referenced_uris(self) -> list[UriReference]:
        """The URL the leaf reads for this assignment: the recording's own, the only URL the assignment carries."""
        return [UriReference(uri=self.audio.url, position="the recording to transcribe", input_name=self.audio_input_name)]


class SpeechGenAssignment(BaseModel):
    """Serializable unit for a single speech generation leaf call.

    Carries the rendered text, exactly as the model is given it, how it is spoken, and the fully resolved
    ``speech_gen_setting`` (its ``model`` is the resolved provider handle, also the routing key). The leaf stores the
    audio and returns an ``Audio`` that points at it, so the audio's bytes never cross a distributed boundary.
    """

    job_metadata: JobMetadata
    cogt_run_params: CogtRunParams
    text: str = Field(min_length=1)
    job_params: SpeechGenJobParams
    speech_gen_setting: SpeechGenSetting
    # The format the step delivers the speech in when it converts its model's speech, None when it converts none (no
    # converter, a dry run, no format asked). The leaf reads it against the format the model actually wrote, since a
    # model may not write the one it was asked for: speech the step will convert is a derived object, kept under the
    # run's storage scope beside the conversions rather than among the run's generated files, which hold what a step
    # delivers (`is_speech_delivered_as_written`).
    delivered_format: SpeechOutputFormat | None = Field(default=None, strict=False)

    @property
    def speech_gen_handle(self) -> str:
        return self.speech_gen_setting.model

    def referenced_uris(self) -> list[UriReference]:
        """The URLs the leaf reads for this assignment: none, since it speaks a text and reads no file."""
        return []
