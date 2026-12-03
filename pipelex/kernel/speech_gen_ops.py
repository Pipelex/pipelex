"""Speech generation operator semantics: deck resolution, job-params assembly, what the model can do, the text, the speech, write-back.

These are the functions the interpreter's `PipeSpeechGen` calls, and the ones a programmatic caller invokes on a
`RuntimeBoot`-only process. They read the runtime hub for the services a runtime boot stands up (the model deck, the
content generator) and take everything else as an explicit argument.

What a speech generation model can do is its spec's to say, and every check here reads it only when this boot serves
the model, a model the boot does not serve being accepted as the MTHDS standard asks of one whose capabilities are
unknown: the voices it speaks with (the valued constraint `voices`), the file formats it writes (its `outputs` among
`mp3`, `wav` and `ogg_opus`) and the longest text it speaks in one request (`max_characters`). A format the model does not
write is delivered all the same when the runtime has an audio converter, which converts the model's speech into it. A voice and a format are
the step's, checked when the method loads and again before the call; the text, rendered from the run's inputs, only
before the call.
"""

from functools import partial

from pipelex.cogt.content_generation.assignment_models import SpeechGenAssignment
from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.cogt.exceptions import SpeechGenModelMissingError
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.cogt.models.model_deck import resolve_deck_choice
from pipelex.cogt.models.model_reference import ensure_model_reference
from pipelex.cogt.speech_gen.speech_gen_job import SpeechGenJobParams
from pipelex.cogt.speech_gen.speech_gen_models import SpeechOutputFormat
from pipelex.cogt.speech_gen.speech_gen_setting import SpeechGenModelChoice, SpeechGenSetting
from pipelex.cogt.templating.template_rendering import render_template
from pipelex.core.concepts.concept import Concept
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.kernel.audio_conversion_ops import can_convert_audio, delivered_speech, speech_generation_format
from pipelex.kernel.exceptions import AudioModelCapabilityError, SpeechGenDeckVoiceError, SpeechTextEmptyError, SpeechTextTooLongError
from pipelex.kernel.memory_ops import store_result
from pipelex.kernel.speech_gen_results import SpeechGenStepResult
from pipelex.runtime_hub import get_content_generator, get_model_deck
from pipelex.system.job_metadata import JobMetadata
from pipelex.tools.jinja2.jinja2_rendering import locating_template_refusal
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.tools.templating.templating_style import TagStyle, TemplatingStyle, TextFormat

# The text is spoken as it reads: its inputs are rendered as plain text with no tags around them, since a tag or a markup
# sign would be read aloud (MTHDS `mthds-format.md`, "PipeSpeechGen").
SPEECH_TEXT_TEMPLATING_STYLE = TemplatingStyle(tag_style=TagStyle.NO_TAG, text_format=TextFormat.PLAIN)


def speech_gen_setting_of_choice(*, speech_gen_choice: SpeechGenModelChoice | None = None, pipe_code: str | None = None) -> SpeechGenSetting:
    """The deck chain for a speech generation: the step's own model, else the deck's default, as a setting.

    The deck names no speech generation default out of the box, so a step naming no model where the deck names none
    either has nothing to resolve: that is `SpeechGenModelMissingError`, `model.unspecified`, the refusal the operator
    also raises when its method loads.
    """
    model_deck = get_model_deck()
    if speech_gen_choice:
        return model_deck.get_speech_gen_setting(speech_gen_choice)
    if (speech_gen_choice_default := model_deck.speech_gen_choice_default) is None:
        raise SpeechGenModelMissingError(pipe_code=pipe_code)
    # The deck's own default, so a miss is the deployment's, not the method's.
    return resolve_deck_choice(
        deck_setting="speech_gen.choice_default", resolve=partial(model_deck.get_speech_gen_setting, speech_gen_choice_default)
    )


def served_speech_gen_model(*, model_handle: str) -> InferenceModelSpec | None:
    """The spec of the speech generation model a handle resolves to on this boot, `None` when no backend serves one.

    The lookup is the quiet one: a pipe's load-time check calls it, and must neither log a waterfall's fallback as if a run
    had taken it nor use up the one-time notice the first run that falls back owes its log.
    """
    return get_model_deck().peek_inference_model(model_handle=model_handle, model_type=ModelType.SPEECH_GEN)


