"""Leaf-level inference mocking for ``--dry-run`` (``run_mode=DRY``).

One non-live mode, one mechanism. The dry run fakes the AI call *at the cogt
leaf* — the lowest point where ``ContentGenerator`` (direct, inline) and the
Temporal activities (``act_llm_gen_*`` and friends) converge — so a single
branch covers both backends and ``run_mode`` stays orthogonal to backend choice
(D-plan §3.5). ``CogtRunParams.run_mode == DRY`` rides every assignment; the
leaf routes to the :func:`dry_llm_gen_text` / :func:`dry_llm_gen_object` / ...
helpers here. Non-LLM dry leaves (img-gen / extract / render / search /
templating) mint synthetic outputs without reporting usage. For img-gen and
extract, the DRY branch lives at the ``*_and_store`` layer — one step above the
raw provider leaf — so a dry run performs **no storage IO** (eng review D10).

Every helper here that mints an output adds what it mints to the dry run's budget of mock items before it builds it
(:func:`~pipelex.core.pipes.declared_item_count.spend_dry_run_mock_items`), one item per mock: a text, a rendered
text, a document, an image, a page, an answer or an object, a mock object adding one more for every object nested in it
and more for an object with many fields (``DryRunFactory``). The object leaves build their mocks off the event loop, in the dry-run mock pool
(``pipelex.core.pipes.dry_run_mock_threads``), since a caller's concept structure decides how long that takes.

Usage reporting is keyed on the internal ``CogtRunParams.is_mock_usage``
sub-flag (DRY-only; the only CLI access is the hidden ``--mock-usage`` test
trigger, which requires ``--dry-run`` and is not shown in --help):

- ``is_mock_usage=False`` (default): the LLM leaves report a **zero-token**
  synthetic job via :func:`report_dry_llm_job`. Zero tokens ⇒
  ``AggregatedCosts.has_reportable_usage`` is False ⇒ the end-of-run cost report
  is suppressed (correct: a dry run did no real work).
- ``is_mock_usage=True``: the LLM leaves report **non-zero** synthetic usage via
  :func:`report_mock_usage_llm_job`. Non-zero tokens ⇒ a cost report *renders*.
  Only a non-zero mock can validate cross-worker cost-report rendering cheaply
  and deterministically (no provider spend) — that is this flag's whole reason
  to exist. Non-LLM leaves keep their no-usage dry behavior either way.

This module is the single home for "what a mocked inference produces". Object
mocks resolve their class exactly the way the live leaf does (see
``object_class_resolution``): from the caller's real class when one is in hand,
from the JSON schema otherwise — so the mock is never built against a *weaker*
class than the one the provider is constrained by. Exotic format constraints
must declare ``examples`` / ``mock_format`` — see ``DryRunObjectFidelityError``.
"""

from contextlib import AbstractContextManager
from datetime import datetime
from typing import Any, Protocol

from pydantic import BaseModel
from pydantic.errors import PydanticInvalidForJsonSchema

