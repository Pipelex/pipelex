from typing import Any

from typing_extensions import override

from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.pipe_machinery.pipe_factory import PipeFactoryProtocol
from pipelex.pipe_operators.shared.exceptions import TemplateReadsUnspokenFileError
from pipelex.pipe_operators.shared.template_audio_analyzer import refuse_audio_reads
from pipelex.pipe_operators.shared.template_file_references import analyze_template_file_references
from pipelex.pipe_operators.speech_gen.pipe_speech_gen import PipeSpeechGen
from pipelex.pipe_operators.speech_gen.pipe_speech_gen_blueprint import PipeSpeechGenBlueprint
from pipelex.tools.jinja2.template_category import TemplateCategory


class PipeSpeechGenFactory(PipeFactoryProtocol[PipeSpeechGenBlueprint, PipeSpeechGen]):
    @classmethod
    @override
    def make(
        cls,
        *,
        pipe_category: Any,
        pipe_type: str,
        pipe_code: str,
        domain_code: str,
        description: str,
        inputs: InputStuffSpecs,
        output: StuffSpec,
        blueprint: PipeSpeechGenBlueprint,
    ) -> PipeSpeechGen:
        # Only text is spoken: the text reaching an Audio, an Image or a Document is refused, the first pointing to PipeTranscribe.
        input_specs = blueprint.inputs_concept_specs or {}
        refuse_audio_reads(
            pipe_code=pipe_code,
            domain_code=domain_code,
            input_specs=input_specs,
            templates=[("text", blueprint.text)],
            template_category=TemplateCategory.BASIC,
        )
        if input_specs:
            text_files = analyze_template_file_references(
                template_source=blueprint.text, input_specs=input_specs, domain_code=domain_code, template_category=TemplateCategory.BASIC
            )
            file_reads = [
                *((image_reference.variable_path, "an Image") for image_reference in text_files.image_references),
                *((document_reference.variable_path, "a Document") for document_reference in text_files.document_references),
            ]
            if file_reads:
                variable_path, file_kind = file_reads[0]
                raise TemplateReadsUnspokenFileError(
                    pipe_code=pipe_code,
                    domain_code=domain_code,
                    template_field="text",
                    finding=(
                        f"the variable '{variable_path}' reaches {file_kind}, and a PipeSpeechGen speaks text only: "
                        "turn it into text with a step before this one, and read that text instead"
                    ),
                )
        return PipeSpeechGen(
            domain_code=domain_code,
            code=pipe_code,
            description=description,
            inputs=inputs,
            output=output,
            text=blueprint.text,
            speech_gen_choice=blueprint.model,
            voice=blueprint.voice,
            speed=blueprint.speed,
            output_format=blueprint.output_format,
        )
