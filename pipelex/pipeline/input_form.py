"""Per-pipe input-form descriptors (`input_form`) for the validate surfaces.

This is the reference derivation of the MTHDS input-form descriptor (spec:
`conformance/specs/mthds-input-form-descriptor.md`, in the `conformance` repo beside the tests that
verify it): for each loaded pipe, an ordered list of field descriptors a renderer can turn into a
fill-in form with no schema heuristics, no hardcoded concept tables, and no description matching.
It is keyed by the same namespaced `pipe_ref` set as `pipe_io_contracts` — both are built from the
same loaded pipes, so the key spaces are equal by construction.

**The wire shapes belong to the standard, not to this engine.** `FieldKind`, the per-kind field
models, their two unions and `PipeInputFormDescriptor` are the models of
`mthds.protocol.input_form`, mirroring the standard's `input-form-descriptor` page; they are
imported and re-exported here so this module keeps its callers, and this engine holds no second
declaration of them. The union a node belongs to is decided by its position, not by its content:
every named position holds an `InputFormField`, while a `list`'s `item` holds the nameless
`InputFormItem`, whose per-kind models declare no `name` at all. What stays here is the
derivation: how an authored library becomes a descriptor. Because a node's kind IS its model, the deriver constructs the per-kind model rather
than passing a `kind`, and the models' own parse-time invariants — the closed shapes, the rule
that `presence` and `gating` are stated on every top-level field and nowhere below it, the rule
that a fixed `item_count` is at least two — gate this emission at derivation time rather than on
the wire.

The descriptor is derived from **authored facts, never from the emitted JSON Schema**. Two fact
sources feed it:

- **Slot facts** come from the loaded pipes' `StuffSpec`s: authored input order, the three-valued
  presence marker (`plain` / `optional` / `force`), and the multiplicity including a fixed `[N]`
  count. `required` and `gating` are derived here, per the spec's stated rule.
- **Concept facts** come from the *qualified* library crate built from the parsed blueprints —
  qualified, not normalized, because normalization flattens in-crate refinement and the descriptor
  must report the `refines` chain as a list. Authored concepts contribute their description,
  refinement links and structure fields (defaults, choices, required-ness, nested concept refs —
  everything the schema projection loses); native concepts contribute their pinned blueprints;
  class-backed concepts (`structure = "ClassName"`) are reflected from the class registry.

The derivation is total: a node that cannot be mapped honestly reports `kind: "unknown"`, the
renderer's raw escape hatch against the sibling `json_schema`. So does every concept or class reached once a
derivation holds `[interpreter.method_limits] max_shape_description_nodes` nodes, counting a shared node at every place
it is held: a concept whose fields each hold several fields of the next one describes a tree that multiplies at every
level, and the descriptor is a tree. Call it inside the validation
library's window, beside `build_pipe_io_contracts`: class-backed reflection reads the class
registry, and bundle-defined classes are only reliably current while their library is loaded.
"""

from collections.abc import Callable, Mapping, Sequence
from enum import StrEnum
from typing import Any, NamedTuple, cast, get_origin

from annotated_types import Ge, Gt, Le, Lt, MaxLen, MinLen
from mthds.protocol.file_formats import FileFormat
from mthds.protocol.input_form import (
    Aggregate,
    AudioField,
    AudioItem,
    BooleanField,
    BooleanItem,
    ContractFormat,
    DateField,
    DateItem,
    DocumentField,
    DocumentItem,
    EnumField,
    EnumItem,
    FieldKind,
    FileValuedItemBase,
    ImageField,
    ImageItem,
    InputForm,
    InputFormField,
    InputFormItem,
    InputFormItemBase,
    ListField,
    ListItem,
    NumberField,
    NumberItem,
    ObjectField,
    ObjectItem,
    OptionTone,
    PipeInputFormDescriptor,
    ProseField,
    ProseItem,
    TextField,
    TextItem,
    TextValuedItemBase,
    UnknownField,
    UnknownItem,
)
from mthds.protocol.input_form import ChoiceOption as DescriptorChoiceOption
from mthds.protocol.output_form import OutputForm, PipeOutputFormDescriptor
from pydantic import BaseModel, TypeAdapter
from pydantic.fields import FieldInfo
from pydantic_core import PydanticUndefined

from pipelex.config import get_config
from pipelex.core.concepts.annotation_shapes import (
    is_number_union,
    is_union,
    list_item_annotation,
    native_code_for_content_class,
    root_annotation_of,
    scalar_field_type,
    strip_optional,
)
from pipelex.core.concepts.choice_options import ChoiceOptionTable, ChoiceOptionValue, choice_values, options_carry_words
from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.concept_blueprint import ConceptBlueprint, ConceptStructureBlueprintType
from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint, ConceptStructureBlueprintFieldType
from pipelex.core.concepts.native.concept_native import NativeConceptCode, is_file_valued_native
from pipelex.core.concepts.native.pinned_blueprints import make_pinned_native_value_blueprint
from pipelex.core.concepts.published_shape import published_fields
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.pipes.variable_multiplicity import fixed_item_count
from pipelex.core.qualified_ref import QualifiedRef
from pipelex.interpreter_hub import get_concept_library, get_current_library, get_library_manager
from pipelex.language.contract_facts import ContractFactKey, json_example
from pipelex.language.intent_hints import HintSiteValueKind, IntentWord, applicable_intent, merge_hints
from pipelex.libraries.concept_value_kinds import held_key_of_refined
from pipelex.libraries.crate_qualification import QualifiedCrateContent, qualify_crate
from pipelex.libraries.library_crate_factory import LibraryCrateFactory
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
from pipelex.pipe_machinery.pipe_blueprint import InputSlotBlueprint
from pipelex.system.registries.class_registry_access import get_class_registry
from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work, is_work_policy_askable
from pipelex.tools.misc.json_size import NO_JSON, JsonSize, json_size_of
from pipelex.tools.misc.path_scoped_memo import PathScopedMemo

__all__ = [
    "BooleanField",
    "BooleanItem",
    "DateField",
    "DateItem",
    "AudioField",
    "AudioItem",
    "DocumentField",
    "DocumentItem",
    "EnumField",
    "EnumItem",
    "FieldKind",
    "ImageField",
    "ImageItem",
    "InputForm",
    "InputFormDeriver",
    "InputFormField",
    "InputFormItem",
    "InputFormItemBase",
    "ListField",
    "ListItem",
    "NumberField",
    "NumberItem",
    "ObjectField",
    "ObjectItem",
    "OutputForm",
    "PipeInputFormDescriptor",
    "PipeOutputFormDescriptor",
    "ProseField",
    "ProseItem",
    "TextField",
    "TextItem",
    "TextValuedItemBase",
    "UnknownField",
    "UnknownItem",
    "build_input_form",
    "build_output_form",
    "qualify_current_library_crate",
]


_OUTPUT_NODE_NAME = "output"
"""The `name` an output node carries.

An input's name is authored by the method; an output has none. The node type requires one
because it is the named half of the union — the nameless half is what a `list`'s `item`
holds — so a producer must state something, and the standard fixes this. Nothing displays
it: a result is labelled by its concept, a list entry by its index, exactly as the
input-form page already rules for list items. It is an address, not a label.
"""