from pipelex.cogt.content_generation.assignment_models import (
    ExtractAssignment,
    ImgGenAssignment,
    JudgmentAssignment,
    LLMAssignment,
    ObjectAssignment,
    RenderDocumentAssignment,
    SearchObjectAssignment,
    SpeechGenAssignment,
    TemplatingAssignment,
    TranscriptionAssignment,
)
from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.cogt.content_generation.dry_run_factory import DryRunFactory
from pipelex.cogt.content_generation.exceptions import OutputStructureSchemaError
from pipelex.cogt.content_generation.mock_draws import ensured_mock_draws, scoped_mock_draws
from pipelex.cogt.content_generation.object_class_resolution import resolve_object_class
from pipelex.cogt.content_generation.schema_to_model_factory import SchemaToModelFactory
from pipelex.cogt.judgment.judgment_models import (
    ChoiceAnswer,
    ChoiceQuestion,
    JudgmentOutcome,
    RatingAnswer,
    RatingQuestion,
    YesNoAnswer,
    YesNoQuestion,
)
from pipelex.cogt.llm.llm_job import LLMJob
from pipelex.cogt.llm.llm_job_components import LLMJobConfig, LLMJobReport
from pipelex.cogt.llm.llm_prompt import LLMPrompt
from pipelex.cogt.llm.llm_report import LLMTokensUsage
from pipelex.cogt.llm.llm_setting import LLMSetting
from pipelex.cogt.usage.token_category import NbTokensByCategoryDict, TokenCategory
from pipelex.config import get_config
from pipelex.core.pipes.declared_item_count import capped_synthetic_mock_count, ensure_mock_item_count_allowed, spend_dry_run_mock_items
from pipelex.core.pipes.dry_run_mock_threads import run_dry_run_mock_build
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.page_content import PageContent
from pipelex.core.stuffs.search_result_content import SearchResultContent
from pipelex.core.stuffs.text_and_images_content import TextAndImagesContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.core.stuffs.transcript_content import TranscriptContent, TranscriptSegmentContent
from pipelex.runtime_hub import get_report_delegate
from pipelex.system.job_metadata import JobMetadata
from pipelex.tools.jinja2.jinja2_parsing import check_jinja2_parsing
from pipelex.tools.typing.json_schema_cache import json_schema_of
from pipelex.tools.typing.pydantic_utils import BaseModelTypeVar

# Sentinel model identifiers so a synthetic usage record is never confused with real inference.
DRY_RUN_INFERENCE_MODEL_NAME = "dry_run"
DRY_RUN_INFERENCE_MODEL_ID = "dry_run"
MOCK_USAGE_MODEL_NAME = "mock_usage"
MOCK_USAGE_MODEL_ID = "mock_usage"

# Synthetic, deterministic, clearly non-real token counts for ``is_mock_usage=True``. Non-zero so the
# assembled usage is reportable (``AggregatedCosts.has_reportable_usage`` True → the cost report renders),
# which is exactly what the default dry run's zero-token usage deliberately suppresses. Input/output
# differ so the rendered table distinguishes the two columns. Cost stays 0 (``unit_costs={}``): a mocked
# run has token usage but no real spend — the "free model" reporting case.
MOCK_USAGE_NB_TOKENS_BY_CATEGORY: NbTokensByCategoryDict = {
    TokenCategory.INPUT: 100,
    TokenCategory.OUTPUT: 50,
}


def _report_synthetic_llm_job(
    *,
    job_metadata: JobMetadata,
    llm_setting: LLMSetting,
    llm_prompt: LLMPrompt,
    inference_model_name: str,
    inference_model_id: str,
    nb_tokens_by_category: NbTokensByCategoryDict,
) -> None:
    """Build a synthetic ``LLMJob`` and report it through ``get_report_delegate()``.

    Shared core of :func:`report_dry_llm_job` (zero tokens) and
    :func:`report_mock_usage_llm_job` (non-zero tokens). Reporting it makes the runner-side
    cross-worker emission path observable without a real LLM call.

    The synthetic ``job_metadata`` copy gets ``completed_at`` set so ``report_inference_job`` can
    format the duration without crashing on ``None`` — matching what ``LLMJob.llm_job_after_complete``
    does in the live path. ``JobMetadata.started_at`` can arrive either offset-naive (from the default
    factory) or offset-aware (e.g. ``pipe_abstract.py`` uses ``datetime.now(timezone.utc)``), so the
    synthetic ``now`` is built with the same tzinfo as the incoming ``started_at`` — mixing aware/naive
    raises ``TypeError`` when ``JobMetadata.duration`` subtracts.
    """
    tz = job_metadata.started_at.tzinfo if job_metadata.started_at is not None else None
    now = datetime.now(tz)
    synthetic_metadata = job_metadata.model_copy(
        update={
            "started_at": job_metadata.started_at or now,
            "completed_at": now,
        },
    )
    tokens_usage = LLMTokensUsage(
        job_metadata=synthetic_metadata,
        inference_model_name=inference_model_name,
        inference_model_id=inference_model_id,
        unit_costs={},
        nb_tokens_by_category=nb_tokens_by_category,
    )
    synthetic_job = LLMJob(
        job_metadata=synthetic_metadata,
        llm_prompt=llm_prompt,
        job_params=llm_setting.make_llm_job_params(),
        job_config=LLMJobConfig(schema_reask_max_attempts=1),
        job_report=LLMJobReport(llm_tokens_usage=tokens_usage),
    )
    get_report_delegate().report_inference_job(inference_job=synthetic_job)


