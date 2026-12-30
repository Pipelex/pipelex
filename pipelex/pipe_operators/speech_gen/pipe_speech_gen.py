from typing import Literal

from pydantic import Field
from typing_extensions import override

from pipelex.cogt.models.model_deck_check import check_speech_gen_choice_with_deck
from pipelex.cogt.speech_gen.speech_gen_models import SpeechOutputFormat
from pipelex.cogt.speech_gen.speech_gen_setting import SPEECH_SPEED_MAX, SPEECH_SPEED_MIN, SpeechGenModelChoice
from pipelex.cogt.templating.template_preprocessor import preprocess_template
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.pipes.exceptions import PipeValidationError
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.interpreter_hub import get_concept_library, get_native_concept
from pipelex.kernel.audio_conversion_ops import can_convert_audio
from pipelex.kernel.speech_gen_ops import (
    build_speech_gen_job_params,
    check_deck_speech_voice,
    check_speech_gen_capabilities,
    resolve_speech_gen_setting,
    run_speech_gen,
    served_speech_gen_model,
    speech_gen_setting_of_choice,
)
from pipelex.kernel.stored_value_ops import load_stored_values_read_from_memory
from pipelex.pipe_machinery.template_guard_lint import lint_authored_template
from pipelex.pipe_operators.pipe_operator import PipeOperator
from pipelex.pipe_run.pipe_run_params import PipeRunParams
from pipelex.system.job_metadata import JobMetadata
from pipelex.tools.jinja2.jinja2_required_variables import parse_jinja2_read_paths
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.tools.misc.string_utils import get_root_from_dotted_path
from pipelex.validation_error_types import PipeValidationErrorType


class PipeSpeechGenOutput(PipeOutput):
    pass


class PipeSpeechGen(PipeOperator[PipeSpeechGenOutput]):
    """Speaks its rendered text with a speech generation model, and stores the `Audio` it produces.

    The text is a template over the pipe's inputs, rendered as plain text with no tags where the step runs. The voice and
    the pace the step sets override the ones its model setting carries. What the model can do is read off its spec when
    this boot serves it: when the method loads, the voice and the file format; before the call, those again and the
    rendered text's length.
    """

    type: Literal["PipeSpeechGen"] = "PipeSpeechGen"
    text: str
    speech_gen_choice: SpeechGenModelChoice | None = None
    voice: str | None = Field(default=None, min_length=1)
    speed: float | None = Field(default=None, ge=SPEECH_SPEED_MIN, le=SPEECH_SPEED_MAX)
    output_format: SpeechOutputFormat | None = Field(default=None, strict=False)

    @property
    def text_read_paths(self) -> frozenset[str]:
        """The dotted paths through which the text reads its inputs, parsed once per source (`parse_jinja2_read_paths`)."""
        return parse_jinja2_read_paths(template_category=TemplateCategory.BASIC, template_source=preprocess_template(self.text))

    @override
    def needed_inputs(self, *, visited_pipes: set[str] | None = None) -> InputStuffSpecs:
        return self.inputs

    @override
    def required_variables(self) -> set[str]:
        return {get_root_from_dotted_path(path) for path in self.text_read_paths if not path.startswith("_")}

    @override
    def validate_inputs_static(self):
        if self.speech_gen_choice is not None:
            with self.locating_model_choice(field_name="model"):
                check_speech_gen_choice_with_deck(speech_gen_choice=self.speech_gen_choice)
        # Template lints: no private names, and every reference to a declared-optional input guarded (D7).
        lint_authored_template(
            pipe_code=self.code,
            domain_code=self.domain_code,
            inputs=self.inputs,
            template_source=self.text,
            template_category=TemplateCategory.BASIC,
            template_label="text",
        )

    @override
    def validate_inputs_with_library(self):
        """The step names a model, or the deck a default; and the model speaks with the voice and writes the format asked,
        or the runtime's audio converter converts its speech into that format.

        A model this boot does not serve is accepted, its voices and formats unknown, and they are checked again before
        the call by whichever runtime serves it.
        """
        with self.locating_model_choice(field_name="model"):
            speech_gen_setting = speech_gen_setting_of_choice(speech_gen_choice=self.speech_gen_choice, pipe_code=self.code)
        check_deck_speech_voice(speech_gen_choice=self.speech_gen_choice, speech_gen_setting=speech_gen_setting, step_voice=self.voice)
        if inference_model := served_speech_gen_model(model_handle=speech_gen_setting.model):
            job_params = build_speech_gen_job_params(
                speech_gen_setting=speech_gen_setting, voice=self.voice, speed=self.speed, output_format=self.output_format
            )
            check_speech_gen_capabilities(
                inference_model=inference_model, job_params=job_params, pipe_code=self.code, can_convert=can_convert_audio()
            )

    @override
    def validate_output_static(self):
        pass

    @override
    def validate_output_with_library(self):
        """The output is an `Audio`, or a concept refining it."""
        output_concept = self.output.concept
        audio_concept = get_native_concept(native_concept=NativeConceptCode.AUDIO)
        if not NativeConceptCode.is_dynamic_concept(concept_code=output_concept.code) and get_concept_library().is_compatible(
            tested_concept=output_concept, wanted_concept=audio_concept, strict=True
        ):
            return
        expected = [NativeConceptCode.AUDIO.concept_ref]
        msg = f"A PipeSpeechGen produces an Audio, or a concept refining it, and its output is '{output_concept.concept_ref}'."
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
    ) -> PipeSpeechGenOutput:
        # Resolved per run into a local and never cached onto `self`, for the reason `pipe_llm.py` states about its own settings.
        speech_gen_setting = resolve_speech_gen_setting(
            speech_gen_choice=self.speech_gen_choice, pipe_code=self.code, is_dry=pipe_run_params.run_mode.is_dry
        )
        check_deck_speech_voice(speech_gen_choice=self.speech_gen_choice, speech_gen_setting=speech_gen_setting, step_voice=self.voice)
        job_params = build_speech_gen_job_params(
            speech_gen_setting=speech_gen_setting, voice=self.voice, speed=self.speed, output_format=self.output_format
        )
        # The text renders in the kernel's speech op, here, which on a host runtime is workflow code: the stored values it
        # reads are loaded through a leaf first, and a text reading only inline values dispatches nothing.
        await load_stored_values_read_from_memory(
            memory=working_memory,
            read_paths=self.text_read_paths,
            job_metadata=job_metadata,
            cogt_run_params=pipe_run_params.cogt_run_params,
        )
        speech_gen_result = await run_speech_gen(
            memory=working_memory,
            text_template=self.text,
            job_params=job_params,
            speech_gen_setting=speech_gen_setting,
            concept=self.output.concept,
            # The kernel does not read the concept library, so the output's content class is resolved here and handed down.
            output_class=get_concept_library().get_structure_class(concept=self.output.concept),
            job_metadata=job_metadata,
            cogt_run_params=pipe_run_params.cogt_run_params,
            result_name=output_name,
        )
        self._register_execution_data(
            job_metadata=job_metadata,
            execution_data={
                "rendered_text": speech_gen_result.rendered_text,
                "resolved_model": speech_gen_result.speech_gen_setting.model,
                "job_params": speech_gen_result.job_params.model_dump(mode="json", exclude_none=True),
            },
        )
        return PipeSpeechGenOutput(
            working_memory=speech_gen_result.memory,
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
