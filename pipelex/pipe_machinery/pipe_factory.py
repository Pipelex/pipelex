from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Generic, Protocol, TypeVar

from kajson.exceptions import ClassRegistryInheritanceError, ClassRegistryNotFoundError
from mthds.protocol.problem.registry import CoreCode
from typing_extensions import runtime_checkable

from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.helpers import strip_markers_from_concept_ref_or_code
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.pipes.exceptions import PipeFactoryError
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.pipes.inputs.input_stuff_specs_factory import InputStuffSpecsFactory
from pipelex.core.pipes.stuff_spec.exceptions import StuffSpecFactoryError
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.pipes.stuff_spec.stuff_spec_factory import StuffSpecFactory
from pipelex.interpreter_hub import get_concept_library
from pipelex.pipe_machinery.pipe_blueprint import InputSlotBlueprint, PipeBlueprint, PipeCategory, PipeType
from pipelex.runtime_hub import get_class_registry
from pipelex.validation_error_types import PipeFactoryErrorType

if TYPE_CHECKING:
    from pipelex.pipe_machinery.pipe_abstract import PipeAbstract

PipeBlueprintType = TypeVar("PipeBlueprintType", bound="PipeBlueprint", contravariant=True)
PipeAbstractType = TypeVar("PipeAbstractType", bound="PipeAbstract", covariant=True)


@runtime_checkable
class PipeFactoryProtocol(Protocol[PipeBlueprintType, PipeAbstractType]):
    @classmethod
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
        blueprint: PipeBlueprintType,
    ) -> PipeAbstractType: ...


