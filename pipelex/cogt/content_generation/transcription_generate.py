"""Framework-agnostic transcription leaf, sibling of ``judgment_generate``.

This coroutine is the single place a transcription's provider spend happens. It takes a serializable
``TranscriptionAssignment``, rebuilds the ``TranscriptionJob``, resolves the worker from the model handle, and runs it.
The direct ``ContentGenerator`` calls it inline; a distributed orchestrator calls it inside an activity. A transcript is
a plain native model, so the in-process arm and the boundary arm are the same function.
"""

from pipelex.cogt.content_generation.assignment_models import TranscriptionAssignment
from pipelex.cogt.content_generation.dry_mock import dry_transcription_transcript
from pipelex.cogt.content_generation.read_authorization import authorize_assignment_reads
from pipelex.cogt.exceptions import CogtError
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.cogt.transcription.transcription_job_factory import TranscriptionJobFactory
from pipelex.cogt.transcription.transcription_worker_factory import TranscriptionWorkerFactory
from pipelex.core.pipes.declared_item_count import dry_leaf_limits
from pipelex.core.stuffs.transcript_content import TranscriptContent
from pipelex.runtime_hub import get_model_deck, get_report_delegate


async def transcription_gen_transcript(transcription_assignment: TranscriptionAssignment) -> TranscriptContent:
    authorize_assignment_reads(job_metadata=transcription_assignment.job_metadata, uri_references=transcription_assignment.referenced_uris())
    if transcription_assignment.cogt_run_params.run_mode.is_dry:
        # A worker's activity runs this leaf with no scope open: its run's limits come from its job's metadata.
        with dry_leaf_limits(run_max_declared_item_count=transcription_assignment.job_metadata.run_metadata.max_declared_item_count):
            return dry_transcription_transcript(transcription_assignment)
    inference_model = get_model_deck().get_required_inference_model(
        model_handle=transcription_assignment.transcription_setting.model,
        model_type=ModelType.TRANSCRIPTION,
    )
    worker = TranscriptionWorkerFactory.make_transcription_worker(inference_model, reporting_delegate=get_report_delegate())
    transcription_job = TranscriptionJobFactory.make_transcription_job(
        audio=transcription_assignment.audio,
        job_params=transcription_assignment.job_params,
        job_metadata=transcription_assignment.job_metadata,
    )
    try:
        return await worker.transcribe(transcription_job)
    except CogtError as exc:
        # The model reads one recording, so an input code its provider answered names the step's recording input.
        exc.fill_input(input_name=transcription_assignment.audio_input_name)
        raise
