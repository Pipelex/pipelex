import re
from typing import TYPE_CHECKING

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.concept_provider_abstract import ConceptProviderAbstract
from pipelex.core.concepts.exceptions import ConceptStringError
from pipelex.core.concepts.validation import validate_concept_ref_or_code
from pipelex.core.pipes.inputs.exceptions import InputStuffSpecsFactoryError
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs, PipeInputsRoot
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.pipes.variable_multiplicity import OPTIONAL_ITEMS_SUFFIX, multiplicity_from_bracket_content, presence_from_symbol

if TYPE_CHECKING:
    from pipelex.core.pipes.variable_multiplicity import VariableMultiplicity


__all__ = ["InputStuffSpecsFactory", "InputStuffSpecsFactoryError"]


class InputStuffSpecsFactory:
    @classmethod
    def make_empty(cls) -> InputStuffSpecs:
        return InputStuffSpecs(root={})

    @classmethod
    def make_from_blueprint(
        cls,
        *,
        concept_provider: ConceptProviderAbstract,
        domain_code: str,
        blueprint: dict[str, str],
    ) -> InputStuffSpecs:
        stuff_specs: PipeInputsRoot = {}
        for var_name, stuff_spec_str in blueprint.items():
            stuff_spec = InputStuffSpecsFactory.make_from_string(
                concept_provider=concept_provider,
                domain_code=domain_code,
                stuff_spec_str=stuff_spec_str,
            )
            stuff_specs[var_name] = stuff_spec
        return InputStuffSpecs(root=stuff_specs)

    @classmethod
    def make_from_string(
        cls,
        *,
        concept_provider: ConceptProviderAbstract,
        domain_code: str,
        stuff_spec_str: str,
    ) -> StuffSpec:
        """Parse an input requirement string and return an StuffSpec.

        Interprets multiplicity from a string in the form:
        - "domain.ConceptCode[5]" -> multiplicity = 5 (int)
        - "domain.ConceptCode[]" -> multiplicity = True
        - "domain.ConceptCode" -> multiplicity = None (single item, default)
        - "ConceptCode[5]" -> multiplicity = 5 (resolved with domain)
        - "ConceptCode[1]" -> multiplicity = None (a count of one IS the single form)
        - "ConceptCode?[]" -> multiplicity = True, with `optional_items`: a list whose items may be missing

        Args:
            concept_provider: Resolves the parsed concept ref. Injected rather than looked up so this
                module stays out of the method interpreter's import closure (see hub-layering).
            domain_code: The domain code to use for resolving concept codes without domain prefix
            stuff_spec_str: String in the format "domain.ConceptCode" or "ConceptCode" with optional "[multiplicity]"

        Returns:
            StuffSpec with the parsed concept and multiplicity

        Raises:
            InputStuffSpecsFactoryError: If the stuff spec string format is invalid
        """
        # Pattern to match concept string, optional multiplicity brackets, and optional presence marker
        # Group 1: concept string (everything before brackets)
        # Group 2: content inside brackets (empty string for [], digits for [5])
        # Group 3: presence marker symbol (None, "?", "??", or "!")
        # `X?[]`, a list whose items may be missing, is the one form putting a marker before brackets.
        has_optional_items = stuff_spec_str.endswith(OPTIONAL_ITEMS_SUFFIX)
        if has_optional_items:
            stuff_spec_str = f"{stuff_spec_str.removesuffix(OPTIONAL_ITEMS_SUFFIX)}[]"
        pattern = r"^(.+?)(?:\[(\d*)\])?(\?\??|!)?$"
        match = re.match(pattern, stuff_spec_str)

        if not match:
            msg = f"Invalid input stuff spec string: {stuff_spec_str}"
            raise InputStuffSpecsFactoryError(msg)

        concept_ref_or_code = match.group(1)
        multiplicity_str = match.group(2)
        marker_symbol = match.group(3)

        # Validate and resolve concept string with domain
        try:
            validate_concept_ref_or_code(concept_ref_or_code=concept_ref_or_code)
        except ConceptStringError as exc:
            msg = f"Invalid concept string '{concept_ref_or_code}' when trying to make an 'StuffSpec' from string: {exc}"
            raise InputStuffSpecsFactoryError(msg) from exc

        concept_ref_with_domain = ConceptFactory.make_concept_ref_with_domain_from_concept_ref_or_code(
            domain_code=domain_code,
            concept_ref_or_code=concept_ref_or_code,
        )

        # The bracket suffix becomes a multiplicity in exactly one place, shared with the io-ref parser,
        # so this factory cannot rule a `[N]` slot differently from the rest of the chain.
        multiplicity: VariableMultiplicity | None = multiplicity_from_bracket_content(bracket_content=multiplicity_str)

        concept = concept_provider.get_required_concept(concept_ref=concept_ref_with_domain)
        return StuffSpec(
            concept=concept, multiplicity=multiplicity, presence=presence_from_symbol(symbol=marker_symbol), optional_items=has_optional_items
        )
