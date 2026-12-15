from typing import Any, ClassVar, NamedTuple

from pipelex.pipe_machinery.pipe_blueprint import PipeType


class AbsentInputCase(NamedTuple):
    """A pipe of one operator type whose input `maybe` is optional, run without it.

    `pipe_body` is the pipe's table without its `inputs`, which the test writes from `inputs`, so the same pipe can be
    loaded with the marker and without it. `known_crash_item` names the ledger item of an operator known to crash here.
    """

    topic: str
    pipe_type: PipeType
    inputs: dict[str, str]
    pipe_body: str
    given_inputs: dict[str, Any]
    runs_live: bool = False
    known_crash_item: str | None = None


class AbsentInputCases:
    """One case at least for each operator type, and one for each way an operator type reads its inputs.

    A case runs live when its pipe calls no model, since some of those pipes mock their output in a dry run without
    reading their inputs. The others run dry, which takes the live path and mocks only what the model answers.
    """

    OPTIONAL_INPUT_NAME: ClassVar[str] = "maybe"

    # The structured concept some of the pipes below produce, declared in every case's bundle.
    CONCEPTS: ClassVar[str] = """
[concept.Parcel]
description = "A parcel handed in at the counter"

[concept.Parcel.structure]
destination = { type = "text", description = "Where the parcel goes" }
note        = { type = "text", description = "The sender's note, when there is one" }
"""

    ALL: ClassVar[list[AbsentInputCase]] = [
        AbsentInputCase(
            topic="func",
            pipe_type=PipeType.PIPE_FUNC,
            inputs={"maybe": "Text?"},
            pipe_body="""
output        = "Text"
function_name = "tests.integration.pipelex.pipes.optionals.test_absent_input_by_operator_type.describe_maybe"
""",
            given_inputs={},
            runs_live=True,
        ),
        AbsentInputCase(
            topic="llm",
            pipe_type=PipeType.PIPE_LLM,
            inputs={"destination": "Text", "maybe": "Text?"},
            pipe_body='''
output = "Text"
prompt = """
Write the label of a parcel going to $destination.
@?maybe
"""
''',
            given_inputs={"destination": "Quimper"},
        ),
        AbsentInputCase(
            topic="img_gen",
            pipe_type=PipeType.PIPE_IMG_GEN,
            inputs={"maybe": "Text?"},
            pipe_body="""
output = "Image"
prompt = "A parcel on a counter{% if maybe %}, with a tag reading $maybe{% endif %}"
""",
            given_inputs={},
        ),
        AbsentInputCase(
            topic="compose_template",
            pipe_type=PipeType.PIPE_COMPOSE,
            inputs={"maybe": "Text?"},
            pipe_body="""
output   = "Text"
template = "A parcel{% if maybe %}, note: $maybe{% endif %}"
""",
            given_inputs={},
            runs_live=True,
        ),
        AbsentInputCase(
            topic="compose_construct",
            pipe_type=PipeType.PIPE_COMPOSE,
            inputs={"maybe": "Text?"},
            pipe_body="""
output    = "Parcel"
construct = { destination = "Quimper", note = { from = "maybe" } }
""",
            given_inputs={},
            runs_live=True,
        ),
        AbsentInputCase(
            topic="extract_document",
            pipe_type=PipeType.PIPE_EXTRACT,
            inputs={"maybe": "Document?"},
            pipe_body="""
output = "Page[]"
""",
            given_inputs={},
            known_crash_item="L-261114-019cea",
        ),
        AbsentInputCase(
            topic="extract_image",
            pipe_type=PipeType.PIPE_EXTRACT,
            inputs={"maybe": "Image?"},
            pipe_body="""
output = "Page[]"
""",
            given_inputs={},
            known_crash_item="L-261114-019cea",
        ),
        AbsentInputCase(
            topic="search",
            pipe_type=PipeType.PIPE_SEARCH,
            inputs={"destination": "Text", "maybe": "Text?"},
            pipe_body="""
output = "SearchResult"
prompt = "Which carriers deliver to $destination{% if maybe %}, knowing that $maybe{% endif %}?"
""",
            given_inputs={"destination": "Quimper"},
        ),
        AbsentInputCase(
            topic="structure_text",
            pipe_type=PipeType.PIPE_STRUCTURE,
            inputs={"maybe": "Text?"},
            pipe_body="""
output = "Parcel"
""",
            given_inputs={},
            known_crash_item="L-261114-019cea",
        ),
        AbsentInputCase(
            topic="structure_document",
            pipe_type=PipeType.PIPE_STRUCTURE,
            inputs={"maybe": "Document?"},
            pipe_body="""
output = "Parcel[]"
""",
            given_inputs={},
            runs_live=True,
            known_crash_item="L-261114-019cea",
        ),
        AbsentInputCase(
            topic="doc_gen",
            pipe_type=PipeType.PIPE_DOC_GEN,
            inputs={"destination": "Text", "maybe": "Text?"},
            pipe_body="""
output = "Document"
format = "pdf"
""",
            given_inputs={"destination": "Quimper"},
            runs_live=True,
        ),
        AbsentInputCase(
            topic="judge",
            pipe_type=PipeType.PIPE_JUDGE,
            inputs={"destination": "Text", "maybe": "Text?"},
            pipe_body='''
output   = "YesNo"
model    = "@default-judgment"
question = "Does this parcel leave today?"
prompt   = """
A parcel going to $destination.
@?maybe
"""
''',
            given_inputs={"destination": "Quimper"},
        ),
        AbsentInputCase(
            topic="transcribe",
            pipe_type=PipeType.PIPE_TRANSCRIBE,
            inputs={"maybe": "Audio?"},
            pipe_body="""
output = "Transcript"
model  = "$transcribe-speakers"
""",
            given_inputs={},
        ),
        AbsentInputCase(
            topic="speech_gen",
            pipe_type=PipeType.PIPE_SPEECH_GEN,
            inputs={"maybe": "Text?"},
            pipe_body="""
output = "Audio"
text   = "A parcel is waiting{% if maybe %}: $maybe{% endif %}."
model  = "$speech-narration"
""",
            given_inputs={},
        ),
    ]