def report_dry_llm_job(job_metadata: JobMetadata, *, llm_setting: LLMSetting, llm_prompt: LLMPrompt) -> None:
    """Report a zero-token synthetic LLM job for a ``--dry-run`` inference (cost report suppressed)."""
    _report_synthetic_llm_job(
        job_metadata=job_metadata,
        llm_setting=llm_setting,
        llm_prompt=llm_prompt,
        inference_model_name=DRY_RUN_INFERENCE_MODEL_NAME,
        inference_model_id=DRY_RUN_INFERENCE_MODEL_ID,
        nb_tokens_by_category={},
    )


def report_mock_usage_llm_job(job_metadata: JobMetadata, *, llm_setting: LLMSetting, llm_prompt: LLMPrompt) -> None:
    """Report a non-zero synthetic LLM job for a dry run with ``is_mock_usage=True`` (cost report renders)."""
    _report_synthetic_llm_job(
        job_metadata=job_metadata,
        llm_setting=llm_setting,
        llm_prompt=llm_prompt,
        inference_model_name=MOCK_USAGE_MODEL_NAME,
        inference_model_id=MOCK_USAGE_MODEL_ID,
        nb_tokens_by_category=dict(MOCK_USAGE_NB_TOKENS_BY_CATEGORY),
    )


def build_mock_object(model_class: type[BaseModelTypeVar], /, **field_values: Any) -> BaseModelTypeVar:
    """Build one mock instance of ``model_class`` via the dry-run polyfactory.

    Runs validators so the mock is valid; fields with format constraints
    (snake_case, PascalCase, ...) should declare ``examples`` / ``mock_format`` so
    polyfactory uses those instead of random strings. ``field_values`` pin specific
    fields instead of generating them.

    A class whose validator refuses its mock is given a few others, from fixed seeds
    (:meth:`DryRunFactory.build_mock`). A class refusing them all refuses them on every call, so
    the failure is the typed :class:`DryRunMockBuildError` naming the class and the remedy, which
    the activity error boundary makes terminal (listed in ``non_retryable_error_types``).

    The mock counts against the dry run's budget of mock items before it is built
    (:func:`~pipelex.core.pipes.declared_item_count.spend_dry_run_mock_items`).
    """
    spend_dry_run_mock_items(count=1, slot=f"a dry run's mock '{model_class.__name__}' object")
    return DryRunFactory.build_mock(DryRunFactory.make_dry_run_factory(model_class), **field_values)


def build_mock_objects(model_class: type[BaseModelTypeVar], *, count: int) -> list[BaseModelTypeVar]:
    """Build ``count`` mock instances with a single factory construction.

    ``DryRunFactory.make_dry_run_factory`` recursively scans the model tree and mints dynamic
    factory classes — building it once per list (not once per item) keeps list mocks linear in
    item construction only. Fails as :func:`build_mock_object` does.

    The ``count`` items count against the dry run's budget of mock items before any is built
    (:func:`~pipelex.core.pipes.declared_item_count.spend_dry_run_mock_items`). Whether ``count`` may pass the
    maximum declared item count is the caller's to say, since only it knows whether the count was declared or chosen.
    """
    spend_dry_run_mock_items(count=count, slot=f"a dry run's list of mock '{model_class.__name__}' objects")
    factory = DryRunFactory.make_dry_run_factory(model_class)
    # One scope for the list, so its items draw one after the other and differ.
    with ensured_mock_draws(type_name=model_class.__name__):
        return [DryRunFactory.build_mock(factory) for _ in range(count)]


