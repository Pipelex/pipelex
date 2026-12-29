from typing import Any

from mthds.protocol.problem.registry import CoreCode
from typing_extensions import override

from pipelex.cogt.content_generation.assignment_models import (
    AudioConversionAssignment,
    DocumentConversionAssignment,
    ExtractAssignment,
    ImgGenAssignment,
    JudgmentAssignment,
    LLMAssignment,
    ObjectAssignment,
    RenderDocumentAssignment,
    RenderPageViewsAssignment,
    SearchAssignment,
    SpeechGenAssignment,
    TableReadAssignment,
    TemplatingAssignment,
    TranscriptionAssignment,
)
from pipelex.cogt.content_generation.audio_conversion_generate import readable_audio_of_recording
from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.cogt.content_generation.content_generator_protocol import ContentGeneratorProtocol, update_job_metadata
from pipelex.cogt.content_generation.doc_gen_generate import render_document_and_store
from pipelex.cogt.content_generation.document_conversion_generate import readable_pdf_of_document
from pipelex.cogt.content_generation.extract_generate import extract_gen_pages_and_store
from pipelex.cogt.content_generation.generated_content_factory import GeneratedContentFactory
from pipelex.cogt.content_generation.img_gen_generate import img_gen_image_list_and_store, img_gen_single_image_and_store
from pipelex.cogt.content_generation.judgment_generate import judgment_gen_answers
from pipelex.cogt.content_generation.llm_generate import llm_gen_object, llm_gen_object_list, llm_gen_text
from pipelex.cogt.content_generation.object_revalidation import revalidate_leaf_object
from pipelex.cogt.content_generation.read_authorization import authorize_assignment_reads
from pipelex.cogt.content_generation.render_generate import render_page_views_and_store
from pipelex.cogt.content_generation.search_generate import search_gen_sourced_answer, search_gen_structured_object
from pipelex.cogt.content_generation.speech_gen_generate import speech_gen_audio_and_store
from pipelex.cogt.content_generation.table_read_generate import read_table_of_document
from pipelex.cogt.content_generation.templating_generate import templating_gen_text
from pipelex.cogt.content_generation.transcription_generate import transcription_gen_transcript
from pipelex.cogt.doc_gen.doc_gen_setting import DocGenSetting
from pipelex.cogt.doc_gen.document_composition import DocumentComposition
from pipelex.cogt.exceptions import ExtractJobFailureError
from pipelex.cogt.extract.extract_input import ExtractInput
from pipelex.cogt.extract.extract_job_components import ExtractJobConfig, ExtractJobParams
from pipelex.cogt.img_gen.img_gen_job_components import ImgGenJobConfig, ImgGenJobParams
from pipelex.cogt.img_gen.img_gen_prompt import ImgGenPrompt
from pipelex.cogt.judgment.judgment_models import JudgmentOutcome
from pipelex.cogt.llm.llm_generation import LLMObjectGeneration, LLMObjectListGeneration, LLMTextGeneration
from pipelex.cogt.llm.llm_prompt import LLMPrompt
from pipelex.cogt.llm.llm_prompt_trace import LLMPromptTrace
from pipelex.cogt.llm.llm_setting import LLMSetting
from pipelex.cogt.llm.unrendered_llm_prompt import UnrenderedLLMPrompt
from pipelex.config import get_config
from pipelex.core.pipes.inputs.input_contract_check import InputContractCheck, InputContractVerdict, check_input_contracts_with_texts
from pipelex.core.pipes.pattern_search_budgets import run_input_pattern_search_budget
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.page_content import PageContent
from pipelex.core.stuffs.search_result_content import SearchResultContent
from pipelex.core.stuffs.transcript_content import TranscriptContent
from pipelex.kernel.llm_prompt_content import render_llm_prompt
from pipelex.language.contract_facts import PatternSearchBudget, charging_pattern_searches_to
from pipelex.runtime_hub import get_storage_provider
from pipelex.system.caller_identity import CallerIdentity, CallerIdentityScope, scoped_caller_identity
from pipelex.system.job_metadata import JobMetadata
from pipelex.tools.audio_conversion.readable_audio import ReadableAudio
from pipelex.tools.document_conversion.readable_pdf import ReadablePdf
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.tools.tabular.table_records import TableRecords
from pipelex.tools.tabular.table_selector import TableSelector
from pipelex.tools.templating.templating_style import TemplatingStyle
from pipelex.tools.typing.pydantic_utils import BaseModelTypeVar
from pipelex.tools.uri.file_head import FileHead
from pipelex.tools.uri.file_heads import read_file_heads
from pipelex.tools.uri.uri_read_scope import UriReference
from pipelex.tools.uri.uri_text import load_texts_from_any_uris