def resolve_speech_gen_setting(
    *, speech_gen_choice: SpeechGenModelChoice | None = None, pipe_code: str | None = None, is_dry: bool = False
) -> SpeechGenSetting:
    """The deck chain for a speech generation, then handle resolution.

    The returned setting is pinned to the *resolved* handle, so it doubles as a distributed run's routing key. A dry run
    calls no speech generation worker, so a model the deck names that no backend serves on this boot keeps the deck's
    handle.
    """
    model_deck = get_model_deck()
    speech_gen_setting = speech_gen_setting_of_choice(speech_gen_choice=speech_gen_choice, pipe_code=pipe_code)
    if is_dry and served_speech_gen_model(model_handle=speech_gen_setting.model) is None:
        return speech_gen_setting

    resolved_handle = model_deck.get_resolved_model_handle(model_handle=speech_gen_setting.model, model_type=ModelType.SPEECH_GEN)
    if resolved_handle != speech_gen_setting.model:
        speech_gen_setting = speech_gen_setting.model_copy(update={"model": resolved_handle})
    return speech_gen_setting


def build_speech_gen_job_params(
    *,
    speech_gen_setting: SpeechGenSetting,
    voice: str | None = None,
    speed: float | None = None,
    output_format: SpeechOutputFormat | None = None,
) -> SpeechGenJobParams:
    """Compose how the text is spoken from the resolved setting and the step's own values.

    A `voice` or a `speed` the step sets overrides the one its setting carries, which a preset combines with its model;
    left unset on both, the voice is the model's own default and the pace its normal one. `output_format` is the step's
    alone, a format left unset being the worker's.
    """
    return SpeechGenJobParams(
        voice=voice or speech_gen_setting.voice,
        speed=speed if speed is not None else speech_gen_setting.speed,
        output_format=output_format,
    )


def check_deck_speech_voice(*, speech_gen_choice: SpeechGenModelChoice | None, speech_gen_setting: SpeechGenSetting, step_voice: str | None) -> None:
    """Refuse a voice the deck chose that its model does not speak with, as the deck's fault rather than the method's.

    The voice is the deck's when the step sets none and its model choice is a reference into the deck, a preset or the
    deck's default; a setting the method writes inline carries the method's own voice, which
    `check_speech_gen_capabilities` refuses as `model.capability_unsupported`. Read only when this boot serves the model
    and its spec lists its voices, like every capability check here.

    Raises:
        SpeechGenDeckVoiceError: The deck pairs its model with a voice the model does not speak with, `config.invalid`.
    """
    if step_voice is not None or isinstance(speech_gen_choice, SpeechGenSetting) or (voice := speech_gen_setting.voice) is None:
        return
    inference_model = served_speech_gen_model(model_handle=speech_gen_setting.model)
    if inference_model is None or (voices := inference_model.speech_voices) is None or voice in voices:
        return
    raise SpeechGenDeckVoiceError(
        deck_setting=_deck_voice_setting(speech_gen_choice=speech_gen_choice or get_model_deck().speech_gen_choice_default),
        model_handle=inference_model.name,
        voice=voice,
        voices=voices,
    )


def _deck_voice_setting(*, speech_gen_choice: SpeechGenModelChoice | None) -> str:
    """The deck setting that holds the voice a deck choice carries: a preset's `voice`, or the inline default's.

    Only a preset or an inline setting carries a voice: an alias, a waterfall or a bare handle resolves to a setting with
    none, so it never reaches the refusal that names this setting.
    """
    if speech_gen_choice is None or isinstance(speech_gen_choice, SpeechGenSetting):
        return "speech_gen.choice_default.voice"
    return f"speech_gen.presets.{ensure_model_reference(speech_gen_choice).name}.voice"


def check_speech_gen_capabilities(
    *, inference_model: InferenceModelSpec, job_params: SpeechGenJobParams, pipe_code: str | None, can_convert: bool = False
) -> None:
    """Refuse a voice outside the model's list and a file format it does not write, when its spec states them.

    A format the model does not write passes when the runtime has an audio converter: the model then speaks in a format
    it writes, and the step delivers the speech converted into the one asked (`pipelex.kernel.audio_conversion_ops`).

    Raises:
        AudioModelCapabilityError: The model cannot speak with the voice, or write the format, `model.capability_unsupported`.
    """
    model_handle = inference_model.name
    voices = inference_model.speech_voices
    if job_params.voice is not None and voices is not None and job_params.voice not in voices:
        raise AudioModelCapabilityError(
            pipe_code=pipe_code,
            model_handle=model_handle,
            capability=f"the voice '{job_params.voice}'",
            detail=f"it speaks with {', '.join(voices)}.",
        )
    output_formats = inference_model.speech_output_formats
    if job_params.output_format is not None and output_formats and job_params.output_format not in output_formats and not can_convert:
        raise AudioModelCapabilityError(
            pipe_code=pipe_code,
            model_handle=model_handle,
            capability=f"the {job_params.output_format} output format",
            detail=f"it writes {', '.join(sorted(output_formats))}, and no audio converter ([runtime.audio_conversion]) is configured to convert it.",
        )


