"""The contract-fact judgments that need the library's concepts: sites typed by a concept, file formats, and file-valued outputs.

A blueprint judges the contract facts of a site whose value class it knows: a structure field typed by a field type. A
site typed by a concept, a `concept` field, an input slot, a concept's `unit` on a refinement of another declared concept,
holds the value class of that concept, which only the library's concepts decide (spec: mthds-format.md, "Value Classes" and
"Input slot declarations"). So do the outputs an `output_filename` needs to be file-valued (spec: "Naming Produced Files").
This module judges them over the qualified crate, once the batch's concepts are merged, before any pipe is built.

A site whose concept the crate cannot see, a cross-package reference or a concept an earlier load holds, is left alone: the
runtime's own validation of its values still applies, and nothing is refused on a guess.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from mthds.protocol.problem.registry import MethodOptionalUnhandledSite

from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.concept_blueprint import ConceptBlueprint
from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.exceptions import PipelexBundleBlueprintValidationErrorData, PipesAndConceptValidationErrorData
from pipelex.core.pipes.variable_multiplicity import parse_concept_with_multiplicity
from pipelex.core.qualified_ref import QualifiedRef
from pipelex.language.contract_facts import (
    ContractFactFinding,
    ContractFactKey,
    ContractFactReason,
    FactSiteType,
    ValueClass,
    applicability_findings,
    value_findings,
)
from pipelex.language.file_formats import (
    FILE_FORMATS_KEY,
    FileFormat,
    file_class_of_site_kind,
    inapplicable_tokens,
    inapplicable_tokens_message,
    not_a_file_site_message,
    widening_tokens,
)
from pipelex.language.intent_hints import HintSiteValueKind
from pipelex.libraries.concept.exceptions import ConceptLibraryError
from pipelex.libraries.concept_value_kinds import CrateConceptKinds
from pipelex.libraries.crate_qualification import QualifiedCrateContent
from pipelex.libraries.library_crate import SignatureSlotFileFormats
from pipelex.mthds_parsing.pipelex_bundle_blueprint import PipeBlueprintUnion
from pipelex.pipe_machinery.pipe_blueprint import InputSlotBlueprint, slot_concept_spec
from pipelex.pipe_operators.doc_gen.pipe_doc_gen_blueprint import PipeDocGenBlueprint
from pipelex.pipe_operators.img_gen.pipe_img_gen_blueprint import PipeImgGenBlueprint
from pipelex.pipe_operators.speech_gen.pipe_speech_gen_blueprint import PipeSpeechGenBlueprint
from pipelex.tools.jinja2.exceptions import Jinja2DetectVariablesError
from pipelex.tools.jinja2.jinja2_item_guards import detect_unguarded_item_reads
from pipelex.tools.jinja2.jinja2_optional_guards import detect_unguarded_optional_references
from pipelex.tools.jinja2.jinja2_parsing import are_authored_templates_trusted
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.validation_error_types import PipeValidationErrorType


def ensure_contract_fact_sites_valid(
    *,
    qualified: QualifiedCrateContent,
    source_map: dict[str, str],
    held_concepts: Mapping[str, Concept] | None = None,
    signature_file_formats: Mapping[str, Sequence[SignatureSlotFileFormats]] | None = None,
) -> None:
    """Refuse every contract fact, `choices`, `file_formats` or `output_filename` whose site's concept rules it out, and every
    step whose file format its output's or its template's file formats do not hold.

    Args:
        qualified: The qualified crate content of the batch being loaded.
        source_map: The source file of each crate key, for the items' locators.
        held_concepts: The concepts the library already holds, by the key it holds them under, each as its own load
            resolved it, for a site whose concept the batch does not declare: a dependency's or an earlier batch's. Its
            value kind and its effective file formats are read from it, so a slot or a field it types is judged as one
            the batch declares is.
        signature_file_formats: The `file_formats` each signature of a pipe lists on a slot, as written, by pipe ref
            (`LibraryCrate.signature_file_formats`). Each is judged against the slot's concept as the pipe's own list is,
            and located in the signature's file: the crate's pipe carries the reconciled list, which an implementation
            narrowing a signature may leave short of a token the signature promises and the concept rules out.

    Raises:
        ConceptLibraryError: With one item per fault, concept-owned faults as blueprint items and pipe-owned ones as pipe
            items, as the concept-reference resolution reports them.
    """
    held = held_concepts or {}
    kinds = CrateConceptKinds(concepts=qualified.concepts, held_concepts=held)
    formats = CrateFileFormats(
        concepts=qualified.concepts,
        held_file_formats={
            concept_key: held_concept.meaning_facts.file_formats
            for concept_key, held_concept in held.items()
            if held_concept.meaning_facts is not None and held_concept.meaning_facts.file_formats is not None
        },
    )
    concept_items: list[PipelexBundleBlueprintValidationErrorData] = []
    pipe_items: list[PipesAndConceptValidationErrorData] = []

    for concept_ref, value in sorted(qualified.concepts.items()):
        if not isinstance(value, ConceptBlueprint):
            continue
        parsed_ref = QualifiedRef.parse(concept_ref)
        domain_code = parsed_ref.domain_path
        concept_code = parsed_ref.local_code
        concept_path = f"concept.{concept_code}"
        source = source_map.get(concept_ref)
        concept_kind = kinds.kind_of(concept_ref=concept_ref)
        if value.unit is not None and value.refines and concept_kind is not None:
            # A unit on a refinement the blueprint could not judge: the chain decides it now.
            if not concept_kind.is_number_valued:
                finding = ContractFactFinding(
                    ContractFactKey.UNIT,
                    ContractFactReason.INAPPLICABLE,
                    "'unit' is allowed only on a concept whose refinement chain reaches native.Number, and this concept is not number-valued",
                )
                concept_items.append(
                    _concept_item(finding=finding, site_path=concept_path, domain_code=domain_code, concept_code=concept_code, source=source)
                )
        if value.file_formats is not None and (
            concept_formats_finding := _concept_file_formats_finding(value=value, concept_kind=concept_kind, formats=formats)
        ):
            concept_items.append(
                _concept_item(
                    finding=concept_formats_finding, site_path=concept_path, domain_code=domain_code, concept_code=concept_code, source=source
                )
            )
        if not isinstance(value.structure, dict):
            continue
        for field_name, field in value.structure.items():
            if not isinstance(field, ConceptStructureBlueprint) or not field.is_concept_typed or not field.concept_ref:
                continue
            if field.file_formats is not None and (
                field_formats_finding := _site_file_formats_finding(
                    site_formats=field.file_formats,
                    kind=kinds.kind_of(concept_ref=field.concept_ref),
                    concept_formats=formats.effective(concept_ref=field.concept_ref),
                    site="a field",
                )
            ):
                concept_items.append(
                    _concept_item(
                        finding=field_formats_finding,
                        site_path=f"{concept_path}.structure.{field_name}",
                        domain_code=domain_code,
                        concept_code=concept_code,
                        source=source,
                    )
                )
                continue
            facts = field.contract_facts
            if not facts:
                continue
            kind = kinds.kind_of(concept_ref=field.concept_ref)
            if kind is None:
                continue
            field_findings = _site_findings(
                facts=facts, value_class=_class_of(kind=kind), is_slot=False, has_choices=False, default_value=field.default_value
            )
            if field_findings:
                concept_items.append(
                    _concept_item(
                        finding=field_findings[0],
                        site_path=f"{concept_path}.structure.{field_name}",
                        domain_code=domain_code,
                        concept_code=concept_code,
                        source=source,
                    )
                )

    for pipe_ref, blueprint in sorted(qualified.pipes.items()):
        parsed_ref = QualifiedRef.parse(pipe_ref)
        domain_code = parsed_ref.domain_path
        pipe_code = parsed_ref.local_code
        source = source_map.get(pipe_ref)
        refused_slots: set[str] = set()
        for slot_name, slot_value in (blueprint.inputs or {}).items():
            if not isinstance(slot_value, InputSlotBlueprint):
                continue
            facts = slot_value.contract_facts
            kind = kinds.kind_of_slot(concept_spec=slot_value.concept)
            findings: list[ContractFactFinding] = []
            if slot_value.file_formats is not None and (
                file_formats_finding := _site_file_formats_finding(
                    site_formats=slot_value.file_formats,
                    kind=kind,
                    concept_formats=formats.effective(concept_ref=parse_concept_with_multiplicity(slot_value.concept).concept_ref_or_code),
                    site="an input slot",
                )
            ):
                findings.append(file_formats_finding)
            if not findings and kind is not None and (facts or slot_value.choices is not None):
                findings = _site_findings(facts=facts, value_class=_class_of(kind=kind), is_slot=True, has_choices=slot_value.choices is not None)
            if findings:
                finding = findings[0]
                site_path = f"pipe.{pipe_code}.inputs.{slot_name}"
                pipe_items.append(
                    PipesAndConceptValidationErrorData(
                        error_type=PipeValidationErrorType.CONTRACT_FACT_INVALID,
                        domain_code=domain_code,
                        source=source,
                        pipe_code=pipe_code,
                        field_name=f"inputs.{slot_name}",
                        variable_names=[slot_name],
                        field_path=site_path,
                        message=f"Input '{slot_name}' of pipe '{pipe_code}': {finding.message}",
                        params=_fact_params(finding=finding, site_path=site_path),
                    )
                )
                refused_slots.add(slot_name)
        for authored in (signature_file_formats or {}).get(pipe_ref, ()):
            winning_slot = (blueprint.inputs or {}).get(authored.slot_name)
            if authored.slot_name in refused_slots or winning_slot is None:
                continue
            slot_concept = slot_concept_spec(winning_slot)
            signature_finding = _site_file_formats_finding(
                site_formats=authored.file_formats,
                kind=kinds.kind_of_slot(concept_spec=slot_concept),
                concept_formats=formats.effective(concept_ref=parse_concept_with_multiplicity(slot_concept).concept_ref_or_code),
                site="an input slot",
            )
            if signature_finding is None:
                continue
            refused_slots.add(authored.slot_name)
            site_path = f"pipe.{pipe_code}.inputs.{authored.slot_name}"
            pipe_items.append(
                PipesAndConceptValidationErrorData(
                    error_type=PipeValidationErrorType.CONTRACT_FACT_INVALID,
                    domain_code=domain_code,
                    source=authored.source,
                    pipe_code=pipe_code,
                    field_name=f"inputs.{authored.slot_name}",
                    variable_names=[authored.slot_name],
                    field_path=site_path,
                    message=f"Input '{authored.slot_name}' of the signature of pipe '{pipe_code}': {signature_finding.message}",
                    params=_fact_params(finding=signature_finding, site_path=site_path),
                )
            )
        if (
            step_item := _step_format_item(blueprint=blueprint, formats=formats, domain_code=domain_code, pipe_code=pipe_code, source=source)
        ) is not None:
            pipe_items.append(step_item)
        if blueprint.output_filename is not None:
            unguarded_item = _unguarded_output_filename_item(
                output_filename=blueprint.output_filename,
                concept_specs=blueprint.inputs_concept_specs or {},
                domain_code=domain_code,
                pipe_code=pipe_code,
                source=source,
            )
            if unguarded_item is not None:
                pipe_items.append(unguarded_item)
            output_kind = kinds.kind_of(concept_ref=parse_concept_with_multiplicity(blueprint.output).concept_ref_or_code)
            if output_kind is not None and not output_kind.is_file_valued:
                pipe_items.append(
                    PipesAndConceptValidationErrorData(
                        error_type=None,
                        domain_code=domain_code,
                        source=source,
                        pipe_code=pipe_code,
                        field_name="output_filename",
                        field_path=f"pipe.{pipe_code}.output_filename",
                        message=(
                            f"`output_filename` is allowed only on an operator whose output is file-valued (an Image, a Document or an Audio), "
                            f"and the output '{blueprint.output}' of pipe '{pipe_code}' is not"
                        ),
                    )
                )

    if concept_items or pipe_items:
        messages = [item.message for item in concept_items] + [item.message for item in pipe_items]
        msg = "Contract facts that do not apply where they are written:\n  - " + "\n  - ".join(messages)
        raise ConceptLibraryError(msg, blueprint_validation_errors=concept_items, pipe_concept_validation_errors=pipe_items)


def _unguarded_output_filename_item(
    *,
    output_filename: str,
    concept_specs: dict[str, str],
    domain_code: str | None,
    pipe_code: str,
    source: str | None,
) -> PipesAndConceptValidationErrorData | None:
    """The fault of an `output_filename` reading an optional input, or a field of an item that may be missing, with no guard, as a
    template does (spec: mthds-format.md, "Naming Produced Files"): `method.optional_unhandled` at the `template` site.
    """
    if are_authored_templates_trusted():
        return None
    parsed_specs = {name: parse_concept_with_multiplicity(spec) for name, spec in concept_specs.items()}
    optional_names = {name for name, parsed_spec in parsed_specs.items() if parsed_spec.presence.is_optional}
    list_names = {name for name, parsed_spec in parsed_specs.items() if parsed_spec.optional_items}
    if not optional_names and not list_names:
        return None
    try:
        findings = detect_unguarded_optional_references(
            template_category=TemplateCategory.BASIC, template_source=output_filename, optional_variable_names=optional_names
        )
        item_reads = detect_unguarded_item_reads(
            template_category=TemplateCategory.BASIC, template_source=output_filename, list_variable_names=list_names
        )
    except Jinja2DetectVariablesError:
        # A template that does not parse is reported by the blueprint, never twice.
        return None
    variable_name: str
    message: str
    if findings:
        finding = findings[0]
        variable_name = finding.variable_name
        message = (
            f"In the output_filename of pipe '{pipe_code}', the reference '{{{{ {finding.path} }}}}' uses the optional input "
            f"'{variable_name}' unguarded: wrap it in `{{% if {variable_name} %}}...{{% endif %}}` or use an "
            f"inline conditional"
        )
    elif item_reads:
        item_read = item_reads[0]
        variable_name = item_read.variable_name
        message = (
            f"In the output_filename of pipe '{pipe_code}', '{item_read.path}' reads a field of an item of '{variable_name}', and the "
            f"items of a list declared '{concept_specs[variable_name]}' may be missing. {item_read.remedy}"
        )
    else:
        return None
    return PipesAndConceptValidationErrorData(
        error_type=PipeValidationErrorType.OPTIONAL_INPUT_UNGUARDED,
        domain_code=domain_code,
        source=source,
        pipe_code=pipe_code,
        field_name="output_filename",
        variable_names=[variable_name],
        field_path=f"pipe.{pipe_code}.output_filename",
        message=message,
        params={"input": variable_name, "site": MethodOptionalUnhandledSite.TEMPLATE},
    )


class CrateFileFormats:
    """The effective file formats of the concepts a qualified crate names, each walked once along its refinement chain.

    A concept's effective list is its own when it declares one, else the nearest base's, whole. A native declares none. A
    concept the crate does not declare is read from the formats the library already resolved for it, when it holds it.
    """

    def __init__(self, *, concepts: Mapping[str, ConceptBlueprint | str], held_file_formats: Mapping[str, list[str] | None]) -> None:
        self._concepts = concepts
        self._held = held_file_formats
        self._cache: dict[str, list[str] | None] = {}

    def effective(self, *, concept_ref: str) -> list[str] | None:
        """The effective file formats of a concept, `None` when it has none or when nothing can tell."""
        if concept_ref in self._cache:
            return self._cache[concept_ref]
        seen: set[str] = set()
        current_ref = concept_ref
        found: list[str] | None = None
        # Iterative on purpose, like every other chain walker: a deep legal chain must not raise a RecursionError.
        while current_ref not in seen:
            seen.add(current_ref)
            if NativeConceptCode.is_native_concept_ref_or_code(concept_ref_or_code=current_ref):
                break
            value = self._concepts.get(current_ref)
            if value is None:
                found = self._held.get(current_ref)
                break
            if isinstance(value, str):
                break
            if value.file_formats is not None:
                found = value.file_formats
                break
            if not value.refines:
                break
            current_ref = value.refines
        self._cache[concept_ref] = found
        return found

    def base_effective(self, *, value: ConceptBlueprint) -> list[str] | None:
        """The effective file formats of the concept a concept refines, which its own list may only narrow."""
        if not value.refines:
            return None
        return self.effective(concept_ref=value.refines)


def _concept_file_formats_finding(
    *, value: ConceptBlueprint, concept_kind: HintSiteValueKind | None, formats: CrateFileFormats
) -> ContractFactFinding | None:
    """The fault of a concept's own `file_formats` that its chain decides: a refinement of a declared concept that holds no
    file, a token its file class does not take, or a token its base's effective formats exclude. What the blueprint alone
    judged (a list's shape, a concept refining a native) is not judged twice.
    """
    own_formats = value.file_formats
    if own_formats is None:
        return None
    if value.known_file_class is None and concept_kind is not None:
        file_class = file_class_of_site_kind(site_kind=concept_kind)
        if file_class is None:
            return ContractFactFinding(FILE_FORMATS_KEY, ContractFactReason.INAPPLICABLE, not_a_file_site_message(site="a concept"))
        if wrong_tokens := inapplicable_tokens(formats=own_formats, file_class=file_class):
            return ContractFactFinding(
                FILE_FORMATS_KEY, ContractFactReason.INAPPLICABLE, inapplicable_tokens_message(tokens=wrong_tokens, file_class=file_class)
            )
    base_formats = formats.base_effective(value=value)
    if widening := widening_tokens(formats=own_formats, narrowed=base_formats):
        return ContractFactFinding(
            FILE_FORMATS_KEY,
            ContractFactReason.CONTRADICTORY,
            f"'file_formats' names {_named(tokens=widening)}, which the concept it refines, '{value.refines}', excludes "
            f"(its formats: {', '.join(base_formats or [])}): a refinement's list may only narrow its base's",
        )
    return None


def _site_file_formats_finding(
    *,
    site_formats: list[str],
    kind: HintSiteValueKind | None,
    concept_formats: list[str] | None,
    site: str,
) -> ContractFactFinding | None:
    """The fault of a field's or a slot's own `file_formats`: a site that holds no file, a token its file class does not take,
    or a token outside the effective formats of the concept typing it. A site whose concept nothing can classify is judged
    on the concept's formats alone, when the library holds them.
    """
    if kind is not None:
        file_class = file_class_of_site_kind(site_kind=kind)
        if file_class is None:
            return ContractFactFinding(FILE_FORMATS_KEY, ContractFactReason.INAPPLICABLE, not_a_file_site_message(site=site))
        if wrong_tokens := inapplicable_tokens(formats=site_formats, file_class=file_class):
            return ContractFactFinding(
                FILE_FORMATS_KEY, ContractFactReason.INAPPLICABLE, inapplicable_tokens_message(tokens=wrong_tokens, file_class=file_class)
            )
    if widening := widening_tokens(formats=site_formats, narrowed=concept_formats):
        return ContractFactFinding(
            FILE_FORMATS_KEY,
            ContractFactReason.CONTRADICTORY,
            f"'file_formats' names {_named(tokens=widening)}, which the concept typing {site.removeprefix('a ').removeprefix('an ')} excludes "
            f"(its formats: {', '.join(concept_formats or [])}): {site}'s list may only narrow its concept's",
        )
    return None


def _named(*, tokens: list[str]) -> str:
    return ", ".join(f"'{token}'" for token in tokens)


def _step_format_item(
    *,
    blueprint: PipeBlueprintUnion,
    formats: CrateFileFormats,
    domain_code: str | None,
    pipe_code: str,
    source: str | None,
) -> PipesAndConceptValidationErrorData | None:
    """The fault of a step naming the format of the file it writes that its output's effective file formats do not hold, or a
    `PipeDocGen` whose `template_input` slot's effective file formats do not hold its `format` (spec: mthds-format.md, "Steps
    that name their file's format"). A step naming no format, and a site with no effective formats, are not checked.
    """
    named_format: FileFormat
    format_key: str
    template_input: str | None = None
    match blueprint:
        case PipeImgGenBlueprint(output_format=output_format) if output_format is not None:
            named_format = FileFormat(output_format)
            format_key = "output_format"
        case PipeSpeechGenBlueprint(output_format=output_format) if output_format is not None:
            named_format = output_format.file_format
            format_key = "output_format"
        case PipeDocGenBlueprint():
            named_format = FileFormat(blueprint.format)
            format_key = "format"
            template_input = blueprint.template_input
        case _:
            return None
    field_path = f"pipe.{pipe_code}.{format_key}"
    output_formats = formats.effective(concept_ref=parse_concept_with_multiplicity(blueprint.output).concept_ref_or_code)
    message: str | None = None
    if output_formats is not None and named_format not in output_formats:
        message = (
            f"Pipe '{pipe_code}' writes a '{named_format}' file ({format_key}), which its output '{blueprint.output}' cannot be: "
            f"its file formats are {', '.join(output_formats)}"
        )
    elif template_input is not None:
        slot_value = (blueprint.inputs or {}).get(template_input)
        if slot_value is not None:
            template_formats = (
                slot_value.file_formats
                if isinstance(slot_value, InputSlotBlueprint) and slot_value.file_formats is not None
                else formats.effective(concept_ref=parse_concept_with_multiplicity(slot_concept_spec(slot_value)).concept_ref_or_code)
            )
            if template_formats is not None and named_format not in template_formats:
                message = (
                    f"Pipe '{pipe_code}' fills its template input '{template_input}' to write a '{named_format}' file, and that input's "
                    f"file formats ({', '.join(template_formats)}) do not hold '{named_format}'"
                )
    if message is None:
        return None
    finding = ContractFactFinding(FILE_FORMATS_KEY, ContractFactReason.CONTRADICTORY, message)
    return PipesAndConceptValidationErrorData(
        error_type=PipeValidationErrorType.CONTRACT_FACT_INVALID,
        domain_code=domain_code,
        source=source,
        pipe_code=pipe_code,
        field_name=format_key,
        field_path=field_path,
        message=message,
        params=_fact_params(finding=finding, site_path=field_path),
    )


def _class_of(*, kind: HintSiteValueKind | None) -> ValueClass | None:
    return ValueClass.of_site_kind(site_kind=kind) if kind is not None else None


def _site_findings(
    *,
    facts: dict[str, Any],
    value_class: ValueClass | None,
    is_slot: bool,
    has_choices: bool,
    default_value: Any = None,
) -> list[ContractFactFinding]:
    """The faults of a site typed by a concept: facts its class rules out, then examples and a default breaking its facts."""
    findings = applicability_findings(facts=facts, value_class=value_class, is_slot=is_slot, has_choices=has_choices)
    if findings or value_class is None:
        return findings
    return value_findings(facts=facts, site_type=FactSiteType.of_concept_class(value_class=value_class), default_value=default_value)


def _fact_params(*, finding: ContractFactFinding, site_path: str) -> dict[str, Any]:
    """The parameters of the standard's `method.contract_fact_invalid`, carried whichever code the item takes."""
    return {"fact": finding.fact, "reason": finding.reason, "field_path": site_path}


def _concept_item(
    *,
    finding: ContractFactFinding,
    site_path: str,
    domain_code: str | None,
    concept_code: str,
    source: str | None,
) -> PipelexBundleBlueprintValidationErrorData:
    return PipelexBundleBlueprintValidationErrorData(
        error_type=PipeValidationErrorType.CONTRACT_FACT_INVALID,
        domain_code=domain_code,
        source=source,
        concept_code=concept_code,
        field_path=site_path,
        message=f"At '{site_path}': {finding.message}",
        params=_fact_params(finding=finding, site_path=site_path),
    )
