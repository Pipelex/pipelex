"""What loading a sequence reads follows the size of what it declares, however many inputs its steps have or bindings it holds."""

from collections.abc import Callable
from typing import TYPE_CHECKING

from pytest_mock import MockerFixture

from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint, ConceptStructureBlueprintFieldType
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.interpreter_hub import get_concept_library, get_library_manager
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.pipe_controllers.binding import binding_concept_resolvers
from pipelex.pipe_controllers.sequence.pipe_sequence import PipeSequence

if TYPE_CHECKING:
    from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec

# Two sequences binding the fields of a parcel, and of a crate, which refines it.
_PARCEL_BUNDLE = """domain = "depot_labels"
description = "Reading what is written on a parcel"

[concept.Parcel]
description = "A parcel received at the depot"

[concept.Parcel.structure]
weight = { type = "number", description = "The weight, in kilograms", required = true }
label = { type = "text", description = "What the label says", required = true }
sender = { type = "text", description = "Who sent it", required = true }

[concept.Crate]
description = "A parcel in a wooden crate"
refines = "Parcel"

[pipe.write_line]
type = "PipeCompose"
description = "Writes a line about a parcel"
inputs = { weight = "Number", label = "Text" }
output = "Text"
template = "$label weighs $weight"

[pipe.describe_parcel]
type = "PipeSequence"
description = "Describes a parcel"
inputs = { parcel = "Parcel" }
output = "Text"
steps = [
  { from = "parcel.weight", result = "weight" },
  { from = "parcel.label", result = "label" },
  { pipe = "write_line", result = "line" },
]

[pipe.describe_crate]
type = "PipeSequence"
description = "Describes a crate"
inputs = { crate = "Crate" }
output = "Text"
steps = [
  { from = "crate.weight", result = "weight" },
  { from = "crate.label", result = "label" },
  { pipe = "write_line", result = "line" },
]
"""


def _notes_bundle(*, nb_notes: int) -> str:
    """A sequence handing many notes to one step, then reading the first of them in a step taking anything."""
    names = [f"note_{index}" for index in range(nb_notes)]
    inputs = ", ".join(f'{name} = "Text"' for name in names)
    return f"""domain = "depot_notes"
description = "Reading many notes"

[pipe.join_notes]
type = "PipeCompose"
description = "Joins the notes"
inputs = {{ {inputs} }}
output = "Text"
template = "{" ".join(f"${name}" for name in names)}"

[pipe.show_note]
type = "PipeCompose"
description = "Shows a value"
inputs = {{ note_0 = "Anything" }}
output = "Text"
template = "$note_0"

[pipe.read_notes]
type = "PipeSequence"
description = "Joins the notes, then shows the first"
inputs = {{ {inputs} }}
output = "Text"
steps = [
  {{ pipe = "join_notes", result = "joined" }},
  {{ pipe = "show_note", result = "shown" }},
]
"""


def _load_sequences(*, mthds_content: str, library_id: str) -> dict[str, PipeSequence]:
    blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=mthds_content, mthds_source="depot.mthds")
    pipes = get_library_manager().load_from_blueprints(library_id=library_id, blueprints=[blueprint])
    return {pipe.code: pipe for pipe in pipes if isinstance(pipe, PipeSequence)}


class TestSequenceLoadWork:
    def test_the_inputs_a_load_goes_through_grow_as_their_number(self, load_empty_library: Callable[[], str], mocker: MockerFixture) -> None:
        """Whether each declared input is accepted is checked against the one input of the step that reads it."""
        listed_counts: list[int] = []

        def _counted_items(inputs: InputStuffSpecs) -> "list[tuple[str, StuffSpec]]":
            listed_counts.append(len(inputs.root))
            return list(inputs.root.items())

        mocker.patch.object(InputStuffSpecs, "items", new=property(_counted_items))
        nb_listed_by_nb_notes: dict[int, int] = {}
        for nb_notes in (50, 100):
            listed_counts.clear()
            sequences = _load_sequences(mthds_content=_notes_bundle(nb_notes=nb_notes), library_id=load_empty_library())
            nb_listed_by_nb_notes[nb_notes] = sum(listed_counts)

            needed_inputs = sequences["read_notes"].needed_inputs().root
            assert len(needed_inputs) == nb_notes
            assert {needed_spec.concept.concept_ref for needed_spec in needed_inputs.values()} == {"native.Text"}

        assert nb_listed_by_nb_notes[50] > 0
        assert nb_listed_by_nb_notes[100] <= 2 * nb_listed_by_nb_notes[50]

    def test_the_fields_of_a_concept_are_read_once_for_all_the_bindings(self, load_empty_library: Callable[[], str], mocker: MockerFixture) -> None:
        """Two sequences bind fields of one structure, one of them through a concept refining it, and each field is read once."""
        field_reader_spy = mocker.spy(binding_concept_resolvers, "_walkable_field_from_blueprint")

        sequences = _load_sequences(mthds_content=_PARCEL_BUNDLE, library_id=load_empty_library())

        for sequence in sequences.values():
            bound_specs = sequence.build_typed_flow().binding_specs
            assert [bound_specs[index].concept.concept_ref for index in range(2)] == ["native.Number", "native.Text"]
        assert sorted(call.kwargs["name"] for call in field_reader_spy.call_args_list) == ["label", "sender", "weight"]

    def test_a_concept_replaced_in_the_library_is_read_again(self, load_empty_library: Callable[[], str]) -> None:
        """Once a concept of another structure stands under the same name, the bindings of both sequences follow it."""
        sequences = _load_sequences(mthds_content=_PARCEL_BUNDLE, library_id=load_empty_library())
        concept_library = get_concept_library()
        parcel = concept_library.get_required_concept(concept_ref="depot_labels.Parcel")
        assert parcel.declared_structure is not None
        numbered_label = ConceptStructureBlueprint(
            description="The number on the label", type=ConceptStructureBlueprintFieldType.NUMBER, required=True
        )

        concept_library.remove_concepts_by_concept_refs(concept_refs=[parcel.concept_ref])
        concept_library.add_new_concept(
            concept=parcel.model_copy(update={"declared_structure": {**parcel.declared_structure, "label": numbered_label}})
        )

        for sequence in sequences.values():
            assert sequence.build_typed_flow().binding_specs[1].concept.concept_ref == "native.Number"