def build_input_form(pipes: Sequence[PipeAbstract], *, qualified_crate: QualifiedCrateContent | None = None) -> InputForm:
    """Derive the `input_form` descriptors of loaded pipes from the authored blueprints of the current library.

    Works on any loaded `PipeAbstract`, `PipeSignature` placeholders included, iterating exactly
    as `build_pipe_io_contracts` does so the two artifacts share one key set. Must run while the
    validation library is still loaded (see the module docstring): the authored facts are the
    library's accumulated crate, which covers the validated bundle and every `library_dirs`
    bundle loaded beside it, so a concept from a library dir is derived exactly like a local one.

    Args:
        pipes: The loaded pipes to describe (typically `ValidateBundleResult.pipes`).
        qualified_crate: The current library's already-qualified crate, when the caller holds one.
            Qualification is a whole-crate walk, and a caller that runs several artifacts over the
            same window (the advisory-warnings collector) would otherwise pay for it twice. Omit it
            and the crate is read and qualified here, as before.

    Returns:
        `pipe_ref` → `PipeInputFormDescriptor` for every given pipe.

    Raises:
        WorkRefusedError: The work policy refuses the descriptors the pipes call for.
    """
    qualified = qualified_crate if qualified_crate is not None else qualify_current_library_crate()
    deriver = InputFormDeriver(
        concepts=qualified.concepts,
        position=FormPosition.INPUT,
        node_budget=_shape_description_node_budget(),
        held_concept_of=get_concept_library().get_optional_concept,
    )
    form_work = _FormWork()
    input_form: InputForm = {}
    for pipe in pipes:
        # Slot hints come from the qualified blueprint, beside the concepts the derivation reads from
        # it. The runtime spec carries them too, but only for the run's graph (D12), so the form does
        # not depend on it. A pipe with no blueprint in the crate (the fallback path) derives with no hints.
        blueprint = qualified.pipes.get(pipe.pipe_ref)
        blueprint_inputs: Mapping[str, str | InputSlotBlueprint] = blueprint.inputs if blueprint is not None and blueprint.inputs else {}
        fields: list[InputFormField] = []
        for var_name, stuff_spec in pipe.inputs.root.items():
            slot_value = blueprint_inputs.get(var_name)
            fields.append(
                deriver.derive_slot(
                    name=var_name,
                    stuff_spec=stuff_spec,
                    slot_hints=_slot_hints_of(slot_value),
                    slot=slot_value if isinstance(slot_value, InputSlotBlueprint) else None,
                )
            )
        form_work.before_keeping(nodes=fields)
        input_form[pipe.pipe_ref] = PipeInputFormDescriptor(fields=fields)
    return input_form


def build_output_form(pipes: Sequence[PipeAbstract], *, qualified_crate: QualifiedCrateContent | None = None) -> OutputForm:
    """Derive the `output_form` descriptors of loaded pipes — what each pipe RESOLVES TO, described.

    The twin of `build_input_form`, iterating the same pipes in the same order so all three
    validate artifacts share one key set, and reusing the same derivation told its position: an
    output is a concept ref exactly like an input is, so its kinds, its nesting and its constraints
    are the same questions with the same answers, except for `YesNo`, which the output position
    states as an `object` carrying its probability where the input position takes the bare boolean.
    `derive_concept` is the entry point that describes a concept on its own,
    which is precisely what an output is — a node belonging to no slot. It is not a new code path
    either: it is what runs for every nested concept field of every input.

    Two things this does that `derive_slot` does for an input, and one it deliberately does not.

    It performs the **plural wrap**, because plurality is not on the concept: `concept_ref` is the
    element with the multiplicity suffix stripped, on both sides of the contract, so a `Concept[]`
    output must become a `list` node whose `item` is the element. `derive_slot` knows the slot's
    multiplicity and does this; `derive_concept` describes a concept alone and cannot. Skipping it
    fails silently — the descriptor would say one item where a run produces many — so it is here,
    read off `pipe.output.multiplicity`, the same source the contract's `multiplicity` comes from.

    It names the node `output`. An input's name is authored; an output has none, and the node type
    requires one because it is the named half of the union. Nothing reads it: a result is labelled
    by its concept and a list entry by its index.

    It stamps **no slot facts**. `presence` and `gating` are facts of an input slot — `!` may not
    appear on an output, `?` is stated by the contract's `optional`, and nothing waits on a result.
    Both members are optional on the node for exactly this reason, and
    `PipeOutputFormDescriptor` rejects a producer that fills them in anyway.

    Args:
        pipes: The loaded pipes to describe (typically `ValidateBundleResult.pipes`).
        qualified_crate: The current library's already-qualified crate, when the caller holds one —
            the same optimisation, and the same reason, as `build_input_form`.

    Returns:
        `pipe_ref` → `PipeOutputFormDescriptor` for every given pipe.

    Raises:
        WorkRefusedError: The work policy refuses the descriptors the pipes call for.
    """
    qualified = qualified_crate if qualified_crate is not None else qualify_current_library_crate()
    deriver = InputFormDeriver(
        concepts=qualified.concepts,
        position=FormPosition.OUTPUT,
        node_budget=_shape_description_node_budget(),
        held_concept_of=get_concept_library().get_optional_concept,
    )
    form_work = _FormWork()
    output_form: OutputForm = {}
    for pipe in pipes:
        node = deriver.derive_concept(name=_OUTPUT_NODE_NAME, concept_ref=pipe.output.concept.concept_ref)
        if pipe.output.is_multiple():
            node = ListField(
                name=_OUTPUT_NODE_NAME,
                concept_ref=node.concept_ref,
                refines=node.refines,
                description=node.description,
                required=True,
                hints=node.hints,
                item=_as_list_item(node=node),
                item_count=fixed_item_count(multiplicity=pipe.output.multiplicity),
                optional_items=pipe.output.optional_items,
            )
        form_work.before_keeping(nodes=[node])
        output_form[pipe.pipe_ref] = PipeOutputFormDescriptor(field=node)
    return output_form


class _FormWork:
    """What the descriptors of a method's pipes come to once written out, stated to the work policy.

    In memory, the pipes reaching one concept share its node. A descriptor is a tree, though, so its JSON writes the node
    and its texts again at every place holding it, which the deriver's node budget bounds only in nodes. The pipes'
    descriptors are therefore asked about while they are shared, before anything writes them.
    """

    def __init__(self) -> None:
        self._size = NO_JSON
        # By `id`, the size of each measured node with every node below it, beside the node, which keeps its `id` from being
        # reused while the pipes are described.
        self._node_sizes: dict[int, tuple[JsonSize, InputFormItemBase]] = {}

    def before_keeping(self, *, nodes: Sequence[InputFormItemBase]) -> None:
        """Say that a pipe's descriptor holds these nodes.

        Raises:
            WorkRefusedError: The work policy refuses what the pipes' descriptors write in all, these nodes included.
        """
        if not nodes or not is_work_policy_askable():
            return
        for node in nodes:
            self._size = self._size.plus(other=self._size_of(node=node))
        check_work(place=WorkPlace.PIPE_FORMS, amounts={WorkMeasure.ITEMS: self._size.values, WorkMeasure.CHARACTERS: self._size.characters})

    def _size_of(self, *, node: InputFormItemBase) -> JsonSize:
        measured = self._node_sizes.get(id(node))
        if measured is not None:
            return measured[0]
        size = json_size_of(value=node.model_dump(mode="json", exclude={"fields", "item"}, exclude_none=True))
        if isinstance(node, ObjectItem):
            for field in node.fields:
                size = size.plus(other=self._size_of(node=field))
        elif isinstance(node, ListItem):
            size = size.plus(other=self._size_of(node=node.item))
        self._node_sizes[id(node)] = (size, node)
        return size


def qualify_current_library_crate() -> QualifiedCrateContent:
    """The current library's accumulated crate, qualified — empty when the library holds none.

    The single place that knows how to reach the authored facts of the open validation window, so
    the artifacts derived from them (the descriptors, the advisory lints) cannot read different
    facts. Requires a current library, like every other artifact built inside the window; a library
    that accumulated no blueprints yields an empty crate, from which every consumer derives nothing.
    """
    crate = get_library_manager().get_crate(library_id=get_current_library()) or LibraryCrateFactory.make_from_blueprints([])
    return qualify_crate(crate)


def _shape_description_node_budget() -> int:
    """The most nodes one derivation of a method's form descriptors holds (`InputFormDeriver`)."""
    return get_config().interpreter.method_limits.max_shape_description_nodes


def _slot_hints_of(slot_value: "str | InputSlotBlueprint | None") -> dict[str, str] | None:
    """The authored hints of an input-slot value; only the expanded table form carries any."""
    return slot_value.hints if isinstance(slot_value, InputSlotBlueprint) else None