def _nb_list_items(object_assignment: ObjectAssignment) -> int:
    """Resolve the object-list mock length: the assignment's fixed ``nb_items`` wins (D11), including 0.

    A fixed ``nb_items`` is a count the method or the run declared, refused past the maximum in force rather than
    shortened, since the run holds the list to that length. Without one, the length is the dry run's own default,
    ``inference.dry_run.nb_list_items``, which no one declared: it is shortened to the maximum, never refused.
    """
    if object_assignment.nb_items is not None:
        ensure_mock_item_count_allowed(
            count=object_assignment.nb_items, slot=f"a dry run's list of mock '{object_assignment.object_class_name}' objects"
        )
        return object_assignment.nb_items
    return capped_synthetic_mock_count(default=get_config().inference.dry_run.nb_list_items)


class _ReportLLMJobFunc(Protocol):
    def __call__(self, job_metadata: JobMetadata, *, llm_setting: LLMSetting, llm_prompt: LLMPrompt) -> None: ...


def _leaf_gen_object(object_assignment: ObjectAssignment, *, report_func: _ReportLLMJobFunc, object_class: type[BaseModel] | None) -> BaseModel:
    """Shared object-mock pipeline: resolve the class to mock, report once, build one mock.

    With the caller's class in hand the mock is built from it directly, so every invariant it enforces
    is honored. Without it (the boundary case) the class is rebuilt from the JSON schema, which cannot
    carry custom validators — so a mock may hold data the original class would reject. The generator
    re-validates against the original class and re-raises that failure as ``DryRunObjectFidelityError``
    (review F2); declare ``examples`` / ``mock_format`` on the constrained fields to fix it.

    Reports exactly once — the live leaf makes one ``gen_object`` call (a list is one call against a
    list-wrapper schema), so a single ``UsageReportEvent`` matches the real one-call topology that
    cross-worker assertions count.
    """
    item_class = resolve_object_class(object_assignment=object_assignment, object_class=object_class)
    with _scoped_object_draws(object_assignment=object_assignment):
        mock_object = build_mock_object(item_class)
    # Report only after a successful build — a failed mock must not leave a usage event behind.
    _report_object_leaf(object_assignment, report_func=report_func)
    return mock_object


def _leaf_gen_object_list(
    object_assignment: ObjectAssignment, *, report_func: _ReportLLMJobFunc, object_class: type[BaseModel] | None
) -> list[BaseModel]:
    """List counterpart of :func:`_leaf_gen_object`: one report, ``nb_items`` builds (D11)."""
    item_class = resolve_object_class(object_assignment=object_assignment, object_class=object_class)
    with _scoped_object_draws(object_assignment=object_assignment):
        mock_objects = build_mock_objects(item_class, count=_nb_list_items(object_assignment))
    # Report only after a successful build — a failed mock must not leave a usage event behind.
    _report_object_leaf(object_assignment, report_func=report_func)
    return mock_objects


def _scoped_object_draws(*, object_assignment: ObjectAssignment) -> AbstractContextManager[None]:
    """Seed the mock objects of an object leaf from the pipe asking for them, its place in the dry run and their class.

    All come from the assignment, so the leaf draws from one seed inline and in a worker of another process, and gives the same
    values for the same class. A class a worker rebuilds from its schema holds a datetime as a text of the `date-time` format,
    whose mocks are all one sample.
    """
    job_metadata = object_assignment.llm_assignment_for_object.job_metadata
    return scoped_mock_draws(
        pipe_code=job_metadata.pipe_code,
        dry_run_place=job_metadata.dry_run_place,
        slot="a generated object",
        type_name=object_assignment.object_class_name,
    )


def _report_object_leaf(object_assignment: ObjectAssignment, *, report_func: _ReportLLMJobFunc) -> None:
    """Report the one synthetic job an object leaf makes, whether it mocked one object or a list."""
    llm_assignment = object_assignment.llm_assignment_for_object
    report_func(llm_assignment.job_metadata, llm_setting=llm_assignment.llm_setting, llm_prompt=llm_assignment.llm_prompt)


# --- Dry leaf helpers (``run_mode == DRY``) -------------------------------------------------------
#
# Each helper mints the synthetic output for one leaf, so a dry run behaves identically inline
# (direct backend) and inside a Temporal activity (the backend dispatches normally; the leaf mocks).


