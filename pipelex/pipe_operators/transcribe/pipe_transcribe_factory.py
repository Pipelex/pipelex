from typing import Any

from typing_extensions import override

from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.pipe_machinery.pipe_factory import PipeFactoryProtocol
from pipelex.pipe_operators.transcribe.pipe_transcribe import PipeTranscribe
from pipelex.pipe_operators.transcribe.pipe_transcribe_blueprint import PipeTranscribeBlueprint


class PipeTranscribeFactory(PipeFactoryProtocol[PipeTranscribeBlueprint, PipeTranscribe]):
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
        blueprint: PipeTranscribeBlueprint,
    ) -> PipeTranscribe:
        return PipeTranscribe(
            domain_code=domain_code,
            code=pipe_code,
            description=description,
            inputs=inputs,
            output=output,
            transcription_choice=blueprint.model,
            language=blueprint.language,
            vocabulary=blueprint.vocabulary,
            speakers=blueprint.speakers,
        )
