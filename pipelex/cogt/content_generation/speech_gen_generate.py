"""Framework-agnostic speech generation leaf, sibling of ``img_gen_generate``.

``speech_gen_speech`` is the single place a speech generation's provider spend happens: it rebuilds the
``SpeechGenJob`` from a serializable ``SpeechGenAssignment``, resolves the worker from the model handle, and returns the
audio the provider wrote. ``speech_gen_audio_and_store`` stores it and returns the ``Audio`` that points at it, which is
what crosses a distributed boundary. As for images, the dry branch sits at the ``*_and_store`` layer, so a dry run
performs no storage IO.
"""

from pipelex.cogt.content_generation.assignment_models import SpeechGenAssignment
from pipelex.cogt.content_generation.dry_mock import dry_speech_gen_audio
from pipelex.cogt.content_generation.generated_content_factory import GeneratedContentFactory
from pipelex.cogt.content_generation.read_authorization import authorize_assignment_reads
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.cogt.speech_gen.speech_gen_job_factory import SpeechGenJobFactory
from pipelex.cogt.speech_gen.speech_gen_models import GeneratedSpeech, is_speech_delivered_as_written
from pipelex.cogt.speech_gen.speech_gen_worker_factory import SpeechGenWorkerFactory
from pipelex.core.pipes.declared_item_count import dry_leaf_limits
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.runtime_hub import get_model_deck, get_report_delegate


async def speech_gen_speech(speech_gen_assignment: SpeechGenAssignment) -> GeneratedSpeech:
    authorize_assignment_reads(job_metadata=speech_gen_assignment.job_metadata, uri_references=speech_gen_assignment.referenced_uris())
    inference_model = get_model_deck().get_required_inference_model(
        model_handle=speech_gen_assignment.speech_gen_setting.model,
        model_type=ModelType.SPEECH_GEN,
    )
    worker = SpeechGenWorkerFactory.make_speech_gen_worker(inference_model, reporting_delegate=get_report_delegate())
    speech_gen_job = SpeechGenJobFactory.make_speech_gen_job(
        text=speech_gen_assignment.text,
        job_params=speech_gen_assignment.job_params,
        job_metadata=speech_gen_assignment.job_metadata,
    )
    return await worker.gen_speech(speech_gen_job)


async def speech_gen_audio_and_store(
    speech_gen_assignment: SpeechGenAssignment,
    *,
    generated_content_factory: GeneratedContentFactory,
) -> AudioContent:
    """Speak the assignment's text and store the audio, returning an `Audio` with URLs and the text it speaks.

    The `Audio`'s `source_text` is the text exactly as the model was given it, which marks it as generated speech.
    """
    authorize_assignment_reads(job_metadata=speech_gen_assignment.job_metadata, uri_references=speech_gen_assignment.referenced_uris())
    if speech_gen_assignment.cogt_run_params.run_mode.is_dry:
        # A worker's activity runs this leaf with no scope open: its run's limits come from its job's metadata.
        with dry_leaf_limits(run_max_declared_item_count=speech_gen_assignment.job_metadata.run_metadata.max_declared_item_count):
            return dry_speech_gen_audio(speech_gen_assignment)
    speech = await speech_gen_speech(speech_gen_assignment)
    return await generated_content_factory.make_audio_content(
        storage_scope=speech_gen_assignment.job_metadata.run_metadata.storage_scope,
        speech=speech,
        source_text=speech_gen_assignment.text,
        is_delivered=is_speech_delivered_as_written(mime_type=speech.mime_type, delivered_format=speech_gen_assignment.delivered_format),
    )