def _dry_report_func(cogt_run_params: CogtRunParams) -> _ReportLLMJobFunc:
    """Select the synthetic-job report func for a dry LLM leaf on the ``is_mock_usage`` sub-flag.

    Default: zero-token (cost report suppressed). ``is_mock_usage=True``: non-zero sentinel counts
    (cost report renders) — the cross-worker cost-report validation affordance.
    """
    if cogt_run_params.is_mock_usage:
        return report_mock_usage_llm_job
    return report_dry_llm_job


def _dry_text_gen_truncate_length() -> int:
    return get_config().inference.dry_run.text_gen_truncate_length


def dry_llm_gen_text(llm_assignment: LLMAssignment) -> str:
    """Dry leaf for ``llm_gen_text``: synthetic job report + a ``DRY RUN:`` marker string, one mock item of the budget."""
    spend_dry_run_mock_items(count=1, slot="a dry run's mock generated text")
    job_metadata = llm_assignment.job_metadata
    report_func = _dry_report_func(llm_assignment.cogt_run_params)
    report_func(job_metadata, llm_setting=llm_assignment.llm_setting, llm_prompt=llm_assignment.llm_prompt)
    prompt_truncated = llm_assignment.llm_prompt.desc(truncate_text_length=_dry_text_gen_truncate_length())
    return f"DRY RUN: llm_gen_text • llm_setting={llm_assignment.llm_setting.desc()} • prompt={prompt_truncated}"


def dry_llm_gen_object(object_assignment: ObjectAssignment, *, object_class: type[BaseModel] | None = None) -> BaseModel:
    """Dry leaf for ``llm_gen_object``: mock instance + synthetic job report.

    Mirrors the live leaf's class resolution so the two run modes cannot drift: with the caller's class
    in hand the mock is built from it, without it the class is rebuilt from the schema.
    """
    return _leaf_gen_object(object_assignment, report_func=_dry_report_func(object_assignment.cogt_run_params), object_class=object_class)


def dry_llm_gen_object_list(object_assignment: ObjectAssignment, *, object_class: type[BaseModel] | None = None) -> list[BaseModel]:
    """Dry leaf for ``llm_gen_object_list``: ``nb_items`` mocks + one synthetic report."""
    return _leaf_gen_object_list(object_assignment, report_func=_dry_report_func(object_assignment.cogt_run_params), object_class=object_class)


async def dry_llm_gen_object_off_loop(object_assignment: ObjectAssignment, *, object_class: type[BaseModel] | None = None) -> BaseModel:
    """:func:`dry_llm_gen_object` as an object-generation leaf runs it: the mock built in the dry-run mock pool, off the
    event loop, since a caller's concept structure decides how long it takes, and its job reported on the loop.
    """
    item_class = resolve_object_class(object_assignment=object_assignment, object_class=object_class)
    with _scoped_object_draws(object_assignment=object_assignment):
        mock_object = await run_dry_run_mock_build(build_mock_object, item_class)
    _report_object_leaf(object_assignment, report_func=_dry_report_func(object_assignment.cogt_run_params))
    return mock_object


async def dry_llm_gen_object_list_off_loop(object_assignment: ObjectAssignment, *, object_class: type[BaseModel] | None = None) -> list[BaseModel]:
    """:func:`dry_llm_gen_object_list` as an object-list leaf runs it: the mocks built off the event loop, the job reported on it."""
    item_class = resolve_object_class(object_assignment=object_assignment, object_class=object_class)
    with _scoped_object_draws(object_assignment=object_assignment):
        mock_objects = await run_dry_run_mock_build(build_mock_objects, item_class, count=_nb_list_items(object_assignment))
    _report_object_leaf(object_assignment, report_func=_dry_report_func(object_assignment.cogt_run_params))
    return mock_objects


