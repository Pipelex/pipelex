from enum import StrEnum
from typing import NamedTuple, cast

from mthds.protocol.problem.registry import CoreCode
from pydantic import BaseModel

from pipelex import log
from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.concept_blueprint import ConceptBlueprint
from pipelex.core.concepts.exceptions import (
    ConceptFactoryError,
    ConceptStringError,
)
from pipelex.core.concepts.helpers import make_qualified_structure_class_name, normalize_structure_blueprint
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.concepts.structure_generation.exceptions import ConceptStructureGeneratorError
from pipelex.core.concepts.structure_generation.generator import StructureGenerator
from pipelex.core.concepts.validation import validate_concept_ref_or_code
from pipelex.core.domains.domain import SpecialDomain
from pipelex.core.qualified_ref import QualifiedRef
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.system.registries.class_registry_access import get_class_registry


def _is_valid_structure_class(*, structure_class_name: str) -> bool:
    """Whether a class name is already registered as a usable `StuffContent` subclass.

    Materialization-time only, which is why it lives here rather than on `Concept`: the factory is
    deciding whether to *reuse* an existing class or generate one, and that question is about the
    registry the generated classes land in — not about a concept, which at this point does not exist
    yet. A name registered as something other than a `StuffContent` subclass is a near-miss worth a
    warning, since the author almost certainly meant it to be one.
    """
    if get_class_registry().has_subclass(name=structure_class_name, base_class=StuffContent):
        return True
    if get_class_registry().has_class(name=structure_class_name):
        log.warning(
            "A concept's registered structure class is not a StuffContent and was not used",
            fields={"structure_class_name": structure_class_name},
        )
    return False


class StructureNameAndRefine(NamedTuple):
    structure_class_name: str
    refine_string: str | None
    # Whether the class is the text placeholder a description-only concept gets, rather than a Python class named after it.
    is_text_placeholder: bool = False


class ConceptDeclarationType(StrEnum):
    """Enum representing the 5 ways a concept can be declared in MTHDS files.

    Option 1: STRING - Concept is defined as a string
        Example:
            [concept]
            Concept1 = "Definition of Concept1"

    Option 2: BASIC_BLUEPRINT - Concept is defined with a basic blueprint
        Example:
            [concept.Concept2]
            description = "Definition of Concept2"

    Option 3: REFINES - Concept refines another concept
        Example:
            [concept.Concept3]
            description = "A concept3"
            refines = "native.Text"

    Option 4: STRUCTURE_WITH_CLASSNAME
        Example:
            [concept.Concept4]
            description = "A concept4"
            structure = "ExistingClassName"

    Option 5: BLUEPRINT_WITH_STRUCTURE - Concept is defined with a blueprint and a structure
        Example:
            [concept.Concept5]
            description = "A concept5"

            [concept.Concept5.structure]
            field1 = "A field1"
            field2 = {type = "text", description = "A field2"}
    """

    STRING = "string"
    BASIC_BLUEPRINT = "basic_blueprint"
    REFINES = "refines"
    STRUCTURE_WITH_CLASSNAME = "structure_with_classname"
    BLUEPRINT_WITH_STRUCTURE = "blueprint_with_structure"


class DomainAndConceptCode(BaseModel):
    """Small model to represent domain and concept code pair."""

    domain_code: str
    concept_code: str