class FormPosition(StrEnum):
    """Which side of a pipe a deriver describes.

    The standard reads one native differently by position: a caller supplies a `YesNo` as its bare
    verdict, so the input-form descriptor states it as a `boolean`, while a producer may report a
    probability beside the verdict, so the output-form descriptor states it as an `object` carrying
    `yes_no` and `probability`, at every depth of an output node. It is one derivation reading a
    different row of the native table, never a second derivation, and `YesNo` is the only native
    whose row differs.
    """

    INPUT = "input"
    OUTPUT = "output"


class _ConceptNodeKey(NamedTuple):
    """The memo key of a concept's node, which every field typed with that concept shares, its name aside."""

    concept_ref: str


class _ClassFieldsKey(NamedTuple):
    """The memo key of a reflected class's field nodes, which every field typed with that class shares."""

    structure_class: type[BaseModel]


class _HeldFileConcept(NamedTuple):
    """A dependency package's file concept, as the library holds it."""

    native_code: NativeConceptCode
    description: str
    chain: list[str]
    """The keys its refinement chain walks, the native last."""
    file_formats: list[str] | None
    """Its effective file formats, as its package's load resolved them along `refines`."""


class InputFormDeriver:
    """Derives field descriptors over one qualified crate's concepts (`QualifiedCrateContent.concepts`).

    A concept, or a reflected class, that several fields reference is derived once per deriver and its node reused
    (`PathScopedMemo`): the walk's only guard is the path of concepts and classes it is inside, so without the memo a
    concept reached along several paths would be derived again for each of them, and a few concepts that each reference
    the next one several times would make the derivation multiply at every level. A reused node is the same node, under
    the name of the field that reaches it, so the descriptor is exactly the one a derivation without the memo produces.

    The descriptor is a tree, though, which holds a reused node again at every place that reaches it, so the deriver
    counts the nodes it places, a reused node with every node below it, against `node_budget`. A concept or a reflected
    class that would take the count past it is placed as `unknown` (`_fits_budget`), and so is every concept or class
    reached after that, whatever the slot or the pipe (`_may_start`): the nodes it describes stay within the budget, each
    further one standing as one `unknown` node, and a derivation that stays within it is unchanged.
    """

    def __init__(
        self,
        *,
        concepts: dict[str, ConceptBlueprint | str],
        position: FormPosition,
        node_budget: int,
        held_concept_of: Callable[[str], Concept | None] | None = None,
    ) -> None:
        """Set the deriver over one qualified crate's concepts.

        Args:
            concepts: The qualified crate's concepts, by qualified ref.
            position: Whether the descriptors describe inputs or outputs.
            node_budget: The most nodes the descriptors place.
            held_concept_of: The concept the library holds under a key, for a dependency package's concept the crate does
                not hold (`alias->domain.Code`): such a concept is read as its package's load resolved it, never as a
                host concept of the same `domain.Code`. `None` reads no held concept.
        """
        self._concepts = concepts
        self._held_concept_of = held_concept_of
        self._position = position
        self._memo: PathScopedMemo[_ConceptNodeKey | _ClassFieldsKey, InputFormField | list[InputFormField]] = PathScopedMemo()
        self._node_budget = node_budget
        self._placed_nodes = 0
        self._budget_spent = False
        # By `id`, the number of nodes each counted node holds, itself and every node below it, beside the node, which
        # keeps its `id` from being reused while the deriver lives.
        self._node_counts: dict[int, tuple[int, InputFormItemBase]] = {}

    # ---- Node budget ------------------------------------------------------------------------------

    def _node_count(self, *, node: InputFormItemBase) -> int:
        """The nodes `node` holds in the descriptor, itself and every node below it, each counted once per place it is held."""
        counted = self._node_counts.get(id(node))
        if counted is not None and counted[1] is node:
            return counted[0]
        count = 1
        if isinstance(node, ObjectItem):
            count += sum(self._node_count(node=field) for field in node.fields)
        elif isinstance(node, ListItem):
            count += self._node_count(node=node.item)
        self._node_counts[id(node)] = (count, node)
        return count

    def _fits_budget(self, *, placed_before: int, node_count: int) -> bool:
        """Whether nodes counting `node_count`, placed where `placed_before` nodes were placed, keep within the budget.

        The nodes are counted as placed when they fit, and the `unknown` node standing for them when they do not. Whatever a
        computation of them placed below them is counted again within `node_count`, so the count restarts from
        `placed_before`.
        """
        if placed_before + node_count > self._node_budget:
            self._placed_nodes = placed_before + 1
            self._budget_spent = True
            return False
        self._placed_nodes = placed_before + node_count
        return True

    def _may_start(self, *, placed_before: int) -> bool:
        """Whether a node reached now may be described: never once nodes were turned away (`_fits_budget`), so that
        every node reached after that is the `unknown` node standing for it, and otherwise when its own node fits.

        Nodes already being described when the budget turned one away are still described around it, within the budget.
        """
        if self._budget_spent:
            self._placed_nodes = placed_before + 1
            return False
        return self._fits_budget(placed_before=placed_before, node_count=1)

    # ---- Pipe slots -------------------------------------------------------------------------------

    def derive_slot(
        self,
        *,
        name: str,
        stuff_spec: StuffSpec,
        slot_hints: dict[str, str] | None = None,
        slot: InputSlotBlueprint | None = None,
    ) -> InputFormField:
        """A top-level field: the concept node, list-wrapped when multiple, stamped with slot facts.

        `slot_hints` are the slot's authored hints from the qualified blueprint; the site-over-concept
        merge happens here (the concept node already carries the concept's effective hints). `slot` is
        the expanded slot table, whose description replaces the concept's (L-261107-df1c70), whose
        contract facts are stated on the value node (a plural slot's `item`), and whose `choices` make
        a text-valued node an `enum`.
        """
        node = self._concept_node(name=name, concept_ref=stuff_spec.concept.concept_ref, seen=frozenset())
        if slot is not None:
            node = _with_slot_meaning(node=node, slot=slot)
        effective_hints = merge_hints([node.hints, slot_hints])
        if stuff_spec.is_multiple():
            item_count = fixed_item_count(multiplicity=stuff_spec.multiplicity)
            # A plural slot's merged hints ride the `list` node AND its `item` (the `concept_ref`
            # duplication precedent): applicability is judged per item, and a renderer reading
            # either node finds the same answer.
            node = ListField(
                name=name,
                concept_ref=node.concept_ref,
                refines=node.refines,
                description=node.description,
                required=True,
                hints=effective_hints,
                item=_as_list_item(node=_with_effective_hints(node=node, hints=effective_hints)),
                item_count=item_count,
                optional_items=stuff_spec.optional_items,
            )
        else:
            node = _with_effective_hints(node=node, hints=effective_hints)
        presence = stuff_spec.presence
        required = not presence.is_optional
        gating = required and not (isinstance(node, ListField) and node.item_count is None)
        return node.model_copy(update={"presence": presence.as_input_presence(), "required": required, "gating": gating})

    # ---- Concept nodes ----------------------------------------------------------------------------

    def derive_concept(self, *, name: str, concept_ref: str) -> InputFormField:
        """The descriptor of a concept-typed node on its own, with no pipe-slot facts."""
        node = self._concept_node(name=name, concept_ref=concept_ref, seen=frozenset())
        return _with_effective_hints(node=node, hints=node.hints)

    def _concept_node(self, *, name: str, concept_ref: str, seen: frozenset[str]) -> InputFormField:
        """The descriptor of a concept-typed node (no slot facts); `seen` is the concept-ref path."""
        self._memo.touch(node=concept_ref)
        if concept_ref in seen:
            return _unknown_node(name=name, concept_ref=concept_ref)
        placed_before = self._placed_nodes
        if not self._may_start(placed_before=placed_before):
            return _unknown_node(name=name, concept_ref=concept_ref)
        node = self._memo.recall_or_compute(
            key=_ConceptNodeKey(concept_ref=concept_ref),
            path=seen,
            compute=lambda: self._derive_concept_node(name=name, concept_ref=concept_ref, seen=seen | {concept_ref}),
        )
        if isinstance(node, list):
            msg = f"The memo of the input-form derivation held field nodes where the node of concept '{concept_ref}' belongs"
            raise TypeError(msg)
        if not self._fits_budget(placed_before=placed_before, node_count=self._node_count(node=node)):
            return _unknown_node(name=name, concept_ref=concept_ref)
        return node if node.name == name else node.model_copy(update={"name": name})

    def _derive_concept_node(self, *, name: str, concept_ref: str, seen: frozenset[str]) -> InputFormField:
        """The node `_concept_node` reuses for every field typed with this concept; `seen` already holds `concept_ref`."""
        if NativeConceptCode.is_native_concept_ref_or_code(concept_ref_or_code=concept_ref):
            native_ref = NativeConceptCode.get_validated_native_concept_ref(concept_ref_or_code=concept_ref)
            return self._native_node(name=name, native_code=_native_code_of(native_ref=native_ref), seen=seen)
        entry = self._concepts.get(concept_ref)
        if entry is None:
            # A dependency package's file concept is read from the concept its package's load resolved: its native and its
            # effective file formats.
            if (held_file := self._held_file_concept(concept_ref=concept_ref)) is not None:
                node = self._native_node(
                    name=name,
                    native_code=held_file.native_code,
                    concept_ref=concept_ref,
                    description=held_file.description,
                    refines=held_file.chain or None,
                    seen=seen,
                )
                return _with_file_formats(node=node, file_formats=held_file.file_formats)
            # Not in the crate: no authored fact to read, so the honest answer is the raw escape hatch.
            return _unknown_node(name=name, concept_ref=concept_ref)
        if isinstance(entry, str):
            return _prose_promoted_node(name=name, concept_ref=concept_ref, description=entry, chain=[])
        return self._blueprint_node(name=name, concept_ref=concept_ref, blueprint=entry, seen=seen)

    def _blueprint_node(self, *, name: str, concept_ref: str, blueprint: ConceptBlueprint, seen: frozenset[str]) -> InputFormField:
        chain = self._refines_chain(concept_ref=concept_ref)
        node = self._blueprint_node_for_chain(name=name, concept_ref=concept_ref, blueprint=blueprint, chain=chain, seen=seen)
        if blueprint.unit is not None and isinstance(node, NumberItem):
            # The qualified crate carries a concept's unit inherited along refinement, so this is the concept's effective
            # unit, which a field's or a slot's own `unit` replaces when the site states one (`_with_contract_facts`).
            node = node.model_copy(update={"unit": blueprint.unit})
        # Likewise its effective file formats, the nearest list along refinement, which a field's or a slot's own list replaces.
        node = _with_file_formats(node=node, file_formats=self._effective_file_formats(concept_ref=concept_ref, chain=chain))
        # The concept's effective hints: its refinement chain merged nearer-wins, computed with the
        # same `_refines_chain` walk the structure merge uses. Carried on the node WITHOUT feeding
        # `kind` yet: this node may still receive a site layer (a slot's or a field's hints), and
        # the kind flip must read the final merge — see `_with_effective_hints` at the terminals.
        effective_hints = self._effective_hints(concept_ref=concept_ref, chain=chain)
        return node.model_copy(update={"hints": effective_hints}) if effective_hints else node

    def _effective_hints(self, *, concept_ref: str, chain: list[str]) -> dict[str, str] | None:
        """The concept's effective hints along its refinement chain (natives contribute nothing)."""
        layers: list[dict[str, str] | None] = []
        for ref in [*reversed(chain), concept_ref]:
            entry = self._concepts.get(ref)
            if isinstance(entry, ConceptBlueprint):
                layers.append(entry.hints)
        return merge_hints(layers)

    def _held_file_concept(self, *, concept_ref: str) -> "_HeldFileConcept | None":
        """A dependency package's concept the library holds under `concept_ref`, when it holds a file: the native its chain
        reaches and its effective file formats, as its package's load resolved them. `None` for any other concept, a bare
        `domain.Code` included, which a host concept of the same ref could answer.
        """
        if self._held_concept_of is None or not QualifiedRef.has_cross_package_prefix(concept_ref):
            return None
        held_concept = self._held_concept_of(concept_ref)
        if held_concept is None:
            return None
        chain: list[str] = []
        current_key, current = concept_ref, held_concept
        while current.refines:
            next_key = held_key_of_refined(refines=current.refines, from_key=current_key)
            if next_key in chain or next_key == concept_ref:
                return None
            chain.append(next_key)
            if NativeConceptCode.is_native_concept_ref_or_code(concept_ref_or_code=next_key):
                native_ref = NativeConceptCode.get_validated_native_concept_ref(concept_ref_or_code=next_key)
                if not is_file_valued_native(native_ref=native_ref):
                    return None
                file_formats = held_concept.meaning_facts.file_formats if held_concept.meaning_facts is not None else None
                return _HeldFileConcept(
                    native_code=_native_code_of(native_ref=native_ref),
                    description=held_concept.description,
                    chain=chain,
                    file_formats=file_formats,
                )
            next_concept = self._held_concept_of(next_key)
            if next_concept is None:
                return None
            current_key, current = next_key, next_concept
        return None

    def _effective_file_formats(self, *, concept_ref: str, chain: list[str]) -> list[str] | None:
        """The concept's effective file formats: its own list, else the nearest one along its refinement chain.

        The qualified crate keeps refinement unflattened, so the walk is done here, with the chain the structure merge
        reads; a list is inherited whole and never merged (spec: mthds-format.md, "File Formats").
        """
        for ref in [concept_ref, *chain]:
            entry = self._concepts.get(ref)
            if isinstance(entry, ConceptBlueprint) and entry.file_formats is not None:
                return entry.file_formats
        return None

    def _blueprint_node_for_chain(
        self, *, name: str, concept_ref: str, blueprint: ConceptBlueprint, chain: list[str], seen: frozenset[str]
    ) -> InputFormField:
        refines = chain or None
        merged_structure = self._merged_structure(concept_ref=concept_ref, chain=chain)
        if merged_structure is not None:
            fields = [self._structure_field(name=field_name, field=field, seen=seen) for field_name, field in merged_structure.items()]
            return ObjectField(
                name=name,
                concept_ref=concept_ref,
                refines=refines,
                description=blueprint.description,
                required=True,
                fields=fields,
            )
        class_name = self._first_class_structure(concept_ref=concept_ref, chain=chain)
        if class_name is not None:
            return self._class_backed_node(
                name=name, concept_ref=concept_ref, class_name=class_name, description=blueprint.description, refines=refines, seen=seen
            )
        if chain and NativeConceptCode.is_native_concept_ref_or_code(concept_ref_or_code=chain[-1]):
            return self._native_node(
                name=name,
                native_code=_native_code_of(native_ref=chain[-1]),
                concept_ref=concept_ref,
                description=blueprint.description,
                refines=refines,
                seen=seen,
            )
        if chain and self._concepts.get(chain[-1]) is None and (held_file := self._held_file_concept(concept_ref=chain[-1])) is not None:
            # The chain ends at a dependency package's file concept: the node is that file's, with the formats its package
            # resolved, which a nearer list of the crate replaces (`_blueprint_node`).
            node = self._native_node(
                name=name,
                native_code=held_file.native_code,
                concept_ref=concept_ref,
                description=blueprint.description,
                refines=[*chain, *held_file.chain],
                seen=seen,
            )
            return _with_file_formats(node=node, file_formats=held_file.file_formats)
        if chain and self._concepts.get(chain[-1]) is None:
            # The chain ends at a base this crate does not hold — a cross-package `alias->…` refines,
            # whose concepts live in an isolated child library and never enter the crate. The engine
            # backs such a concept with a field-less `StructuredContent` subclass, so its shape is
            # genuinely unknown: the same answer `_concept_node` gives for an absent concept.
            return _unknown_node(name=name, concept_ref=concept_ref, description=blueprint.description, refines=refines)
        return _prose_promoted_node(name=name, concept_ref=concept_ref, description=blueprint.description, chain=chain)

    def _native_node(
        self,
        *,
        name: str,
        native_code: NativeConceptCode,
        concept_ref: str | None = None,
        description: str | None = None,
        refines: list[str] | None = None,
        seen: frozenset[str],
    ) -> InputFormField:
        """The node of a native concept, or of a concept whose chain bottoms at one (identity-decided, never shape-sniffed)."""
        # A caller supplies a value itself, never the reference to a stored one, so the form reads the value's own fields.
        pinned = make_pinned_native_value_blueprint(native_code)
        node_ref = concept_ref or native_code.concept_ref
        text = description or pinned.description
        match native_code:
            case NativeConceptCode.TEXT | NativeConceptCode.MARKDOWN:
                # A Markdown input is prose too: its source is typed as text, and only the views format it.
                return ProseField(name=name, concept_ref=node_ref, refines=refines, description=text, required=True)
            case NativeConceptCode.NUMBER:
                return NumberField(name=name, concept_ref=node_ref, refines=refines, description=text, required=True, integer=False)
            case NativeConceptCode.YES_NO:
                match self._position:
                    case FormPosition.INPUT:
                        # A caller supplies the verdict alone, so the slot is the bare boolean.
                        return BooleanField(name=name, concept_ref=node_ref, refines=refines, description=text, required=True)
                    case FormPosition.OUTPUT:
                        # A producer may report a probability beside the verdict: the pinned object.
                        return self._pinned_object_node(name=name, node_ref=node_ref, refines=refines, description=text, pinned=pinned, seen=seen)
            case NativeConceptCode.TIME:
                return TextField(name=name, concept_ref=node_ref, refines=refines, description=text, required=True, format=ContractFormat.TIME)
            case NativeConceptCode.DOCUMENT:
                return DocumentField(name=name, concept_ref=node_ref, refines=refines, description=text, required=True)
            case NativeConceptCode.IMAGE:
                return ImageField(name=name, concept_ref=node_ref, refines=refines, description=text, required=True)
            case NativeConceptCode.AUDIO:
                return AudioField(name=name, concept_ref=node_ref, refines=refines, description=text, required=True)
            case (
                NativeConceptCode.TRANSCRIPT
                | NativeConceptCode.TRANSCRIPT_SEGMENT
                | NativeConceptCode.CHOICE
                | NativeConceptCode.RATING
                | NativeConceptCode.DATE
                | NativeConceptCode.HTML
                | NativeConceptCode.JSON
                | NativeConceptCode.PAGE
                | NativeConceptCode.TEXT_AND_IMAGES
                | NativeConceptCode.SEARCH_RESULT
            ):
                return self._pinned_object_node(name=name, node_ref=node_ref, refines=refines, description=text, pinned=pinned, seen=seen)
            case NativeConceptCode.DYNAMIC | NativeConceptCode.ANYTHING | NativeConceptCode.COMPOSITE:
                # The three natives that declare no pinned structure: `_pinned_structure` returns
                # None for exactly these, so there is no authored shape to expand and `unknown` states
                # that honestly. (Distinct from `NativeConceptCode.is_structureless_concept`, which is
                # about having no structure *class* and holds for `Anything` alone.) Every other
                # native belongs on an arm above — `native.JSON` sat here
                # until its pinned `json_obj` was noticed, and a template describing it as unknown
                # rendered `{}`, which `JSONContent` then refused.
                return UnknownField(name=name, concept_ref=node_ref, refines=refines, description=text, required=True)

    def _pinned_object_node(
        self, *, name: str, node_ref: str, refines: list[str] | None, description: str, pinned: ConceptBlueprint, seen: frozenset[str]
    ) -> InputFormField:
        """A native stated as an `object` over its pinned structure's fields."""
        pinned_structure = pinned.structure if isinstance(pinned.structure, dict) else {}
        return ObjectField(
            name=name,
            concept_ref=node_ref,
            refines=refines,
            description=description,
            required=True,
            fields=[self._structure_field(name=field_name, field=field, seen=seen) for field_name, field in pinned_structure.items()],
        )

    def _class_backed_node(
        self,
        *,
        name: str,
        concept_ref: str,
        class_name: str,
        description: str | None,
        refines: list[str] | None,
        seen: frozenset[str],
    ) -> InputFormField:
        """A concept whose payload is stated by a registered class.

        A native class maps by identity, a `RootModel` IS its root value, any other class is reflected.
        """
        native_code = next((code for code in NativeConceptCode if code.structure_class_name == class_name), None)
        if native_code is not None:
            return self._native_node(name=name, native_code=native_code, concept_ref=concept_ref, description=description, refines=refines, seen=seen)
        structure_class = get_class_registry().get_class(name=class_name)
        if not (isinstance(structure_class, type) and issubclass(structure_class, BaseModel)):
            return _unknown_node(name=name, concept_ref=concept_ref, description=description, refines=refines)
        if structure_class.__pydantic_root_model__:
            # A `RootModel` IS its root value on the wire at the top of a class-backed concept exactly
            # as it is one field down (`_reflected_node`): an `object` over the synthetic `root` field
            # would state a shape `model_validate` rejects, and would contradict the `json_schema`
            # derived from the same class beside it. The concept's own identity is stamped back on the
            # node it yields — including on a `list` root, whose `concept_ref` names this concept
            # rather than an element concept, there being none: a top-level field states the concept
            # it carries, and a root-valued concept IS the whole value.
            root_node = self._reflected_node(
                name=name,
                annotation=root_annotation_of(root_model_class=structure_class),
                seen=seen,
                classes_seen=frozenset({structure_class}),
            )
            return root_node.model_copy(update={"concept_ref": concept_ref, "refines": refines, "description": description or root_node.description})
        fields = self._reflected_class_fields(structure_class=structure_class, seen=seen, classes_seen=frozenset())
        if fields is None:
            return _unknown_node(name=name, concept_ref=concept_ref, description=description, refines=refines)
        return ObjectField(name=name, concept_ref=concept_ref, refines=refines, description=description, required=True, fields=fields)

    # ---- Class reflection -------------------------------------------------------------------------

    def _reflected_class_fields(
        self, *, structure_class: type[BaseModel], seen: frozenset[str], classes_seen: frozenset[type[BaseModel]]
    ) -> list[InputFormField] | None:
        """One node per field the class publishes, every annotation mapped on its own; `None` past the node budget.

        A field marked `exclude=True` has no node (`published_fields`).

        Reflection here is **partial**, deliberately unlike the native consistency probe's
        faithful-or-absent rule (`native_expansion._reflect_structure_class`): an annotation with no
        honest node makes THAT field `unknown` and leaves its siblings stated. The two answers differ
        because the purposes do — the probe is compared against a normative pinned form,
        where a plausible-looking partial answer would be the failure, whereas the descriptor is
        total by contract. Collapsing the whole payload here hid every `document` and `image`
        position under a class that one sibling annotation happened to defeat, and a consumer
        preparing inputs from the descriptor would then pass a local file path through un-uploaded.

        A class declaring no field yields no nodes, and the `object` node built over them says so
        with an empty `fields` list: a payload that demands nothing — the class-backed twin of an
        empty authored structure table, not an opaque payload.

        A class whose fields would take the descriptor past its node budget is not described (`None`), and the caller
        places an `unknown` node where its `object` node belongs, as it does for a class reached once the budget is spent.
        """
        key = _ClassFieldsKey(structure_class=structure_class)
        path: frozenset[Any] = seen | classes_seen
        # The fields are counted with the `object` node holding them, which the caller places.
        placed_before = self._placed_nodes
        if not self._may_start(placed_before=placed_before):
            return None
        fields = self._memo.recall_or_compute(
            key=key,
            path=path,
            compute=lambda: self._derive_reflected_class_fields(
                structure_class=structure_class, seen=seen, classes_seen=classes_seen | {structure_class}
            ),
        )
        if not isinstance(fields, list):
            msg = f"The memo of the input-form derivation held a single node where the fields of class '{structure_class.__name__}' belong"
            raise TypeError(msg)
        if not self._fits_budget(placed_before=placed_before, node_count=1 + sum(self._node_count(node=field) for field in fields)):
            return None
        return fields

    def _derive_reflected_class_fields(
        self, *, structure_class: type[BaseModel], seen: frozenset[str], classes_seen: frozenset[type[BaseModel]]
    ) -> list[InputFormField]:
        """The field nodes `_reflected_class_fields` reuses for every field typed with this class."""
        return [
            _with_reflected_constraints(
                node=self._reflected_field(
                    name=field_name,
                    annotation=field_info.annotation,
                    description=field_info.description or field_name,
                    seen=seen,
                    classes_seen=classes_seen,
                ),
                field_info=field_info,
            )
            for field_name, field_info in published_fields(model_class=structure_class).items()
        ]

    def _reflected_field(
        self, *, name: str, annotation: Any, description: str, seen: frozenset[str], classes_seen: frozenset[type[BaseModel]]
    ) -> InputFormField:
        """One reflected field: the annotation's node, carrying the field's own description and optionality."""
        inner, required = strip_optional(annotation=annotation)
        node = self._reflected_node(name=name, annotation=inner, seen=seen, classes_seen=classes_seen)
        return node.model_copy(update={"description": description, "required": required})

    def _reflected_node(self, *, name: str, annotation: Any, seen: frozenset[str], classes_seen: frozenset[type[BaseModel]]) -> InputFormField:
        """The node one annotation maps to, before the field's own facts are stamped on it.

        The shape questions are the blueprint reflection's own (`core/concepts/annotation_shapes.py`),
        answered in descriptor terms: a native content class is that native's node — routed through
        `_concept_node`, so the concept cycle guard covers a pinned native's own fields — a nested
        non-native model is an `object` whose fields are reflected in turn, which is what keeps a
        file-bearing field one level down visible, a `RootModel` is its root annotation's node
        because the value it accepts is the root value itself, and an annotation with no honest node
        is `unknown`.
        """
        if is_number_union(annotation=annotation):
            return NumberField(name=name, required=True, integer=False)
        if is_union(annotation=annotation):
            # A union that is neither `X | None` (already peeled) nor a number union has no single node shape.
            return _unknown_node(name=name)
        origin = get_origin(annotation)
        if origin is list:
            return self._reflected_list_node(name=name, annotation=annotation, seen=seen, classes_seen=classes_seen)
        if origin is dict:
            # A mapping with unspecified value types, exactly as a `dict` structure field reports.
            return _unknown_node(name=name)
        scalar_type = scalar_field_type(annotation=annotation)
        if scalar_type is not None:
            return _scalar_field(field_type=scalar_type, name=name, required=True)
        native_code = native_code_for_content_class(annotation=annotation)
        if native_code is not None:
            return self._concept_node(name=name, concept_ref=native_code.concept_ref, seen=seen)
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            self._memo.touch(node=annotation)
        if isinstance(annotation, type) and issubclass(annotation, BaseModel) and annotation not in classes_seen:
            # A nested model already on the path would recurse forever; the revisit is `unknown`,
            # the same answer the concept walk gives a concept ref it has already seen.
            nested_class: type[BaseModel] = annotation
            deeper: frozenset[type[BaseModel]] = classes_seen | {nested_class}
            if nested_class.__pydantic_root_model__:
                # A `RootModel` IS its root value on the wire, so its node is the root annotation's:
                # an `object` over the synthetic `root` field would state a shape `model_validate` rejects.
                return self._reflected_node(name=name, annotation=root_annotation_of(root_model_class=nested_class), seen=seen, classes_seen=deeper)
            fields = self._reflected_class_fields(structure_class=nested_class, seen=seen, classes_seen=classes_seen)
            if fields is None:
                return _unknown_node(name=name)
            return ObjectField(name=name, required=True, fields=fields)
        return _unknown_node(name=name)

    def _reflected_list_node(self, *, name: str, annotation: Any, seen: frozenset[str], classes_seen: frozenset[type[BaseModel]]) -> InputFormField:
        """A reflected `list[X]`: the element node derived one layer down and carried in `item`."""
        item_annotation = list_item_annotation(annotation=annotation)
        item = (
            _unknown_node(name=name)
            if item_annotation is None
            else self._reflected_node(name=name, annotation=item_annotation, seen=seen, classes_seen=classes_seen)
        )
        return ListField(name=name, concept_ref=item.concept_ref, refines=item.refines, required=True, item=_as_list_item(node=item))

    # ---- Crate walks ------------------------------------------------------------------------------

    def _refines_chain(self, *, concept_ref: str) -> list[str]:
        """The authored refinement links, immediate parent first, walked to the end (a native link ends it)."""
        chain: list[str] = []
        visited = {concept_ref}
        current = self._concepts.get(concept_ref)
        while isinstance(current, ConceptBlueprint) and current.refines:
            link = current.refines
            if link in visited:
                break
            chain.append(link)
            visited.add(link)
            if NativeConceptCode.is_native_concept_ref_or_code(concept_ref_or_code=link):
                break
            current = self._concepts.get(link)
        return chain

    def _merged_structure(self, *, concept_ref: str, chain: list[str]) -> dict[str, ConceptStructureBlueprintType] | None:
        """The authored structure fields along the chain, base fields first, a refining concept overriding its parents'.

        `None` when no concept along the chain authors a structure table at all; `{}` when one does and
        that table is empty. The distinction is the engine's own: `ConceptFactory` branches on
        `structure is not None`, so an authored-but-empty table is backed by a field-less structured
        model with an empty object schema — not by `TextContent`. Testing truthiness here would report
        that concept as `prose`, contradicting the object schema the engine emits beside it.
        """
        merged: dict[str, ConceptStructureBlueprintType] | None = None
        for ref in [*reversed(chain), concept_ref]:
            entry = self._concepts.get(ref)
            if isinstance(entry, ConceptBlueprint) and isinstance(entry.structure, dict):
                merged = {**(merged or {}), **entry.structure}
        return merged

    def _first_class_structure(self, *, concept_ref: str, chain: list[str]) -> str | None:
        for ref in [concept_ref, *chain]:
            entry = self._concepts.get(ref)
            if isinstance(entry, ConceptBlueprint) and isinstance(entry.structure, str):
                return entry.structure
        return None

    # ---- Structure fields -------------------------------------------------------------------------

    def _structure_field(self, *, name: str, field: ConceptStructureBlueprintType, seen: frozenset[str]) -> InputFormField:
        """A nested field from its structure blueprint: authored facts only, never slot facts.

        A field is a terminal hint site: the field's own hints merge over the referenced concept's
        effective hints (concept-typed and concept-item fields only — scalar fields have no concept
        layer), and the final merge is stamped here, feeding `kind` where applicable.
        """
        if isinstance(field, str):
            # The shorthand `field = "description"` form declares a required text field.
            return TextField(name=name, description=field, required=True)
        if field.choices:
            enum_node = EnumField(
                name=name,
                description=field.description,
                required=field.required,
                choices=choice_values(options=field.choices),
                options=descriptor_options(options=field.choices),
                default_value=field.default_value,
            )
            return _with_effective_hints(node=enum_node, hints=field.hints)
        match field.type:
            case ConceptStructureBlueprintFieldType.CONCEPT:
                if field.concept_ref is None:
                    return _unknown_node(name=name, description=field.description, required=field.required)
                node = self._concept_node(name=name, concept_ref=field.concept_ref, seen=seen)
                node = _with_effective_hints(node=node, hints=merge_hints([node.hints, field.hints]))
                node = _with_contract_facts(node=node, facts=field.contract_facts)
                node = _with_file_formats(node=node, file_formats=field.file_formats)
                return node.model_copy(update={"description": field.description, "required": field.required})
            case ConceptStructureBlueprintFieldType.LIST:
                item = self._list_item(name=name, field=field, seen=seen)
                # The merged hints ride the `list` node AND its `item` (the `concept_ref`
                # duplication precedent); a concept item already carries its concept layer.
                effective_hints = merge_hints([item.hints, field.hints])
                return ListField(
                    name=name,
                    concept_ref=item.concept_ref,
                    refines=item.refines,
                    description=field.description,
                    required=field.required,
                    default_value=field.default_value,
                    hints=effective_hints,
                    item=_as_list_item(node=_with_effective_hints(node=item, hints=effective_hints)),
                )
            case ConceptStructureBlueprintFieldType.DICT | None:
                unknown = _unknown_node(name=name, description=field.description, required=field.required, default_value=field.default_value)
                return _with_effective_hints(node=unknown, hints=field.hints)
            case (
                ConceptStructureBlueprintFieldType.TEXT
                | ConceptStructureBlueprintFieldType.INTEGER
                | ConceptStructureBlueprintFieldType.NUMBER
                | ConceptStructureBlueprintFieldType.BOOLEAN
                | ConceptStructureBlueprintFieldType.DATE
                | ConceptStructureBlueprintFieldType.DATETIME
                | ConceptStructureBlueprintFieldType.TIME
            ):
                scalar = _scalar_field(
                    field_type=field.type, name=name, description=field.description, required=field.required, default_value=field.default_value
                )
                scalar = _with_contract_facts(node=scalar, facts=field.contract_facts)
                return _with_effective_hints(node=scalar, hints=field.hints)

    def _list_item(self, *, name: str, field: ConceptStructureBlueprint, seen: frozenset[str]) -> InputFormField:
        """The element node of a list field; the inner type of a nested list is inexpressible in the blueprint."""
        item_type: ConceptStructureBlueprintFieldType | None
        try:
            item_type = ConceptStructureBlueprintFieldType(field.item_type) if field.item_type else None
        except ValueError:
            item_type = None
        match item_type:
            case ConceptStructureBlueprintFieldType.CONCEPT:
                if field.item_concept_ref is None:
                    return _unknown_node(name=name)
                return self._concept_node(name=name, concept_ref=field.item_concept_ref, seen=seen)
            case None | ConceptStructureBlueprintFieldType.LIST | ConceptStructureBlueprintFieldType.DICT:
                return _unknown_node(name=name)
            case (
                ConceptStructureBlueprintFieldType.TEXT
                | ConceptStructureBlueprintFieldType.INTEGER
                | ConceptStructureBlueprintFieldType.NUMBER
                | ConceptStructureBlueprintFieldType.BOOLEAN
                | ConceptStructureBlueprintFieldType.DATE
                | ConceptStructureBlueprintFieldType.DATETIME
                | ConceptStructureBlueprintFieldType.TIME
            ):
                return _scalar_field(field_type=item_type, name=name, required=True)


