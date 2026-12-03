from typing import Literal

from typing_extensions import override

from pipelex.cogt.models.model_deck_check import check_transcription_choice_with_deck
from pipelex.cogt.transcription.transcription_job import TranscriptionJobParams
from pipelex.cogt.transcription.transcription_setting import TranscriptionModelChoice
from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.pipes.exceptions import PipeValidationError
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.interpreter_hub import get_concept_library, get_native_concept
from pipelex.kernel.transcription_ops import (
    check_transcription_capabilities,
    resolve_transcription_setting,
    run_transcription,
    served_transcription_model,
    transcription_setting_of_choice,
)
from pipelex.pipe_operators.pipe_operator import PipeOperator
from pipelex.pipe_run.pipe_run_params import PipeRunParams
from pipelex.system.job_metadata import JobMetadata
from pipelex.validation_error_types import PipeValidationErrorType


class PipeTranscribeOutput(PipeOutput):
    pass


def _is_strictly(*, concept: Concept, native: NativeConceptCode) -> bool:
    """Whether a concept is the native or a concept refining it, `Dynamic` never being one."""
    if NativeConceptCode.is_dynamic_concept(concept_code=concept.code):
        return False
    return get_concept_library().is_compatible(tested_concept=concept, wanted_concept=get_native_concept(native_concept=native), strict=True)


class PipeTranscribe(PipeOperator[PipeTranscribeOutput]):
    """Turns its one recording into a `Transcript`, or into the `Text` of its words, with a transcription model.

    What the step asks of the transcript, its language, its vocabulary and whether it tells speakers apart, is carried
    as it was written. What the model can do is read off its spec when this boot serves it: when the method loads, the
    speakers and the vocabulary; before the call, those again and the recording's format and length.
    """

    type: Literal["PipeTranscribe"] = "PipeTranscribe"
    transcription_choice: TranscriptionModelChoice | None = None
    language: str | None = None
    vocabulary: list[str] | None = None
    speakers: bool = False

    @property
    def audio_input_name(self) -> str:
        """The name of the one input the pipe reads, the recording."""
        return self.inputs.variables[0]

    @property
    def job_params(self) -> TranscriptionJobParams:
        return TranscriptionJobParams(language=self.language, vocabulary=self.vocabulary, speakers=self.speakers)

    @override
    def needed_inputs(self, *, visited_pipes: set[str] | None = None) -> InputStuffSpecs:
        return self.inputs

    @override
    def required_variables(self) -> set[str]:
        return set(self.inputs.variables)

    @override
    def validate_inputs_static(self):
        if self.transcription_choice is not None:
            with self.locating_model_choice(field_name="model"):
                check_transcription_choice_with_deck(transcription_choice=self.transcription_choice)

    @override
    def validate_inputs_with_library(self):
        """The recording is an `Audio`; the step names a model, or the deck a default; and the model can do what the step asks.

        A model this boot does not serve is accepted, its capabilities unknown, and the step's asks are checked again
        before the call by whichever runtime serves it.
        """
        recording_spec = self.inputs.get_single_stuff_spec()
        if not _is_strictly(concept=recording_spec.concept, native=NativeConceptCode.AUDIO):
            input_name = self.audio_input_name
            msg = (
                f"A PipeTranscribe reads a recording, an Audio or a concept that refines it, and its input '{input_name}' is "
                f"'{recording_spec.concept.concept_ref}'."
            )
            raise PipeValidationError(
                message=msg,
                error_type=PipeValidationErrorType.INPUT_STUFF_SPEC_MISMATCH,
                domain_code=self.domain_code,
                pipe_code=self.code,
                variable_names=[input_name],
            ).with_params(input=input_name, declared=recording_spec.concept.concept_ref, expected=[NativeConceptCode.AUDIO.concept_ref])
        with self.locating_model_choice(field_name="model"):
            transcription_setting = transcription_setting_of_choice(transcription_choice=self.transcription_choice, pipe_code=self.code)
        if inference_model := served_transcription_model(model_handle=transcription_setting.model):
            check_transcription_capabilities(inference_model=inference_model, job_params=self.job_params, pipe_code=self.code)

    @override
    def validate_output_static(self):
        pass

    @override
    def validate_output_with_library(self):
        """The output is a `Transcript` or a `Text`, or a concept refining one; with `speakers = true`, a `Transcript`."""
        output_concept = self.output.concept
        if _is_strictly(concept=output_concept, native=NativeConceptCode.TRANSCRIPT):
            return
        is_text = _is_strictly(concept=output_concept, native=NativeConceptCode.TEXT)
        if is_text and not self.speakers:
            return
        expected: list[str]
        msg: str
        if is_text:
            expected = [NativeConceptCode.TRANSCRIPT.concept_ref]
            msg = (
                f"This PipeTranscribe sets `speakers = true`, and its output '{output_concept.concept_ref}' is a Text, which has "
                "nowhere to put a speaker: declare a Transcript output, or set `speakers = false`."
            )
        else:
            expected = [NativeConceptCode.TRANSCRIPT.concept_ref, NativeConceptCode.TEXT.concept_ref]
            msg = f"A PipeTranscribe produces a Transcript or a Text, or a concept refining one, and its output is '{output_concept.concept_ref}'."
        raise PipeValidationError(
            message=msg,
            error_type=PipeValidationErrorType.INADEQUATE_OUTPUT_CONCEPT,
            domain_code=self.domain_code,
            pipe_code=self.code,
            provided_concept_code=output_concept.concept_ref,
            required_concept_codes=expected,
        ).with_params(declared=output_concept.concept_ref, expected=expected, pipe_type=self.type)

    @override
    async def _live_run_operator_pipe(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
    ) -> PipeTranscribeOutput:
        # Resolved per run into a local and never cached onto `self`, for the reason `pipe_llm.py` states about its own settings.
        transcription_setting = resolve_transcription_setting(
            transcription_choice=self.transcription_choice, pipe_code=self.code, is_dry=pipe_run_params.run_mode.is_dry
        )
        audio_input_name = self.audio_input_name
        audio = working_memory.get_stuff_as_audio(name=audio_input_name)
        # The kernel does not read the concept library, so the output's content class is resolved here and handed down: the
        # class of a Transcript or of a Text, or of a concept refining one, as the load checked.
        output_class = get_concept_library().get_structure_class(concept=self.output.concept)
        transcription_result = await run_transcription(
            memory=working_memory,
            audio=audio,
            audio_input_name=audio_input_name,
            job_params=self.job_params,
            transcription_setting=transcription_setting,
            concept=self.output.concept,
            output_class=output_class,
            job_metadata=job_metadata,
            cogt_run_params=pipe_run_params.cogt_run_params,
            result_name=output_name,
        )
        transcript = transcription_result.transcript
        self._register_execution_data(
            job_metadata=job_metadata,
            execution_data={
                "resolved_model": transcription_result.transcription_setting.model,
                "language": self.language,
                "vocabulary": self.vocabulary,
                "speakers": self.speakers,
                "transcript_language": transcript.language,
                "nb_segments": len(transcript.segments),
            },
        )
        return PipeTranscribeOutput(
            working_memory=transcription_result.memory,
            pipeline_run_id=job_metadata.run_metadata.pipeline_run_id,
        )

    @override
    async def _validate_before_run(
        self, *, job_metadata: JobMetadata, working_memory: WorkingMemory, pipe_run_params: PipeRunParams, output_name: str | None = None
    ):
        pass

    @override
    async def _validate_after_run(
        self, *, job_metadata: JobMetadata, working_memory: WorkingMemory, pipe_run_params: PipeRunParams, output_name: str | None = None
    ):
        pass