def dry_templating_gen_text(templating_assignment: TemplatingAssignment) -> str:
    """Dry leaf for ``templating_gen_text``: parse-check the template (a bad jinja2 template must
    still fail under DRY), then return a marker string instead of rendering, one mock item of the budget.
    """
    spend_dry_run_mock_items(count=1, slot="a dry run's mock rendered text")
    check_jinja2_parsing(
        template_source=templating_assignment.template,
        template_category=templating_assignment.category,
    )
    jinja2_truncated = templating_assignment.template[: _dry_text_gen_truncate_length()]
    # Context KEYS only: the context is built from working memory, so dumping values would leak
    # inputs the real template never renders (and bloat the mock output).
    context_keys = sorted(templating_assignment.context.keys())
    return (
        f"DRY RUN: templating_gen_text • context_keys={context_keys} • "
        f"jinja2={jinja2_truncated} • templating_style={templating_assignment.templating_style} • "
        f"template_category={templating_assignment.category}"
    )


def _dry_image_content(image_url: str, *, img_gen_assignment: ImgGenAssignment | None = None) -> ImageContent:
    image_content = ImageContent(
        url=image_url,
        public_url=image_url,
        mime_type="image/jpeg",
        width=1024,
        height=1024,
    )
    if img_gen_assignment:
        image_content.source_prompt = img_gen_assignment.img_gen_prompt.positive_text
        image_content.source_negative_prompt = img_gen_assignment.img_gen_prompt.negative_text
    return image_content


def dry_img_gen_image_contents(img_gen_assignment: ImgGenAssignment) -> list[ImageContent]:
    """Dry leaf for image generation: URL-only ``ImageContent`` mocks, no provider, no storage IO.

    Sits at the ``*_and_store`` layer — one step above the raw provider leaf — so a dry run never
    touches the storage provider (eng review D10).
    """
    # The number of images is always fixed, by the output's `Image[N]`, a step's `nb_output` or one single image.
    ensure_mock_item_count_allowed(count=img_gen_assignment.nb_images, slot="a dry run's list of mock images")
    spend_dry_run_mock_items(count=img_gen_assignment.nb_images, slot="a dry run's list of mock images")
    image_urls = get_config().inference.dry_run.image_urls
    return [
        _dry_image_content(image_url=image_urls[image_index % len(image_urls)], img_gen_assignment=img_gen_assignment)
        for image_index in range(img_gen_assignment.nb_images)
    ]


def dry_extract_page_contents(extract_assignment: ExtractAssignment) -> list[PageContent]:
    """Dry leaf for document extraction: synthetic ``PageContent`` mocks, no provider, no storage IO.

    Sits at the ``*_and_store`` layer (eng review D10). Page views are attached above the leaf by the
    generator-level page-view logic, exactly as in a LIVE run.
    """
    nb_pages: int
    if extract_assignment.extract_input.image_uri:
        nb_pages = 1
    else:
        # The dry run's own page count, declared by no one: shortened to the maximum, never refused.
        nb_pages = capped_synthetic_mock_count(default=get_config().inference.dry_run.nb_extract_pages)
    spend_dry_run_mock_items(count=nb_pages, slot="a dry run's mock extracted pages")
    return [
        PageContent(
            text_and_images=TextAndImagesContent(
                text=TextContent(text="DRY RUN: OCR text"),
                images=[],
            ),
            page_view=None,
        )
        for _ in range(nb_pages)
    ]


def dry_render_page_views() -> list[ImageContent]:
    """Dry leaf for page-view rendering: URL-only page-view image mocks, no pdf rendering, no storage IO.

    Fake URLs come from ``inference.dry_run.image_urls`` (validated non-empty) — the single configured
    source of truth for dry fake images, same as the img-gen mock.
    """
    nb_pages = capped_synthetic_mock_count(default=get_config().inference.dry_run.nb_extract_pages)
    spend_dry_run_mock_items(count=nb_pages, slot="a dry run's mock page views")
    image_urls = get_config().inference.dry_run.image_urls
    return [_dry_image_content(image_url=image_urls[page_index % len(image_urls)]) for page_index in range(nb_pages)]


def dry_render_document(render_assignment: RenderDocumentAssignment) -> DocumentContent:
    """Dry leaf for document printing: a mock Document named as the live one would be, no engine, no storage IO.

    Its URL is the blank one-page PDF every mocked document carries, whatever the format asked for. It is one mock
    item of the budget.
    """
    spend_dry_run_mock_items(count=1, slot="a dry run's mock printed document")
    composition = render_assignment.composition
    return DocumentContent(url=DryRunFactory.generate_mock_document_url(), mime_type=composition.format.mime_type, filename=composition.filename)