_LIST_ITEM_ADAPTER: TypeAdapter[InputFormItem] = TypeAdapter(InputFormItem)
"""Parses a node's slots into its nameless counterpart, picked by the union's own `kind` discriminator.

Going through the union rather than a kind-to-model table here keeps the standard's kind list in
one place: a kind added upstream lands in `InputFormItem` and needs no entry on this side.
"""


def _as_list_item(*, node: InputFormField) -> InputFormItem:
    """A node in `item` position: a list's `item` has no authored name and carries no `name` member.

    The spec states the absence outright (the index labels items, and a sentinel would be a value
    two producers could pick differently), and the standard makes it structural — the two layers
    are separate unions, and none of the item models declares `name`. So the element node derived
    under the list's own name is rebuilt one layer down from the same slots, rather than having its
    name blanked: `model_copy(update=...)` does not validate, and blanking would leave a required
    `str` slot holding `None` — right on the wire, wrong on the type, and unnoticed at runtime.
    """
    return _LIST_ITEM_ADAPTER.validate_python({slot: value for slot, value in node if slot != "name"})


def _with_effective_hints(*, node: InputFormField, hints: dict[str, str] | None) -> InputFormField:
    """Stamp a node's FINAL effective hints; an applicable `intent` word feeds `kind`, never competes.

    Call exactly once per node, at the terminal where the full merge is known (slot, field, or bare
    concept). The node is still on its no-hint default kind there, so an absent, unknown, or
    inapplicable intent leaves it untouched — and `rating` / `quantity` never change the kind at all
    (both map to `number`; the union has no finer kind). Inapplicable and unknown content still rides
    the slot as preserved content (the advisory lint already warned).
    """
    if not hints:
        return node
    match applicable_intent(hints, site_kind=_node_site_kind(node)):
        case IntentWord.PROSE | IntentWord.CODE | IntentWord.QUESTION:
            # A passage, a code block and a question each take several lines to write.
            return _recast_text_kind(node=node, hints=hints, to_prose=True)
        case IntentWord.LABEL | IntentWord.IDENTIFIER:
            return _recast_text_kind(node=node, hints=hints, to_prose=False)
        case IntentWord.RATING | IntentWord.QUANTITY | IntentWord.PHOTO | IntentWord.SCREENSHOT | IntentWord.SCAN | IntentWord.WEBPAGE | None:
            # A number keeps its kind, and an image or a document its own: the word rides as a hint for the consumer.
            return node.model_copy(update={"hints": hints})