class PipeFactory(Generic[PipeAbstractType]):
    @classmethod
    def make_pipe_ref_with_domain(cls, *, domain_code: str, pipe_code: str) -> str:
        return f"{domain_code}.{pipe_code}"

    @classmethod
    def make_from_blueprint(
        cls,
        *,
        domain_code: str,
        pipe_code: str,
        blueprint: PipeBlueprint,
        concept_codes_from_the_same_domain: list[str] | None = None,
        package_concepts: Mapping[str, Concept] | None = None,
    ) -> PipeAbstractType:
        """Build a pipe from its blueprint, its input and output specs resolved against the library's concepts.

        Args:
            domain_code: The pipe's domain.
            pipe_code: The pipe's code.
            blueprint: The pipe's blueprint, its concept refs qualified.
            concept_codes_from_the_same_domain: The concept codes the pipe's domain declares, for a dot-free ref.
            package_concepts: The concepts of the dependency package the pipe belongs to, by concept ref, which a spec's
                concept resolves to before the library's: a host batch declaring a concept of the same ref must not lend
                the package's pipe its own concept, nor its file formats. `None` for a pipe of the main package.
        """
        if concept_codes_from_the_same_domain is None:
            concept_codes_from_the_same_domain = []

        # TODO: This test should move to the PipelexBlueprint validation.
        # Validate that the specified concepts are declared in the bundle, or are natives concepts.
        if blueprint.inputs is not None:
            for input_name, input_concept_ref_or_code in (blueprint.inputs_concept_specs or {}).items():
                stripped_input_concept_ref_or_code = strip_markers_from_concept_ref_or_code(concept_ref_or_code=input_concept_ref_or_code)
                if "." not in stripped_input_concept_ref_or_code:
                    if (
                        not NativeConceptCode.is_native_concept_ref_or_code(concept_ref_or_code=stripped_input_concept_ref_or_code)
                        and stripped_input_concept_ref_or_code not in concept_codes_from_the_same_domain
                    ):
                        msg = (
                            f"Input stuff '{input_name}' with concept '{stripped_input_concept_ref_or_code}' "
                            f"in pipe '{pipe_code}' (domain '{domain_code}') is invalid. "
                            f"The concept must be either native, declared in domain '{domain_code}', or fully qualified with a domain prefix. "
                            f"Declared concepts are: '{concept_codes_from_the_same_domain}'"
                        )
                        raise PipeFactoryError(msg).with_error_code(CoreCode.METHOD_CONCEPT_UNRESOLVED)

        if "." not in blueprint.output:
            stripped_output_concept_ref_or_code = strip_markers_from_concept_ref_or_code(concept_ref_or_code=blueprint.output)
            if (
                not NativeConceptCode.is_native_concept_ref_or_code(concept_ref_or_code=stripped_output_concept_ref_or_code)
                and stripped_output_concept_ref_or_code not in concept_codes_from_the_same_domain
            ):
                msg = (
                    f"Output concept '{stripped_output_concept_ref_or_code}' in pipe '{pipe_code}' (domain '{domain_code}') is invalid. "
                    f"The concept must be either native, declared in domain '{domain_code}', or fully qualified with a domain prefix. "
                    f"Declared concepts are: '{concept_codes_from_the_same_domain}'"
                )
                raise PipeFactoryError(
                    message=msg,
                    error_type=PipeFactoryErrorType.UNKNOWN_CONCEPT,
                    pipe_code=pipe_code,
                    domain_code=domain_code,
                    missing_concept_code=stripped_output_concept_ref_or_code,
                    declared_concepts=concept_codes_from_the_same_domain,
                ).with_error_code(CoreCode.METHOD_CONCEPT_UNRESOLVED)

        # Parse common attributes
        try:
            parsed_output = StuffSpecFactory.make_from_blueprint(
                concept_provider=get_concept_library(), domain_code=domain_code, output_string=blueprint.output
            )
        except StuffSpecFactoryError as exc:
            msg = f"Error parsing output string '{blueprint.output}': {exc}"
            raise PipeFactoryError(msg) from exc
        parsed_inputs = InputStuffSpecsFactory.make_from_blueprint(
            concept_provider=get_concept_library(),
            domain_code=domain_code,
            blueprint=blueprint.inputs_concept_specs or {},
        )
        if package_concepts:
            parsed_output = _with_package_concept(stuff_spec=parsed_output, package_concepts=package_concepts)
            for slot_name, stuff_spec in parsed_inputs.root.items():
                parsed_inputs.root[slot_name] = _with_package_concept(stuff_spec=stuff_spec, package_concepts=package_concepts)
        # An expanded slot's contract facts and options are normative: they ride the runtime spec so the input gate enforces
        # them and the slot's input JSON Schema states them. Its hints are not, and nothing on the execution path reads them:
        # they ride the spec only so the run's graph states them in its pipe registry (D12).
        for slot_name, slot_value in (blueprint.inputs or {}).items():
            if not isinstance(slot_value, InputSlotBlueprint):
                continue
            slot_update: dict[str, Any] = {}
            if slot_value.contract_facts or slot_value.choices is not None:
                slot_update.update(contract_facts=slot_value.contract_facts, choice_values=slot_value.choice_values)
            if slot_value.hints:
                slot_update["hints"] = slot_value.hints
            if slot_value.file_formats is not None:
                slot_update["file_formats"] = slot_value.file_formats
            if slot_update:
                parsed_inputs.root[slot_name] = parsed_inputs.root[slot_name].model_copy(update=slot_update)
        # A file-valued site's effective formats are normative: the input gate checks a caller's file against an input's, and
        # the operator checks its produced file against its output's. A slot's own list replaces its concept's whole.
        # The fields leading to a file with formats ride the site too, resolved where the library loaded the concept.
        for slot_name, stuff_spec in parsed_inputs.root.items():
            parsed_inputs.root[slot_name] = _with_concept_file_formats(stuff_spec=stuff_spec)
        parsed_output = _with_concept_file_formats(stuff_spec=parsed_output)

        # The factory class name for that specific type of Pipe is the pipe class name with "Factory" suffix.
        # A signature is outside the executable taxonomy: its `type` ("PipeSignature") is not a `PipeType`
        # member and it has no category, so resolve the factory by name from the tag and skip the coercion.
        pipe_category: PipeCategory | None
        if blueprint.is_signature:
            pipe_category = None
            factory_class_name = f"{blueprint.type}Factory"  # "PipeSignatureFactory"
        else:
            pipe_type = PipeType(blueprint.type)
            pipe_category = pipe_type.category
            factory_class_name = f"{pipe_type.value}Factory"
        try:
            pipe_factory: type[PipeFactoryProtocol[Any, Any]] = get_class_registry().get_required_subclass(
                name=factory_class_name,
                base_class=PipeFactoryProtocol,
            )
        except ClassRegistryNotFoundError as factory_not_found_error:
            msg = f"Pipe '{pipe_code}' couldn't be created: factory '{factory_class_name}' not found: {factory_not_found_error}"
            raise PipeFactoryError(msg).with_error_code(CoreCode.RUNTIME_UNEXPECTED) from factory_not_found_error
        except ClassRegistryInheritanceError as factory_inheritance_error:
            msg = f"Pipe '{pipe_code}' couldn't be created: factory '{factory_class_name}' is not a subclass of {type(PipeFactoryProtocol)}."
            raise PipeFactoryError(msg).with_error_code(CoreCode.RUNTIME_UNEXPECTED) from factory_inheritance_error

        pipe: PipeAbstractType = pipe_factory.make(
            pipe_category=pipe_category,
            pipe_type=blueprint.type,
            pipe_code=pipe_code,
            domain_code=domain_code,
            description=blueprint.description,
            inputs=parsed_inputs,
            output=parsed_output,
            blueprint=blueprint,
        )
        # The presentation keys every pipe type carries alike are set here, once, rather than by each type's factory.
        if blueprint.activity is not None or blueprint.action is not None or blueprint.hints or blueprint.output_filename is not None:
            pipe = pipe.model_copy(
                update={
                    "activity": blueprint.activity,
                    "action": blueprint.action,
                    "hints": blueprint.hints,
                    "output_filename": blueprint.output_filename,
                }
            )
        return pipe


def _with_package_concept(*, stuff_spec: StuffSpec, package_concepts: Mapping[str, Concept]) -> StuffSpec:
    """The spec typed by its package's own concept of its concept's ref, when the package declares one."""
    package_concept = package_concepts.get(stuff_spec.concept.concept_ref)
    if package_concept is None or package_concept is stuff_spec.concept:
        return stuff_spec
    return stuff_spec.model_copy(update={"concept": package_concept})


def _concept_file_formats(*, concept: Concept) -> list[str] | None:
    """A concept's effective file formats, as its library's load resolved them along `refines`, `None` when it has none."""
    if concept.meaning_facts is None:
        return None
    return concept.meaning_facts.file_formats


def _with_concept_file_formats(*, stuff_spec: StuffSpec) -> StuffSpec:
    """The site with its concept's effective file formats when it states none of its own, and its concept's file fields."""
    updates: dict[str, Any] = {}
    if stuff_spec.file_formats is None and (concept_formats := _concept_file_formats(concept=stuff_spec.concept)) is not None:
        updates["file_formats"] = concept_formats
    if stuff_spec.concept.file_format_fields is not None:
        updates["file_format_fields"] = stuff_spec.concept.file_format_fields
    return stuff_spec.model_copy(update=updates) if updates else stuff_spec