def dry_search_gen_sourced_answer(*, job_metadata: JobMetadata) -> SearchResultContent:
    """Dry leaf for sourced-answer search: polyfactory-built result with mock sources, no provider.

    Its draws are seeded from the pipe that searches and its place in the dry run (`mock_draws`).
    """
    # The dry run's own number of sources, declared by no one: shortened to the maximum, never refused.
    nb_sources = capped_synthetic_mock_count(default=get_config().inference.dry_run.nb_list_items)
    with scoped_mock_draws(
        pipe_code=job_metadata.pipe_code,
        dry_run_place=job_metadata.dry_run_place,
        slot="a sourced answer",
        type_name=SearchResultContent.__name__,
    ):
        mock_sources = build_mock_objects(DocumentContent, count=nb_sources)
        return build_mock_object(SearchResultContent, sources=mock_sources)


def dry_judgment_gen_answers(judgment_assignment: JudgmentAssignment) -> dict[str, JudgmentOutcome]:
    """Dry leaf for a judgment: a deterministic verdict per question, with no uncertainty at all, and never a refusal.

    Every answer is the first thing its question allows — yes, the first option, the lowest level —
    because a dry run must be reproducible and nothing here measured anything. The uncertainty
    members are left absent for the same reason: the contract makes them optional precisely so a
    producer that measured nothing can say so, and a mock probability would be the one number in the
    whole family that nobody could tell apart from a real one. A level's label is not an answer's: the
    operator copies it from the declared scale, dry or live. Each answer is one mock item of the budget.
    """
    spend_dry_run_mock_items(count=len(judgment_assignment.questions), slot="a dry run's mock judgment answers")
    answers: dict[str, JudgmentOutcome] = {}
    for question_key, question in judgment_assignment.questions.items():
        match question:
            case YesNoQuestion():
                answers[question_key] = YesNoAnswer(yes_no=True)
            case ChoiceQuestion():
                answers[question_key] = ChoiceAnswer(choice=next(iter(question.options)))
            case RatingQuestion():
                answers[question_key] = RatingAnswer(level=0)
    return answers


def dry_transcription_transcript(transcription_assignment: TranscriptionAssignment) -> TranscriptContent:
    """Dry leaf for a transcription: a one-segment transcript of the recording, no provider, no storage IO.

    Its language is the one the step asked for, when it asked for one, and its duration the recording's, as a live
    worker fills them; a step that asks for speakers gets its one segment told by the first speaker, so a dry run hands
    the step the shape a live one would. It is one mock item of the budget.
    """
    spend_dry_run_mock_items(count=1, slot="a dry run's mock transcript")
    job_params = transcription_assignment.job_params
    segment = TranscriptSegmentContent(
        text="DRY RUN: transcript",
        speaker="Speaker 1" if job_params.speakers else None,
    )
    return TranscriptContent(
        text=segment.text,
        segments=[segment],
        language=job_params.language,
        duration_seconds=transcription_assignment.audio.duration_seconds,
    )


def dry_speech_gen_audio(speech_gen_assignment: SpeechGenAssignment) -> AudioContent:
    """Dry leaf for a speech generation: a tenth of a second of silence speaking the text, no provider, no storage IO.

    Sits at the ``*_and_store`` layer, as the image mock does, so a dry run never touches the storage provider. It
    carries the text it would have spoken, which marks it as speech. It is one mock item of the budget.
    """
    spend_dry_run_mock_items(count=1, slot="a dry run's mock speech")
    mock_url = DryRunFactory.generate_mock_audio_url()
    return AudioContent(
        url=mock_url,
        public_url=mock_url,
        mime_type="audio/wav",
        duration_seconds=DryRunFactory.generate_mock_audio_duration(),
        source_text=speech_gen_assignment.text,
    )