def _recast_text_kind(*, node: InputFormField, hints: dict[str, str], to_prose: bool) -> InputFormField:
    """Rebuild a text-valued node as the kind an intent word asks for, carrying its slots across.

    A node's kind IS its model since the shapes came from the standard, so flipping `text` to `prose`
    (or back) is a rebuild rather than a field update. Only a text-valued site reaches here — `prose`
    and `label` apply nowhere else — so the source is always a `text` or `prose` node and its own
    extra slots are the shared text constraints, which carry over unchanged.
    """
    if not isinstance(node, TextValuedItemBase):
        # Unreachable while `_node_site_kind` reports text-valued for the text kinds alone; stated
        # rather than asserted, so a future kind that reports text-valued degrades to a hint stamp.
        return node.model_copy(update={"hints": hints})
    kind_model = ProseField if to_prose else TextField
    return kind_model(
        name=node.name,
        title=node.title,
        concept_ref=node.concept_ref,
        refines=node.refines,
        description=node.description,
        required=node.required,
        presence=node.presence,
        gating=node.gating,
        default_value=node.default_value,
        examples=node.examples,
        hints=hints,
        min_length=node.min_length,
        max_length=node.max_length,
        pattern=node.pattern,
        format=node.format,
    )


def _with_contract_facts(*, node: InputFormField, facts: Mapping[str, Any]) -> InputFormField:
    """The node with every contract fact its descriptor kind has a member for, examples as JSON values.

    A `number` node carries `unit` and `aggregate` (spec: input-form-descriptor.md), a site's own `unit` replacing the one
    its concept gave the node; a `text` node carries `format` as the descriptor's `ContractFormat`.
    """
    if not facts:
        return node
    members = type(node).model_fields
    update: dict[str, Any] = {}
    for key, value in facts.items():
        if key not in members:
            continue
        match ContractFactKey(key):
            case ContractFactKey.EXAMPLES:
                update[key] = [json_example(value=example) for example in cast("list[Any]", value)]
            case ContractFactKey.FORMAT:
                update[key] = ContractFormat(str(value))
            case ContractFactKey.AGGREGATE:
                update[key] = Aggregate(str(value))
            case (
                ContractFactKey.MINIMUM
                | ContractFactKey.MAXIMUM
                | ContractFactKey.EXCLUSIVE_MINIMUM
                | ContractFactKey.EXCLUSIVE_MAXIMUM
                | ContractFactKey.MIN_LENGTH
                | ContractFactKey.MAX_LENGTH
                | ContractFactKey.PATTERN
                | ContractFactKey.UNIT
            ):
                update[key] = value
    return node.model_copy(update=update) if update else node


