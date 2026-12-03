from typing import Any

from typing_extensions import override

from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.pipe_machinery.pipe_factory import PipeFactoryProtocol
from pipelex.pipe_operators.shared.exceptions import TemplateReadsUnspokenFileError
from pipelex.pipe_operators.shared.template_audio_analyzer import find_file_variable_paths, refuse_audio_reads
from pipelex.pipe_operators.speech_gen.pipe_speech_gen import PipeSpeechGen
from pipelex.pipe_operators.speech_gen.pipe_speech_gen_blueprint import PipeSpeechGenBlueprint
from pipelex.tools.jinja2.template_category import TemplateCategory

# The files a speech text may not read, beside the recordings `refuse_audio_reads` refuses: a presence check, a count and a
# loop over one render none of it, so they are not refused, as they are not for a recording.
_UNSPOKEN_FILE_KINDS: tuple[tuple[NativeConceptCode, type[StuffContent], str], ...] = (
    (NativeConceptCode.IMAGE, ImageContent, "an Image"),
    (NativeConceptCode.DOCUMENT, DocumentContent, "a Document"),
)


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
            for native_concept_code, content_class, file_kind in _UNSPOKEN_FILE_KINDS:
                file_paths = find_file_variable_paths(
                    template_source=blueprint.text,
                    input_specs=input_specs,
                    domain_code=domain_code,
                    template_category=TemplateCategory.BASIC,
                    native_concept_code=native_concept_code,
                    content_class=content_class,
                )
                if file_paths:
                    raise TemplateReadsUnspokenFileError(
                        pipe_code=pipe_code,
                        domain_code=domain_code,
                        template_field="text",
                        finding=(
                            f"the variable '{file_paths[0]}' reaches {file_kind}, and a PipeSpeechGen speaks text only: "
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