def check_speech_text(*, text: str, inference_model: InferenceModelSpec | None, pipe_code: str | None) -> None:
    """Refuse a rendered text with nothing to speak, and one longer than the model speaks in one request.

    The length is counted in characters, Unicode code points, as a model's `max_characters` is stated, and checked only
    when this boot serves the model and its spec states the limit.

    Raises:
        SpeechTextEmptyError: The text holds only whitespace, `pipe.prompt_empty`.
        SpeechTextTooLongError: The text is longer than the model takes, `pipe.prompt_too_long`.
    """
    if not text.strip():
        raise SpeechTextEmptyError(pipe_code=pipe_code)
    if inference_model is None or (max_characters := inference_model.max_speech_characters) is None:
        return
    if len(text) > max_characters:
        raise SpeechTextTooLongError(pipe_code=pipe_code, size=len(text), limit=max_characters, model_handle=inference_model.name)


async def run_speech_gen(
    *,
    memory: WorkingMemory,
    text_template: str,
    job_params: SpeechGenJobParams,
    speech_gen_setting: SpeechGenSetting,
    concept: Concept,
    output_class: type[StuffContent],
    job_metadata: JobMetadata,
    cogt_run_params: CogtRunParams,
    result_name: str | None = None,
    result_code: str | None = None,
) -> SpeechGenStepResult:
    """A whole speech generation step: render the text, check it and the model, speak it, re-validate onto the output class, store.

    The text renders as a `BASIC` template against memory, its inputs as plain text with no tags. When this boot serves
    the model, the voice, the format and the text's length are checked against its spec before the call, in a dry run
    as in a live one. The speech goes through the same content-generation seam as every other leaf, which stores the
    audio and returns an `Audio` pointing at it, marked as speech by its `source_text`; it is re-validated onto
    `output_class`, since the declared output concept may refine `Audio`.
    """
    with job_metadata.log_context():
        with locating_template_refusal(template_field="text"):
            rendered_text = await render_template(
                template=text_template,
                category=TemplateCategory.BASIC,
                context=memory.generate_context(),
                templating_style=SPEECH_TEXT_TEMPLATING_STYLE,
            )
        inference_model = served_speech_gen_model(model_handle=speech_gen_setting.model)
        is_convertible = can_convert_audio()
        if inference_model is not None:
            check_speech_gen_capabilities(
                inference_model=inference_model, job_params=job_params, pipe_code=job_metadata.pipe_code, can_convert=is_convertible
            )
        check_speech_text(text=rendered_text, inference_model=inference_model, pipe_code=job_metadata.pipe_code)
        # The model is asked for a format it writes; the step delivers the one it asked for, converted when they differ. A
        # dry run speaks nothing, so its mock keeps the step's own format.
        generation_format = job_params.output_format
        if not cogt_run_params.run_mode.is_dry:
            generation_format = speech_generation_format(
                asked_format=job_params.output_format, inference_model=inference_model, is_convertible=is_convertible
            )
        speech_gen_assignment = SpeechGenAssignment(
            job_metadata=job_metadata,
            cogt_run_params=cogt_run_params,
            text=rendered_text,
            job_params=job_params.model_copy(update={"output_format": generation_format}),
            speech_gen_setting=speech_gen_setting,
            # A step that converts delivers its own format; the leaf reads it against what the model wrote, so speech
            # the step will convert is kept apart from the run's generated files, which hold what a step delivers.
            delivered_format=job_params.output_format if is_convertible and not cogt_run_params.run_mode.is_dry else None,
        )
        audio_content = await get_content_generator().make_speech_audio(speech_gen_assignment)
        audio_content = await delivered_speech(
            speech=audio_content,
            asked_format=job_params.output_format,
            # The backend that serves the model, or the model's handle when this boot does not serve it.
            speech_provider=inference_model.backend_name if inference_model is not None else speech_gen_setting.model,
            job_metadata=job_metadata,
            cogt_run_params=cogt_run_params,
        )
        content = output_class.model_validate(audio_content.smart_dump())
        return SpeechGenStepResult(
            memory=store_result(memory=memory, concept=concept, content=content, result_name=result_name, result_code=result_code),
            content=content,
            rendered_text=rendered_text,
            speech_gen_setting=speech_gen_setting,
            job_params=job_params,
        )