def descriptor_options(*, options: Sequence[ChoiceOptionValue]) -> list[DescriptorChoiceOption] | None:
    """The `options` of an `enum` node: one entry per choice, in order, present only when an option carries a word.

    A string option is its value alone; an option table gives its label, description and tone (spec:
    input-form-descriptor.md, "Choice options"). A list whose options carry no word has no `options` member.
    """
    if not options_carry_words(options=options):
        return None
    entries: list[DescriptorChoiceOption] = []
    for option in options:
        match option:
            case str():
                entries.append(DescriptorChoiceOption(value=option))
            case ChoiceOptionTable():
                tone = OptionTone(option.tone) if option.tone is not None else None
                entries.append(DescriptorChoiceOption(value=option.value, label=option.label, description=option.description, tone=tone))
    return entries


def _with_slot_meaning(*, node: InputFormField, slot: InputSlotBlueprint) -> InputFormField:
    """A slot's concept node with the slot's own description, file formats, contract facts and options stated on it."""
    if slot.description is not None:
        node = node.model_copy(update={"description": slot.description})
    option_values = slot.choice_values
    if option_values is not None and isinstance(node, TextValuedItemBase):
        node = EnumField(
            name=node.name,
            title=node.title,
            concept_ref=node.concept_ref,
            refines=node.refines,
            description=node.description,
            required=node.required,
            hints=node.hints,
            choices=option_values,
            options=descriptor_options(options=slot.choices or []),
        )
    node = _with_file_formats(node=node, file_formats=slot.file_formats)
    return _with_contract_facts(node=node, facts=slot.contract_facts)


