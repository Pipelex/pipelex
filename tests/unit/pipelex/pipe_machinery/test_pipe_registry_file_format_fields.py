"""A pipe's registry entry leaves its sites' file fields out before writing anything: their subtrees are shared in memory,
and written out whole they would repeat at every path reaching them.
"""

from typing import Callable

from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.file_format_fields import FileFormatField
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.pipe_machinery.pipe_factory import PipeFactory
from pipelex.pipe_operators.llm.pipe_llm import PipeLLM
from pipelex.pipe_operators.llm.pipe_llm_blueprint import PipeLLMBlueprint

# Two to the power of this many paths through one node per level: written out whole, the entry would never be done.
_DEPTH = 40


def _shared_tree(*, depth: int) -> dict[str, FileFormatField]:
    node = FileFormatField(formats=["pdf"])
    for _ in range(depth):
        node = FileFormatField(fields={"left": node, "right": node})
    return {"folder": node}


class TestPipeRegistryFileFormatFields:
    def test_a_registry_entry_never_writes_the_file_fields_out(self, load_empty_library: Callable[[], str]):
        load_empty_library()
        blueprint = PipeLLMBlueprint(
            description="A registry test pipe", inputs={"user_text": "native.Text"}, output="native.Text", prompt="$user_text"
        )
        pipe = PipeFactory[PipeLLM].make_from_blueprint(domain_code="claims", pipe_code="draft_case", blueprint=blueprint)
        case = Concept(domain_code="claims", code="Case", description="A case", structure_class_name="claims__Case")
        tree = _shared_tree(depth=_DEPTH)
        pipe = pipe.model_copy(update={"output": StuffSpec(concept=case, file_format_fields=tree)})
        pipe.inputs.root["case"] = StuffSpec(concept=case, file_format_fields=tree)

        pipe_data = pipe._make_pipe_data_for_registry(  # ruff: ignore[private-member-access] # pyright: ignore[reportPrivateUsage]
            library_crate=None
        )

        assert "file_format_fields" not in pipe_data["output"]
        assert "file_format_fields" not in pipe_data["inputs"]["case"]