class ConceptFactory:
    @classmethod
    def make(cls, *, concept_code: str, domain_code: str, description: str, structure_class_name: str, refines: str | None = None) -> Concept:
        return Concept(
            code=concept_code,
            domain_code=domain_code,
            description=description,
            structure_class_name=structure_class_name,
            refines=refines,
        )

    @classmethod
    def make_native_concept(cls, native_concept_code: NativeConceptCode) -> Concept:
        structure_class_name = native_concept_code.structure_class_name
        match native_concept_code:
            case NativeConceptCode.DYNAMIC:
                return Concept(
                    code=native_concept_code,
                    domain_code=SpecialDomain.NATIVE,
                    description="A dynamic concept",
                    structure_class_name=structure_class_name,
                )
            case NativeConceptCode.TEXT:
                return Concept(
                    code=native_concept_code,
                    domain_code=SpecialDomain.NATIVE,
                    description="A text",
                    structure_class_name=structure_class_name,
                )
            case NativeConceptCode.MARKDOWN:
                # The one native refining another (`NativeConceptCode.refined_native`): the declaration is
                # what lets a Markdown value stand in for a Text, established without resolving any class.
                return Concept(
                    code=native_concept_code,
                    domain_code=SpecialDomain.NATIVE,
                    description="A text written in Markdown",
                    structure_class_name=structure_class_name,
                    refines=NativeConceptCode.TEXT.concept_ref,
                )
            case NativeConceptCode.IMAGE:
                return Concept(
                    code=native_concept_code,
                    domain_code=SpecialDomain.NATIVE,
                    description="An image",
                    structure_class_name=structure_class_name,
                )
            case NativeConceptCode.DOCUMENT:
                return Concept(
                    code=native_concept_code,
                    domain_code=SpecialDomain.NATIVE,
                    description="A document",
                    structure_class_name=structure_class_name,
                )
            case NativeConceptCode.AUDIO:
                return Concept(
                    code=native_concept_code,
                    domain_code=SpecialDomain.NATIVE,
                    description="An audio recording",
                    structure_class_name=structure_class_name,
                )
            case NativeConceptCode.TRANSCRIPT:
                return Concept(
                    code=native_concept_code,
                    domain_code=SpecialDomain.NATIVE,
                    description="The text of a recording, in segments",
                    structure_class_name=structure_class_name,
                )
            case NativeConceptCode.TRANSCRIPT_SEGMENT:
                return Concept(
                    code=native_concept_code,
                    domain_code=SpecialDomain.NATIVE,
                    description="A stretch of a transcript",
                    structure_class_name=structure_class_name,
                )
            case NativeConceptCode.HTML:
                return Concept(
                    code=native_concept_code,
                    domain_code=SpecialDomain.NATIVE,
                    description="HTML content",
                    structure_class_name=structure_class_name,
                )
            case NativeConceptCode.TEXT_AND_IMAGES:
                return Concept(
                    code=native_concept_code,
                    domain_code=SpecialDomain.NATIVE,
                    description="A text and an image",
                    structure_class_name=structure_class_name,
                )
            case NativeConceptCode.NUMBER:
                return Concept(
                    code=native_concept_code,
                    domain_code=SpecialDomain.NATIVE,
                    description="A number",
                    structure_class_name=structure_class_name,
                )
            case NativeConceptCode.YES_NO:
                return Concept(
                    code=native_concept_code,
                    domain_code=SpecialDomain.NATIVE,
                    description="The answer to a yes/no question",
                    structure_class_name=structure_class_name,
                )
            case NativeConceptCode.DATE:
                return Concept(
                    code=native_concept_code,
                    domain_code=SpecialDomain.NATIVE,
                    description="A calendar date, optionally with a time of day — as precise as its source states.",
                    structure_class_name=structure_class_name,
                )
            case NativeConceptCode.TIME:
                return Concept(
                    code=native_concept_code,
                    domain_code=SpecialDomain.NATIVE,
                    description="A time of day, optionally with a UTC offset — as precise as its source states.",
                    structure_class_name=structure_class_name,
                )
            case NativeConceptCode.PAGE:
                return Concept(
                    code=native_concept_code,
                    domain_code=SpecialDomain.NATIVE,
                    description="The content of a page of a document, comprising text and linked images and an optional page view image",
                    structure_class_name=structure_class_name,
                )
            case NativeConceptCode.ANYTHING:
                return Concept(
                    code=native_concept_code,
                    domain_code=SpecialDomain.NATIVE,
                    description="Anything",
                    structure_class_name=structure_class_name,
                )
            case NativeConceptCode.JSON:
                return Concept(
                    code=native_concept_code,
                    domain_code=SpecialDomain.NATIVE,
                    description="A JSON object",
                    structure_class_name=structure_class_name,
                )
            case NativeConceptCode.SEARCH_RESULT:
                return Concept(
                    code=native_concept_code,
                    domain_code=SpecialDomain.NATIVE,
                    description="A search result with answer and sources",
                    structure_class_name=structure_class_name,
                )
            case NativeConceptCode.CHOICE:
                return Concept(
                    code=native_concept_code,
                    domain_code=SpecialDomain.NATIVE,
                    description="One option picked out of a declared set",
                    structure_class_name=structure_class_name,
                )
            case NativeConceptCode.RATING:
                return Concept(
                    code=native_concept_code,
                    domain_code=SpecialDomain.NATIVE,
                    description="A position on an ordered scale of described levels",
                    structure_class_name=structure_class_name,
                )
            case NativeConceptCode.COMPOSITE:
                return Concept(
                    code=native_concept_code,
                    domain_code=SpecialDomain.NATIVE,
                    description="A named composition of contents",
                    structure_class_name=structure_class_name,
                )

    @classmethod
    def make_domain_and_concept_code_from_concept_ref_or_code(
        cls,
        concept_ref_or_code: str,
        *,
        domain_code: str | None = None,
    ) -> DomainAndConceptCode:
        # Handle cross-package references (alias->domain.ConceptCode)
        if QualifiedRef.has_cross_package_prefix(concept_ref_or_code):
            if QualifiedRef.strip_valid_package_prefix(raw=concept_ref_or_code) is None:
                msg = f"Concept string or code '{concept_ref_or_code}' is not a valid concept string or code"
                raise ConceptFactoryError(msg).with_error_code(CoreCode.METHOD_SCHEMA_VIOLATION)
            alias, remainder = QualifiedRef.split_cross_package_ref(concept_ref_or_code)
            ref = QualifiedRef.parse_concept_ref(remainder)
            if ref.domain_path is None:
                msg = f"Cross-package concept ref '{concept_ref_or_code}' must include a domain"
                raise ConceptFactoryError(msg).with_error_code(CoreCode.METHOD_SCHEMA_VIOLATION)
            return DomainAndConceptCode(domain_code=f"{alias}->{ref.domain_path}", concept_code=ref.local_code)

        if "." not in concept_ref_or_code and not domain_code:
            msg = f"Not enough information to make a domain and concept code from '{concept_ref_or_code}'"
            raise ConceptFactoryError(msg).with_error_code(CoreCode.METHOD_SCHEMA_VIOLATION)
        try:
            validate_concept_ref_or_code(concept_ref_or_code=concept_ref_or_code)
        except ConceptStringError as exc:
            msg = f"Concept string or code '{concept_ref_or_code}' is not a valid concept string or code"
            raise ConceptFactoryError(msg).with_error_code(CoreCode.METHOD_SCHEMA_VIOLATION) from exc

        if NativeConceptCode.is_native_concept_ref_or_code(concept_ref_or_code=concept_ref_or_code):
            native_concept_ref = NativeConceptCode.get_validated_native_concept_ref(concept_ref_or_code=concept_ref_or_code)
            ref = QualifiedRef.parse(native_concept_ref)
            return DomainAndConceptCode(domain_code=SpecialDomain.NATIVE, concept_code=ref.local_code)

        if "." in concept_ref_or_code:
            ref = QualifiedRef.parse(concept_ref_or_code)
            assert ref.domain_path is not None
            return DomainAndConceptCode(domain_code=ref.domain_path, concept_code=ref.local_code)
        elif domain_code:
            return DomainAndConceptCode(domain_code=domain_code, concept_code=concept_ref_or_code)
        else:
            msg = f"Not enough information to make a domain and concept code from '{concept_ref_or_code}'"
            raise ConceptFactoryError(msg).with_error_code(CoreCode.METHOD_SCHEMA_VIOLATION)

    @classmethod
    def make_concept_ref_with_domain(cls, *, domain_code: str, concept_code: str) -> str:
        return f"{domain_code}.{concept_code}"

    @classmethod
    def _structure_generation_refusal(
        cls,
        *,
        message: str,
        generation_error: ConceptStructureGeneratorError,
        domain_code: str,
        concept_code: str,
    ) -> ConceptFactoryError:
        """The refusal of a concept whose structure class could not be generated, naming the concept and what went wrong.

        A structure the generator refuses on purpose carries its own `finding`. A class that fails to build for any other
        reason, such as an exception pydantic raised while building it, is described by the class of that exception alone:
        its text stays in the operator's message.

        Args:
            message: The operator's message
            generation_error: The generator's refusal
            domain_code: The domain of the concept
            concept_code: The code of the concept

        Returns:
            The refusal, which a validation answers as a verdict naming the concept
        """
        finding = generation_error.given_params.get("finding")
        if not isinstance(finding, str):
            cause = generation_error.__cause__
            finding = f"generating its Python class raised {type(cause).__name__}" if cause is not None else "its Python class could not be generated"
        concept_ref = cls.make_concept_ref_with_domain(domain_code=domain_code, concept_code=concept_code)
        return ConceptFactoryError(message).with_params(concept=concept_ref, finding=finding)

    @classmethod
    def make_concept_ref_with_domain_from_concept_ref_or_code(cls, *, domain_code: str, concept_ref_or_code: str) -> str:
        input_domain_and_code = cls.make_domain_and_concept_code_from_concept_ref_or_code(
            concept_ref_or_code=concept_ref_or_code,
            domain_code=domain_code,
        )

        return cls.make_concept_ref_with_domain(
            domain_code=input_domain_and_code.domain_code,
            concept_code=input_domain_and_code.concept_code,
        )

    @classmethod
    def make_refine(cls, refine: str, *, domain_code: str) -> str:
        """Validate and normalize a refine string.

        If the refine is a native concept code without domain (e.g., 'Text'),
        it will be normalized to include the native domain prefix (e.g., 'native.Text').
        If the refine is a local concept code without domain (e.g., 'MyCustomConcept'),
        it will be prefixed with the given domain_code.
        Cross-package refs (e.g., 'alias->domain.Concept') are passed through as-is.

        Args:
            refine: The refine string to validate and normalize
            domain_code: The domain code to use for prefixing local concept references

        Returns:
            The normalized refine string with domain prefix

        Raises:
            ConceptFactoryError: If the refine is invalid

        """
        # Cross-package refs pass through unchanged
        if QualifiedRef.has_cross_package_prefix(refine):
            return refine
        if NativeConceptCode.is_native_concept_ref_or_code(concept_ref_or_code=refine):
            return NativeConceptCode.get_validated_native_concept_ref(concept_ref_or_code=refine)
        elif "." in refine:
            return refine
        else:
            return f"{domain_code}.{refine}"

    @classmethod
    def _handle_structure_with_classname(
        cls,
        blueprint: ConceptBlueprint,
        *,
        concept_code: str,
        domain_code: str,
    ) -> str:
        """Handle STRUCTURE_WITH_CLASSNAME declaration type.

        Structure is defined as a string class name - check if the class is in the registry and is valid.

        Returns:
            The structure class name
        """
        structure_class_name = blueprint.structure
        if not isinstance(structure_class_name, str):
            msg = f"Expected structure to be a string, got {type(structure_class_name)}"
            raise ConceptFactoryError(msg).with_error_code(CoreCode.RUNTIME_UNEXPECTED)
        if not _is_valid_structure_class(structure_class_name=structure_class_name):
            msg = (
                f"Structure class '{structure_class_name}' set for concept '{concept_code}' in domain '{domain_code}' "
                "is not a registered subclass of StuffContent, or was not found in the library."
            )
            raise ConceptFactoryError(msg)
        return structure_class_name

    @classmethod
    def _handle_blueprint_with_structure(
        cls,
        blueprint: ConceptBlueprint,
        *,
        concept_code: str,
        domain_code: str,
    ) -> str:
        """Handle BLUEPRINT_WITH_STRUCTURE declaration type.

        Structure is defined as a ConceptStructureBlueprint dict - build the class with the structure generator
        and register it in the class registry.

        Args:
            blueprint: The concept blueprint
            concept_code: The concept code
            domain_code: The domain code

        Returns:
            The structure class name (which is the concept_code)
        """
        if not isinstance(blueprint.structure, dict):
            msg = f"Expected structure to be a dict, got {type(blueprint.structure)}"
            raise ConceptFactoryError(msg).with_error_code(CoreCode.RUNTIME_UNEXPECTED)

        # Normalize the structure blueprint to ensure all values are ConceptStructureBlueprint objects
        normalized_structure = normalize_structure_blueprint(blueprint.structure)

        qualified_class_name = make_qualified_structure_class_name(domain_code=domain_code, concept_code=concept_code)
        try:
            the_generated_class = StructureGenerator(local_domain=domain_code).generate_from_structure_blueprint(
                class_name=qualified_class_name,
                structure_blueprint=normalized_structure,
                description=blueprint.description,
            )
        except ConceptStructureGeneratorError as exc:
            msg = f"Error building the structure class of concept '{concept_code}' in domain '{domain_code}': {exc}"
            raise cls._structure_generation_refusal(message=msg, generation_error=exc, domain_code=domain_code, concept_code=concept_code) from exc

        # Register the generated class
        get_class_registry().register_class(the_generated_class)

        return qualified_class_name

    @classmethod
    def _handle_basic_blueprint(
        cls,
        *,
        concept_code: str,
        domain_code: str,
        description: str,
    ) -> StructureNameAndRefine:
        """Handle BASIC_BLUEPRINT declaration type."""
        qualified_class_name = make_qualified_structure_class_name(domain_code=domain_code, concept_code=concept_code)

        # Check if a valid structure class already exists — first by bare concept_code
        # (for pre-existing Python classes registered under their own name), then by
        # qualified name (for previously generated dynamic classes)
        if _is_valid_structure_class(structure_class_name=concept_code):
            return StructureNameAndRefine(structure_class_name=concept_code, refine_string=None)
        if _is_valid_structure_class(structure_class_name=qualified_class_name):
            return StructureNameAndRefine(structure_class_name=qualified_class_name, refine_string=None, is_text_placeholder=True)

        # Because native concepts have structure class names diffrent than other (with "Content")
        if concept_code in NativeConceptCode.values_list():
            return StructureNameAndRefine(
                structure_class_name=NativeConceptCode.TEXT.structure_class_name,
                refine_string=NativeConceptCode.TEXT.concept_ref,
            )

        try:
            the_generated_class = StructureGenerator().generate_from_structure_blueprint(
                class_name=qualified_class_name,
                structure_blueprint={},
                base_class_name=TextContent.__name__,
                description=description,
            )
        except ConceptStructureGeneratorError as exc:
            msg = f"Error generating structure class for concept '{concept_code}' in domain '{domain_code}': {exc}"
            raise cls._structure_generation_refusal(message=msg, generation_error=exc, domain_code=domain_code, concept_code=concept_code) from exc
        # Register the generated class
        get_class_registry().register_class(the_generated_class)

        return StructureNameAndRefine(
            structure_class_name=qualified_class_name, refine_string=NativeConceptCode.TEXT.concept_ref, is_text_placeholder=True
        )

    @classmethod
    def _handle_refines(
        cls,
        blueprint: ConceptBlueprint,
        *,
        concept_code: str,
        domain_code: str,
        cross_package_base_class_name: str | None,
    ) -> StructureNameAndRefine:
        """Handle REFINES declaration type.

        Concept refines another concept - generate a new class that inherits from the refined
        structure class. `cross_package_base_class_name` is that class's name when the refined concept
        is another package's, as `make_from_blueprint` describes it.
        """
        if blueprint.refines is None:
            msg = "Expected refines to be set"
            raise ConceptFactoryError(msg).with_error_code(CoreCode.RUNTIME_UNEXPECTED)

        current_refine = cls.make_refine(refine=blueprint.refines, domain_code=domain_code)

        qualified_class_name = make_qualified_structure_class_name(domain_code=domain_code, concept_code=concept_code)

        # Cross-package refines: the base is the class the loaded package gave the refined concept, which only the
        # caller can look up. With none, on a load that resolves no dependency (a crate's, which carries no packages,
        # or a dependency's own concepts), the class is a StructuredContent holding none of the refined fields: a crate
        # carrying its dependencies, L-261005-253b84, is what removes that arm. The refinement is kept as written in
        # the concept's `refines`, for the runtime compatibility checks, and the input-form descriptor, which reads the
        # crate, reports such a concept as `unknown` rather than promoting it to prose.
        if QualifiedRef.has_cross_package_prefix(current_refine):
            try:
                the_generated_class = StructureGenerator().generate_from_structure_blueprint(
                    class_name=qualified_class_name,
                    structure_blueprint={},
                    base_class_name=cross_package_base_class_name,
                    description=blueprint.description,
                )
            except ConceptStructureGeneratorError as exc:
                msg = (
                    f"Error generating structure class for concept '{concept_code}' "
                    f"with cross-package refines '{current_refine}' in domain '{domain_code}': {exc}"
                )
                raise cls._structure_generation_refusal(
                    message=msg, generation_error=exc, domain_code=domain_code, concept_code=concept_code
                ) from exc

            get_class_registry().register_class(the_generated_class)
            return StructureNameAndRefine(structure_class_name=qualified_class_name, refine_string=current_refine)

        # Get the refined concept's structure class name
        # For native concepts, the structure class name is "ConceptCode" + "Content" (e.g., TextContent)
        # For custom concepts, the structure class name is domain-qualified (e.g., my_domain__Customer)
        refined_ref = QualifiedRef.parse(current_refine)
        refined_concept_code = refined_ref.local_code
        if NativeConceptCode.is_native_concept_ref_or_code(concept_ref_or_code=current_refine):
            refined_structure_class_name = refined_concept_code + "Content"
        else:
            refined_domain_code = refined_ref.domain_path or domain_code
            refined_structure_class_name = make_qualified_structure_class_name(domain_code=refined_domain_code, concept_code=refined_concept_code)

        # Generate a new class that inherits from the refined structure class
        # This creates an empty class that can be extended with additional fields in the future
        try:
            the_generated_class = StructureGenerator().generate_from_structure_blueprint(
                class_name=qualified_class_name,
                structure_blueprint={},  # Empty structure - just inherits from refined class
                base_class_name=refined_structure_class_name,
                description=blueprint.description,
            )
        except ConceptStructureGeneratorError as exc:
            msg = (
                f"Error generating structure class for concept '{concept_code}' refining '{refined_structure_class_name}' "
                f"in domain '{domain_code}': {exc}"
            )
            raise cls._structure_generation_refusal(message=msg, generation_error=exc, domain_code=domain_code, concept_code=concept_code) from exc

        # Register the generated class
        get_class_registry().register_class(the_generated_class)

        return StructureNameAndRefine(structure_class_name=qualified_class_name, refine_string=current_refine)

    @classmethod
    def make_from_blueprint(
        cls,
        *,
        domain_code: str,
        concept_code: str,
        blueprint_or_string_description: ConceptBlueprint | str,
        cross_package_base_class_name: str | None = None,
    ) -> Concept:
        """Make a concept from its blueprint, generating and registering its structure class when it needs one.

        Args:
            domain_code: The domain declaring the concept
            concept_code: The concept's code in that domain
            blueprint_or_string_description: What the bundle declares: a blueprint, or a description alone
            cross_package_base_class_name: For a concept refining another package's (`address->domain.Concept`), the
                registered structure class of the refined concept, which the generated class inherits. None when the
                load resolves no dependency: the generated class then holds none of the refined concept's fields.
        """
        concept = cls._make_concept_from_blueprint(
            domain_code=domain_code,
            concept_code=concept_code,
            blueprint_or_string_description=blueprint_or_string_description,
            cross_package_base_class_name=cross_package_base_class_name,
        )
        # The concept's own hints, declared unit and declared file formats ride the runtime concept; what it inherits along
        # `refines` is resolved once its library's concepts are all loaded (`resolve_meaning_facts`).
        if isinstance(blueprint_or_string_description, ConceptBlueprint) and (
            blueprint_or_string_description.hints
            or blueprint_or_string_description.unit is not None
            or blueprint_or_string_description.file_formats is not None
        ):
            concept = concept.model_copy(
                update={
                    "hints": blueprint_or_string_description.hints,
                    "unit": blueprint_or_string_description.unit,
                    "file_formats": blueprint_or_string_description.file_formats,
                }
            )
        return concept

    @classmethod
    def _make_concept_from_blueprint(
        cls,
        *,
        domain_code: str,
        concept_code: str,
        blueprint_or_string_description: ConceptBlueprint | str,
        cross_package_base_class_name: str | None,
    ) -> Concept:
        # Determine declaration type
        declaration_type: ConceptDeclarationType
        if isinstance(blueprint_or_string_description, str):
            declaration_type = ConceptDeclarationType.STRING
        elif blueprint_or_string_description.structure is not None:
            if isinstance(blueprint_or_string_description.structure, str):
                declaration_type = ConceptDeclarationType.STRUCTURE_WITH_CLASSNAME
            else:
                declaration_type = ConceptDeclarationType.BLUEPRINT_WITH_STRUCTURE
        elif blueprint_or_string_description.refines is not None:
            declaration_type = ConceptDeclarationType.REFINES
        else:
            declaration_type = ConceptDeclarationType.BASIC_BLUEPRINT

        domain_and_concept_code = cls.make_domain_and_concept_code_from_concept_ref_or_code(
            concept_ref_or_code=concept_code,
            domain_code=domain_code,
        )

        match declaration_type:
            case ConceptDeclarationType.STRING:
                assert isinstance(blueprint_or_string_description, str)
                basic_structure = cls._handle_basic_blueprint(
                    concept_code=concept_code,
                    domain_code=domain_code,
                    description=blueprint_or_string_description,
                )
                return Concept(
                    domain_code=domain_and_concept_code.domain_code,
                    code=domain_and_concept_code.concept_code,
                    description=blueprint_or_string_description,
                    structure_class_name=basic_structure.structure_class_name,
                    is_described_only=basic_structure.is_text_placeholder,
                )

            case ConceptDeclarationType.BASIC_BLUEPRINT:
                assert isinstance(blueprint_or_string_description, ConceptBlueprint)
                basic_structure = cls._handle_basic_blueprint(
                    concept_code=concept_code,
                    domain_code=domain_code,
                    description=blueprint_or_string_description.description,
                )
                return Concept(
                    domain_code=domain_and_concept_code.domain_code,
                    code=domain_and_concept_code.concept_code,
                    description=blueprint_or_string_description.description,
                    structure_class_name=basic_structure.structure_class_name,
                    refines=basic_structure.refine_string,
                    is_described_only=basic_structure.is_text_placeholder,
                )

            case ConceptDeclarationType.STRUCTURE_WITH_CLASSNAME:
                blueprint = cast("ConceptBlueprint", blueprint_or_string_description)
                return Concept(
                    domain_code=domain_and_concept_code.domain_code,
                    code=domain_and_concept_code.concept_code,
                    description=blueprint.description,
                    structure_class_name=cls._handle_structure_with_classname(
                        blueprint=blueprint,
                        concept_code=concept_code,
                        domain_code=domain_code,
                    ),
                    refines=None,
                )

            case ConceptDeclarationType.BLUEPRINT_WITH_STRUCTURE:
                blueprint = cast("ConceptBlueprint", blueprint_or_string_description)
                if not isinstance(blueprint.structure, dict):
                    msg = f"Expected structure to be a dict, got {type(blueprint.structure)}"
                    raise ConceptFactoryError(msg).with_error_code(CoreCode.RUNTIME_UNEXPECTED)
                return Concept(
                    domain_code=domain_and_concept_code.domain_code,
                    code=domain_and_concept_code.concept_code,
                    description=blueprint.description,
                    structure_class_name=cls._handle_blueprint_with_structure(
                        blueprint=blueprint,
                        concept_code=concept_code,
                        domain_code=domain_code,
                    ),
                    refines=None,
                    declared_structure=normalize_structure_blueprint(blueprint.structure),
                )

            case ConceptDeclarationType.REFINES:
                blueprint = cast("ConceptBlueprint", blueprint_or_string_description)
                refined_structure = cls._handle_refines(
                    blueprint=blueprint,
                    concept_code=concept_code,
                    domain_code=domain_code,
                    cross_package_base_class_name=cross_package_base_class_name,
                )
                return Concept(
                    domain_code=domain_and_concept_code.domain_code,
                    code=domain_and_concept_code.concept_code,
                    description=blueprint.description,
                    structure_class_name=refined_structure.structure_class_name,
                    refines=refined_structure.refine_string,
                )