def _with_file_formats(*, node: InputFormField, file_formats: Sequence[str] | None) -> InputFormField:
    """The node with a site's file formats, its effective list in declared order, on a `document`, `image` or `audio` node.

    A site's own list replaces the one its concept gave the node whole. Absent when the site has none, which leaves the
    node's own list. On a plural slot the list rides the `item`, since the slot's node is stamped before it is wrapped.
    """
    if file_formats is None or not isinstance(node, FileValuedItemBase):
        return node
    return node.model_copy(update={"file_formats": [FileFormat(token) for token in file_formats]})


def _node_site_kind(node: InputFormField) -> HintSiteValueKind:
    """The node's site value-kind for intent applicability (spec: intent-hints.md, Applicability).

    Recomputed from node facts, mirroring the lint's structural judgment: `number` nodes come only from `integer`/`number`
    fields and `native.Number` chains, so the kind IS the judgment; `text`/`prose` nodes are
    text-valued EXCEPT a time-formatted text (`type = "time"` is neither). A `native.Html` chain
    derives an `object` node since the standard put it on the object arm, so it never reaches the
    text-valued case. One divergence is open (L-260930-173b03): a class-backed `RootModel` over a
    scalar derives its root value's node here, while the lint classifies every non-native class OTHER.
    """
    match node:
        case NumberField():
            return HintSiteValueKind.NUMBER_VALUED
        case TextField() | ProseField():
            # A time-formatted text (`type = "time"`, `native.Time`) is time-valued; any other format (an email, a URI) is
            # a constraint on a text, which stays text-valued.
            if node.format is not None and node.format.is_time:
                return HintSiteValueKind.TIME_VALUED
            return HintSiteValueKind.TEXT_VALUED
        case DateField():
            return HintSiteValueKind.DATE_VALUED
        case ImageField():
            return HintSiteValueKind.IMAGE_VALUED
        case DocumentField():
            return HintSiteValueKind.DOCUMENT_VALUED
        case AudioField():
            return HintSiteValueKind.AUDIO_VALUED
        case BooleanField() | EnumField() | ObjectField() | ListField() | UnknownField():
            return HintSiteValueKind.OTHER