# What a structured search's mock stands for in its seed, on both of its arms.
_STRUCTURED_SEARCH_SLOT = "a structured search's object"


def dry_search_gen_structured(search_object_assignment: SearchObjectAssignment) -> dict[str, Any]:
    """Dry leaf for structured search at the *boundary*: schema-built mock dumped to a dict, no provider.

    Returns a raw dict — the wire contract of the boundary arm — which the submitter re-validates
    against the original output structure class, matching the live path. The mock is built from the
    schema-reconstructed class, so an invariant the round trip drops surfaces there as
    ``DryRunObjectFidelityError``.

    ``by_alias=True`` keys the dict by the schema's property names, which is what the live arm returns
    (the provider answers the schema it was given) and what the original class accepts. Without it, a
    property whose field the class rebuild names itself, keeping the property as its alias — a Python
    keyword, a name that is no identifier, or one led by an underscore — would come back under the
    builder's field name and fail re-validation; a name shadowing a ``BaseModel`` attribute other than
    pydantic's ``model_…`` API keeps its own name. A field the mock leaves unset that the schema shows as
    optional with no default is left out of the dict, so the original class runs its own default factory;
    see :func:`~pipelex.cogt.content_generation.object_revalidation.revalidate_leaf_object`.
    """
    boundary_class = SchemaToModelFactory.make_from_json_schema(
        schema=search_object_assignment.output_class_schema,
        class_name=search_object_assignment.output_class_name,
    )
    job_metadata = search_object_assignment.search_assignment.job_metadata
    with scoped_mock_draws(
        pipe_code=job_metadata.pipe_code,
        dry_run_place=job_metadata.dry_run_place,
        slot=_STRUCTURED_SEARCH_SLOT,
        type_name=search_object_assignment.output_class_name,
    ):
        mock_object = build_mock_object(boundary_class)
    return mock_object.model_dump(mode="json", by_alias=True)


def dry_search_gen_structured_object(*, output_class: type[BaseModelTypeVar], job_metadata: JobMetadata) -> BaseModelTypeVar:
    """Dry leaf for structured search *in-process*: a mock built from the caller's own class, no provider.

    Returns the instance rather than a dump of it, and that is load-bearing rather than a convenience:
    ``build_mock_object`` runs the caller's validators, so dumping the mock for the submitter to
    re-validate would run them a second time on data they already normalized — a transforming validator
    would produce ``INV-INV-…``, the very defect the object path's ``isinstance`` short-circuit exists to
    prevent, and no short-circuit can catch it once the instance has become a dict.

    Because the mock is built from the real class, an invariant the schema round trip would have dropped
    is present at build time, so an unsatisfiable one fails earlier and louder as ``DryRunMockBuildError``
    instead of surviving into the boundary arm's ``DryRunObjectFidelityError``.

    The schema check is here because carrying the class down took away the one that used to ride along
    for free: the in-process arm built a ``SearchObjectAssignment``, whose factory called
    ``model_json_schema()`` before any run-mode branch. Polyfactory is happy to mock a class pydantic
    cannot describe, so without an explicit check ``pipelex validate`` would pass a method whose live run
    dies inside the worker on a bare ``PydanticInvalidForJsonSchema`` — and the *boundary* arm still
    builds the assignment, so a dry-run verdict would depend on how the method is deployed.

    Its draws are seeded from the pipe that searches and its place in the dry run (`mock_draws`), as the boundary arm's are.
    """
    _validate_schema_is_generable(output_class=output_class)
    with scoped_mock_draws(
        pipe_code=job_metadata.pipe_code,
        dry_run_place=job_metadata.dry_run_place,
        slot=_STRUCTURED_SEARCH_SLOT,
        type_name=output_class.__name__,
    ):
        return build_mock_object(output_class)


def _validate_schema_is_generable(*, output_class: type[BaseModel]) -> None:
    """Prove the output class can describe itself as JSON Schema, which every structured leaf requires."""
    try:
        json_schema_of(model_class=output_class)
    except PydanticInvalidForJsonSchema as exc:
        raise OutputStructureSchemaError.for_object_class(object_class_name=output_class.__name__, reason=str(exc)) from exc