class ContentGenerator(ContentGeneratorProtocol):
    def __init__(self, generated_content_factory: GeneratedContentFactory) -> None:
        self._generated_content_factory = generated_content_factory

    @classmethod
    def make_inline(cls) -> "ContentGenerator":
        """Inline generator wired to the hub storage provider.

        The single home for the in-process scopes' generator (``bundle_validator``,
        ``dry_run_pipeline``): under DRY its leaves mock without dispatching, and the only storage
        they touch is a read of a stored text the prompt or a condition reads, so the run sees real values.
        """
        return cls(generated_content_factory=GeneratedContentFactory(storage_provider=get_storage_provider()))

    @classmethod
    def _scoped_caller_of(cls, *, job_metadata: JobMetadata) -> CallerIdentityScope:
        """Make the run's caller current for a leaf's work, which a distributed host may run with no pipe around it."""
        return scoped_caller_identity(caller_identity=CallerIdentity.make_from_run_metadata(run_metadata=job_metadata.run_metadata))

    async def _render_prompt(self, *, job_metadata: JobMetadata, unrendered_prompt: UnrenderedLLMPrompt) -> LLMPrompt:
        """Load the prompt's stored values under the run's read scope and render it: the leaf's first step."""
        with self._scoped_caller_of(job_metadata=job_metadata):
            return await render_llm_prompt(
                unrendered_prompt=unrendered_prompt,
                read_scope=job_metadata.run_metadata.read_scope,
                storage_provider=self._generated_content_factory.storage_provider,
            )

    @override
    @update_job_metadata
    async def make_llm_text(
        self,
        *,
        job_metadata: JobMetadata,
        cogt_run_params: CogtRunParams,
        llm_setting_main: LLMSetting,
        unrendered_prompt: UnrenderedLLMPrompt,
        output_mime_type: str,
    ) -> LLMTextGeneration:
        rendered_prompt = await self._render_prompt(job_metadata=job_metadata, unrendered_prompt=unrendered_prompt)
        llm_assignment = LLMAssignment.make_from_prompt(
            job_metadata=job_metadata,
            cogt_run_params=cogt_run_params,
            llm_setting=llm_setting_main,
            llm_prompt=rendered_prompt,
        )
        generated_text = await llm_gen_text(llm_assignment=llm_assignment)
        text_content = await self._generated_content_factory.make_text_content(
            storage_scope=job_metadata.run_metadata.storage_scope,
            text=generated_text,
            output_mime_type=output_mime_type,
            is_dry=cogt_run_params.run_mode.is_dry,
        )
        return LLMTextGeneration(text_content=text_content, rendered_prompt=LLMPromptTrace.make_from_prompt(llm_prompt=rendered_prompt))

    @override
    @update_job_metadata
    async def make_object(
        self,
        *,
        job_metadata: JobMetadata,
        cogt_run_params: CogtRunParams,
        object_class: type[BaseModelTypeVar],
        llm_setting_for_object: LLMSetting,
        unrendered_prompt: UnrenderedLLMPrompt,
    ) -> LLMObjectGeneration[BaseModelTypeVar]:
        rendered_prompt = await self._render_prompt(job_metadata=job_metadata, unrendered_prompt=unrendered_prompt)
        llm_assignment_for_object = LLMAssignment.make_from_prompt(
            job_metadata=job_metadata,
            cogt_run_params=cogt_run_params,
            llm_setting=llm_setting_for_object,
            llm_prompt=rendered_prompt,
        )
        object_assignment = ObjectAssignment.make_for_class(
            object_class=object_class,
            llm_assignment=llm_assignment_for_object,
        )
        # The pattern searches of the object's fields, its list items included, share one budget, as an input's do.
        with charging_pattern_searches_to(budget=PatternSearchBudget.for_output()):
            raw_obj = await llm_gen_object(object_assignment=object_assignment, object_class=object_class)
            generated_object = revalidate_leaf_object(raw_obj, object_class=object_class, is_mock_built=cogt_run_params.run_mode.is_dry)
        return LLMObjectGeneration(generated_object=generated_object, rendered_prompt=LLMPromptTrace.make_from_prompt(llm_prompt=rendered_prompt))

    @override
    @update_job_metadata
    async def make_object_list(
        self,
        *,
        job_metadata: JobMetadata,
        cogt_run_params: CogtRunParams,
        object_class: type[BaseModelTypeVar],
        llm_setting_for_object_list: LLMSetting,
        unrendered_prompt: UnrenderedLLMPrompt,
        nb_items: int | None = None,
    ) -> LLMObjectListGeneration[BaseModelTypeVar]:
        rendered_prompt = await self._render_prompt(job_metadata=job_metadata, unrendered_prompt=unrendered_prompt)
        llm_assignment_for_object = LLMAssignment.make_from_prompt(
            job_metadata=job_metadata,
            cogt_run_params=cogt_run_params,
            llm_setting=llm_setting_for_object_list,
            llm_prompt=rendered_prompt,
        )
        object_assignment = ObjectAssignment.make_for_class(
            object_class=object_class,
            llm_assignment=llm_assignment_for_object,
            nb_items=nb_items,
        )
        # The pattern searches of every object of the list share one budget, as the values of an input do.
        with charging_pattern_searches_to(budget=PatternSearchBudget.for_output()):
            raw_list = await llm_gen_object_list(object_assignment=object_assignment, object_class=object_class)
            generated_objects = [
                revalidate_leaf_object(raw_obj, object_class=object_class, is_mock_built=cogt_run_params.run_mode.is_dry) for raw_obj in raw_list
            ]
        return LLMObjectListGeneration(
            generated_objects=generated_objects, rendered_prompt=LLMPromptTrace.make_from_prompt(llm_prompt=rendered_prompt)
        )

    @override
    @update_job_metadata
    async def make_single_image(
        self,
        *,
        job_metadata: JobMetadata,
        cogt_run_params: CogtRunParams,
        img_gen_handle: str,
        img_gen_prompt: ImgGenPrompt,
        img_gen_job_params: ImgGenJobParams | None = None,
        img_gen_job_config: ImgGenJobConfig | None = None,
    ) -> ImageContent:
        img_gen_config = get_config().inference.img_gen
        img_gen_assignment = ImgGenAssignment(
            job_metadata=job_metadata,
            cogt_run_params=cogt_run_params,
            img_gen_handle=img_gen_handle,
            img_gen_prompt=img_gen_prompt,
            img_gen_job_params=img_gen_job_params or img_gen_config.make_default_img_gen_job_params(),
            img_gen_job_config=img_gen_job_config or img_gen_config.img_gen_job,
            nb_images=1,
        )
        return await img_gen_single_image_and_store(
            img_gen_assignment=img_gen_assignment,
            generated_content_factory=self._generated_content_factory,
        )

    @override
    @update_job_metadata
    async def make_image_list(
        self,
        *,
        job_metadata: JobMetadata,
        cogt_run_params: CogtRunParams,
        img_gen_handle: str,
        img_gen_prompt: ImgGenPrompt,
        nb_images: int,
        img_gen_job_params: ImgGenJobParams | None = None,
        img_gen_job_config: ImgGenJobConfig | None = None,
    ) -> list[ImageContent]:
        img_gen_config = get_config().inference.img_gen
        img_gen_assignment = ImgGenAssignment(
            job_metadata=job_metadata,
            cogt_run_params=cogt_run_params,
            img_gen_handle=img_gen_handle,
            img_gen_prompt=img_gen_prompt,
            img_gen_job_params=img_gen_job_params or img_gen_config.make_default_img_gen_job_params(),
            img_gen_job_config=img_gen_job_config or img_gen_config.img_gen_job,
            nb_images=nb_images,
        )
        return await img_gen_image_list_and_store(
            img_gen_assignment=img_gen_assignment,
            generated_content_factory=self._generated_content_factory,
        )

    @override
    async def make_templated_text(
        self,
        *,
        job_metadata: JobMetadata,
        cogt_run_params: CogtRunParams,
        context: dict[str, Any],
        template: str,
        templating_style: TemplatingStyle | None = None,
        template_category: TemplateCategory | None = None,
    ) -> str:
        templating_assignment = TemplatingAssignment(
            job_metadata=job_metadata,
            cogt_run_params=cogt_run_params,
            context=context,
            template=template,
            templating_style=templating_style,
            category=template_category or TemplateCategory.BASIC,
        )
        return await templating_gen_text(templating_assignment=templating_assignment)

    @override
    @update_job_metadata
    async def load_stored_texts(
        self,
        *,
        job_metadata: JobMetadata,
        cogt_run_params: CogtRunParams,
        uri_references: list[UriReference],
    ) -> list[str]:
        # Read in every run mode: a dry run reads the values its caller sent by URL as a live run does, and stores none. On
        # mock inputs, a value the method names by an address has a stand-in (`pipelex.system.read_stand_ins`).
        # Each distinct URL is read once, a bounded number at a time, within the run's budget of URL text, and the texts
        # come back in the order of the references, which the caller zips them back onto.
        with self._scoped_caller_of(job_metadata=job_metadata):
            return await load_texts_from_any_uris(
                uri_references=uri_references,
                read_scope=job_metadata.run_metadata.read_scope,
                storage_provider=self._generated_content_factory.storage_provider,
            )

    @override
    @update_job_metadata
    async def read_file_heads(
        self,
        *,
        job_metadata: JobMetadata,
        cogt_run_params: CogtRunParams,
        uri_references: list[UriReference],
    ) -> list[FileHead | None]:
        # Every URL is authorized first, a refusal being the method's: a produced file is never the caller's.
        authorize_assignment_reads(job_metadata=job_metadata, uri_references=uri_references)
        # Only a live run's step calls it: a dry run's produced files are mocks standing in for what the step would write,
        # so they are never checked (`PipeOperator._dry_run_pipe`).
        return await read_file_heads(
            uri_references=uri_references,
            read_scope=job_metadata.run_metadata.read_scope,
            storage_provider=self._generated_content_factory.storage_provider,
        )

    @override
    @update_job_metadata
    async def check_input_contracts(
        self,
        *,
        job_metadata: JobMetadata,
        cogt_run_params: CogtRunParams,
        input_contract_check: InputContractCheck,
    ) -> InputContractVerdict:
        texts: list[str] = []
        if input_contract_check.uri_references:
            texts = await self.load_stored_texts(
                job_metadata=job_metadata, cogt_run_params=cogt_run_params, uri_references=input_contract_check.uri_references
            )
        with self._scoped_caller_of(job_metadata=job_metadata):
            return await check_input_contracts_with_texts(check=input_contract_check, texts=texts, run_budget=run_input_pattern_search_budget())

    @override
    @update_job_metadata
    async def make_render_page_views(
        self,
        *,
        job_metadata: JobMetadata,
        cogt_run_params: CogtRunParams,
        extract_input: ExtractInput,
        extract_handle: str,
        extract_job_params: ExtractJobParams | None = None,
        extract_job_config: ExtractJobConfig | None = None,
    ) -> list[ImageContent]:
        if not extract_input.document_uri:
            msg = "PDF URI is required to render page views"
            raise ValueError(msg)
        job_params = extract_job_params or ExtractJobParams.make_default_extract_job_params()
        page_views_dpi = job_params.page_views_dpi or get_config().inference.extract.default_page_views_dpi
        render_assignment = RenderPageViewsAssignment(
            job_metadata=job_metadata,
            cogt_run_params=cogt_run_params,
            document_uri=extract_input.document_uri,
            page_views_dpi=page_views_dpi,
            input_name=extract_input.input_name,
        )
        return await render_page_views_and_store(
            render_assignment=render_assignment,
            generated_content_factory=self._generated_content_factory,
        )

    @override
    @update_job_metadata
    async def make_rendered_document(
        self,
        *,
        job_metadata: JobMetadata,
        cogt_run_params: CogtRunParams,
        composition: DocumentComposition,
        doc_gen_setting: DocGenSetting,
    ) -> DocumentContent:
        render_assignment = RenderDocumentAssignment(
            job_metadata=job_metadata,
            cogt_run_params=cogt_run_params,
            composition=composition,
            doc_gen_setting=doc_gen_setting,
        )
        return await render_document_and_store(
            render_assignment=render_assignment,
            generated_content_factory=self._generated_content_factory,
        )

    @override
    @update_job_metadata
    async def make_readable_pdf(
        self,
        *,
        job_metadata: JobMetadata,
        cogt_run_params: CogtRunParams,
        source_uri: str,
        format_key: str,
        input_name: str | None,
    ) -> ReadablePdf:
        conversion_assignment = DocumentConversionAssignment(
            job_metadata=job_metadata,
            cogt_run_params=cogt_run_params,
            source_uri=source_uri,
            format_key=format_key,
            input_name=input_name,
        )
        return await readable_pdf_of_document(conversion_assignment=conversion_assignment)

    @override
    @update_job_metadata
    async def read_table(
        self,
        *,
        job_metadata: JobMetadata,
        cogt_run_params: CogtRunParams,
        source_uri: str,
        mime_type: str | None,
        file_name: str | None,
        input_name: str | None,
        field_names: list[str],
        row_field: str | None,
        table_selector: TableSelector,
    ) -> TableRecords:
        table_read_assignment = TableReadAssignment(
            job_metadata=job_metadata,
            cogt_run_params=cogt_run_params,
            source_uri=source_uri,
            mime_type=mime_type,
            file_name=file_name,
            input_name=input_name,
            field_names=field_names,
            row_field=row_field,
            table_selector=table_selector,
        )
        return await read_table_of_document(table_read_assignment=table_read_assignment)

    @override
    @update_job_metadata
    async def make_extract_pages(
        self,
        *,
        job_metadata: JobMetadata,
        cogt_run_params: CogtRunParams,
        extract_input: ExtractInput,
        extract_handle: str,
        extract_job_params: ExtractJobParams | None = None,
        extract_job_config: ExtractJobConfig | None = None,
    ) -> list[PageContent]:
        extract_job_params = extract_job_params or ExtractJobParams.make_default_extract_job_params()
        extract_job_config = extract_job_config or ExtractJobConfig()
        extract_assignment = ExtractAssignment(
            job_metadata=job_metadata,
            cogt_run_params=cogt_run_params,
            extract_input=extract_input,
            extract_handle=extract_handle,
            extract_job_params=extract_job_params,
            extract_job_config=extract_job_config,
        )
        # Page views are drawn first, because they cost no inference and the extraction does: a file PDFium cannot open,
        # which is all that can judge one whose format nothing established, fails here before the extraction is paid for.
        page_view_contents: list[ImageContent] = []
        if extract_job_params.should_include_page_views:
            if extract_input.document_uri:
                page_view_contents = await self.make_render_page_views(
                    extract_input=extract_input,
                    extract_handle=extract_handle,
                    # A copy, because the render stamps its own job label on the metadata it is given, and the extraction
                    # that follows reports its usage under this one.
                    job_metadata=job_metadata.model_copy(),
                    cogt_run_params=cogt_run_params,
                    extract_job_params=extract_job_params,
                    extract_job_config=extract_job_config,
                )
            elif extract_input.image_uri:
                page_view_contents = [ImageContent(url=extract_input.image_uri)]
        page_contents = await extract_gen_pages_and_store(
            extract_assignment=extract_assignment,
            generated_content_factory=self._generated_content_factory,
        )
        if extract_job_params.should_include_page_views:
            if len(page_view_contents) != len(page_contents):
                msg = f"Number of page view contents ({len(page_view_contents)}) does not match number of page contents ({len(page_contents)})"
                raise ExtractJobFailureError(msg).with_error_code(CoreCode.PROVIDER_RESPONSE_INVALID)
            for page_content in page_contents:
                page_content.page_view = page_view_contents.pop(0)

        return page_contents

    @override
    async def make_search_sourced_answer(
        self,
        search_assignment: SearchAssignment,
    ) -> SearchResultContent:
        return await search_gen_sourced_answer(search_assignment=search_assignment)

    @override
    async def make_search_structured(
        self,
        *,
        output_structure_class: type[BaseModelTypeVar],
        search_assignment: SearchAssignment,
    ) -> BaseModelTypeVar:
        # In-process, so the caller's class travels down to the leaf exactly as it does on the object
        # paths, and comes back as an instance of itself — validated once, next to the provider. No
        # `SearchObjectAssignment` is built here: that wire model ships the class's schema across a
        # boundary, and this arm has none to cross.
        return await search_gen_structured_object(search_assignment, output_class=output_structure_class)

    @override
    async def make_judgment_answers(
        self,
        judgment_assignment: JudgmentAssignment,
    ) -> dict[str, JudgmentOutcome]:
        return await judgment_gen_answers(judgment_assignment)

    @override
    async def make_transcript(
        self,
        transcription_assignment: TranscriptionAssignment,
    ) -> TranscriptContent:
        return await transcription_gen_transcript(transcription_assignment)

    @override
    async def make_speech_audio(
        self,
        speech_gen_assignment: SpeechGenAssignment,
    ) -> AudioContent:
        return await speech_gen_audio_and_store(speech_gen_assignment, generated_content_factory=self._generated_content_factory)

    @override
    async def make_readable_audio(
        self,
        conversion_assignment: AudioConversionAssignment,
    ) -> ReadableAudio:
        return await readable_audio_of_recording(
            conversion_assignment=conversion_assignment, generated_content_factory=self._generated_content_factory
        )