def _scalar_field(
    *,
    field_type: ConceptStructureBlueprintFieldType,
    name: str,
    required: bool,
    description: str | None = None,
    default_value: Any | None = None,
) -> InputFormField:
    """The node of a scalar blueprint type: its kind and per-kind slots (a compound type maps to `unknown`)."""
    match field_type:
        case ConceptStructureBlueprintFieldType.TEXT:
            return TextField(name=name, description=description, required=required, default_value=default_value)
        case ConceptStructureBlueprintFieldType.INTEGER:
            return NumberField(name=name, description=description, required=required, default_value=default_value, integer=True)
        case ConceptStructureBlueprintFieldType.NUMBER:
            return NumberField(name=name, description=description, required=required, default_value=default_value, integer=False)
        case ConceptStructureBlueprintFieldType.BOOLEAN:
            return BooleanField(name=name, description=description, required=required, default_value=default_value)
        case ConceptStructureBlueprintFieldType.DATE:
            return DateField(name=name, description=description, required=required, default_value=default_value, datetime=False)
        case ConceptStructureBlueprintFieldType.DATETIME:
            return DateField(name=name, description=description, required=required, default_value=default_value, datetime=True)
        case ConceptStructureBlueprintFieldType.TIME:
            return TextField(name=name, description=description, required=required, default_value=default_value, format=ContractFormat.TIME)
        case ConceptStructureBlueprintFieldType.LIST | ConceptStructureBlueprintFieldType.DICT | ConceptStructureBlueprintFieldType.CONCEPT:
            return UnknownField(name=name, description=description, required=required, default_value=default_value)


def _with_reflected_constraints(*, node: InputFormField, field_info: FieldInfo) -> InputFormField:
    """Stamp the facts a registered class states on a field: presence, default, and constraints.

    A pydantic default on a reflected class is an authored fact (the S2 ruling closing the D2
    deferral): the class author wrote it, validation applies it on absence exactly like a blueprint
    `default_value`, so `field_info.is_required()` is the source of truth for `required` and a
    defaulted field is never required — the same invariant the blueprint side enforces (E3). A
    `None` default is the emission artifact of optionality, never reported as a `default_value`.

    Constraint slots read only what applies to the node's kind: bounds on a `number`, length and
    pattern on a `text`. Anything else the class may declare is not a form fact and is left out.
    """
    constraints: dict[str, Any] = {}
    if field_info.is_required() != node.required:
        constraints["required"] = field_info.is_required()
    if field_info.default is not PydanticUndefined and field_info.default is not None:
        constraints["default_value"] = field_info.default
    match node:
        case NumberField():
            for constraint in field_info.metadata:
                match constraint:
                    case Gt(gt=bound):
                        constraints["exclusive_minimum"] = bound
                    case Ge(ge=bound):
                        constraints["minimum"] = bound
                    case Lt(lt=bound):
                        constraints["exclusive_maximum"] = bound
                    case Le(le=bound):
                        constraints["maximum"] = bound
                    case _:
                        pass
        case TextField():
            for constraint in field_info.metadata:
                match constraint:
                    case MinLen(min_length=length):
                        constraints["min_length"] = length
                    case MaxLen(max_length=length):
                        constraints["max_length"] = length
                    case _:
                        # pydantic folds `pattern=` into its own general-metadata object.
                        pattern = getattr(constraint, "pattern", None)
                        if isinstance(pattern, str):
                            constraints["pattern"] = pattern
        case (
            ProseField()
            | DateField()
            | BooleanField()
            | EnumField()
            | DocumentField()
            | ImageField()
            | AudioField()
            | ObjectField()
            | ListField()
            | UnknownField()
        ):
            pass
    return node.model_copy(update=constraints) if constraints else node


def _prose_promoted_node(*, name: str, concept_ref: str, description: str, chain: list[str]) -> InputFormField:
    """A description-only or string-described concept: this engine backs it with a `TextContent` subclass.

    `refines` is the authored chain alone, terminating wherever it actually terminates — the spec
    forbids reconstructing links the producer does not hold, so no `native.Text` link is appended.
    Text-valuedness reaches the wire as `kind: "prose"`.
    """
    return ProseField(
        name=name,
        concept_ref=concept_ref,
        refines=chain or None,
        description=description,
        required=True,
    )


def _unknown_node(
    *,
    name: str,
    concept_ref: str | None = None,
    description: str | None = None,
    refines: list[str] | None = None,
    required: bool = True,
    default_value: Any | None = None,
) -> InputFormField:
    return UnknownField(
        name=name,
        concept_ref=concept_ref,
        refines=refines,
        description=description,
        required=required,
        default_value=default_value,
    )


def _native_code_of(*, native_ref: str) -> NativeConceptCode:
    return NativeConceptCode(native_ref.rsplit(".", 1)[-1])
