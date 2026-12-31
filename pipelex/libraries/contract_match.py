"""Normalized contract conformance for the library merge.

When a forward-declared header (a ``PipeSignature``) and its concrete definition collide in the
library merge, their contracts must agree. The two declarations may spell the same concept
differently — a header's bare ``Brief`` and a definition's domain-qualified ``thisdomain.Brief``
denote the *same* concept, as do native ``Text`` and ``native.Text``. A raw-string comparison
would reject these as a false mismatch.

``contracts_match`` normalizes each concept reference to a canonical identity *string* before
comparing, so equivalent spellings reconcile. This is normalization for *identity* only — it is NOT
refinement substitutability (covariant output / contravariant inputs); that stays the dry-run's job,
which re-validates the parent against the concrete's real contract.
"""

import re
from typing import TypeVar

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.pipes.variable_multiplicity import MULTIPLICITY_PATTERN, multiplicity_from_bracket_content
from pipelex.core.qualified_ref import QualifiedRef
from pipelex.pipe_machinery.pipe_blueprint import InputSlotBlueprint, PipeBlueprint

PipeBlueprintType = TypeVar("PipeBlueprintType", bound=PipeBlueprint)


def _canonical_concept_spec(spec: str, *, domain_code: str) -> str:
    """Normalize a raw concept spec to a canonical identity string.

    The multiplicity suffix is compared *as text* (``""`` / ``"[]"`` / ``"[N]"``), so ``Brief[]`` (a
    variable-length list) never conflates with a fixed count. Comparing the *parsed* multiplicity
    instead would: ``parse_concept_with_multiplicity`` maps ``[]`` to ``True``, and Python evaluates
    ``True == 1`` as true. Keeping the suffix as text also means a ``[0]`` spec compares as a literal
    rather than raising.

    The one collapse the text comparison must apply is ``[1]``, which denotes the same slot as the bare
    spelling — so a header's ``Brief`` and a definition's ``Brief[1]`` are one contract, not a mismatch.
    The suffix is projected through the shared multiplicity rule to decide that, rather than tested for
    the literal ``"1"``, so this function cannot come to rule a count differently from the parser.

    The presence marker (``"?"`` / ``"??"`` / ``"!"``) is likewise preserved verbatim, so ``Brief`` and
    ``Brief?`` denote different contracts (D5: method-boundary signatures are explicit about
    optionality, so a header and its definition must agree on the marker).

    The concept part is canonicalized so equivalent spellings collapse to one identity:

    - native (``Text`` or ``native.Text``) -> the bare native code (``Text``);
    - external-domain qualified -> kept verbatim (belongs to another domain);
    - bare / same-domain -> qualified to ``domain.Code`` so a header's ``Brief`` and a definition's
      ``thisdomain.Brief`` compare equal.

    A spec the multiplicity pattern does not cover (e.g. a cross-package ``alias->...`` ref, which
    cannot appear in a blueprint's ``inputs``/``output`` but is handled defensively) is returned
    verbatim — it is already unambiguous.
    """
    match = re.match(MULTIPLICITY_PATTERN, spec)
    if match is None:
        return spec
    concept_ref_or_code = match.group("concept")
    bracket_content = match.group("brackets")  # None -> no brackets; "" -> "[]"; digits -> "[N]"
    marker_symbol = match.group("marker") or ""  # None -> no marker; "?" / "??" / "!" kept verbatim
    if bracket_content is not None and multiplicity_from_bracket_content(bracket_content=bracket_content) is None:
        bracket_content = None  # the suffix collapsed: `[1]` IS the bare spelling
    # `?[]` is a suffix of its own: a list whose items may be missing is another contract than `[]`.
    suffix = match.group("optional_items") or ("" if bracket_content is None else f"[{bracket_content}]") + marker_symbol

    if NativeConceptCode.is_native_concept_ref_or_code(concept_ref_or_code):
        return f"{QualifiedRef.parse(concept_ref_or_code).local_code}{suffix}"
    ref = QualifiedRef.parse(concept_ref_or_code)
    if ref.is_external_to(domain_code):
        return f"{concept_ref_or_code}{suffix}"
    return f"{ConceptFactory.make_concept_ref_with_domain(domain_code=domain_code, concept_code=ref.local_code)}{suffix}"


def contracts_match(*, existing: PipeBlueprint, incoming: PipeBlueprint, domain_code: str) -> bool:
    """True if two declarations of the same pipe denote the same contract after normalization.

    Both declarations share ``domain_code`` (they collided on the same qualified ``pipe_ref``), so
    same-domain bare and qualified spellings of a concept canonicalize to one identity. A missing
    ``inputs`` and an empty ``inputs`` are treated alike. Input *names* must match exactly — they are
    variable names, not concepts.
    """
    # Hints are non-normative, so contract identity reads the concept-spec projection: a hinted slot
    # and its hint-free twin denote the same contract (`x = { concept = "S" }` ≡ `x = "S"`).
    existing_inputs = {name: _canonical_concept_spec(spec, domain_code=domain_code) for name, spec in (existing.inputs_concept_specs or {}).items()}
    incoming_inputs = {name: _canonical_concept_spec(spec, domain_code=domain_code) for name, spec in (incoming.inputs_concept_specs or {}).items()}
    if existing_inputs != incoming_inputs:
        return False
    return _canonical_concept_spec(existing.output, domain_code=domain_code) == _canonical_concept_spec(incoming.output, domain_code=domain_code)


def slot_file_formats(slot_value: "str | InputSlotBlueprint") -> list[str] | None:  # kw-only: ignore
    """The `file_formats` an input slot lists, `None` for the string form or a table listing none."""
    return None if isinstance(slot_value, str) else slot_value.file_formats


def widened_file_format_slots(*, signature: PipeBlueprint, implementation: PipeBlueprint) -> list[str]:
    """The input slots whose `file_formats` the implementation widens past its signature's, in the signature's order.

    A signature's slot listing formats promises a caller that the pipe takes files in those and no other: an implementation
    whose same slot lists a format the signature leaves out takes a file the signature refuses, which a contract-only
    reader of the signature cannot foresee. An implementation slot listing none, or a subset, keeps the promise.
    """
    widened: list[str] = []
    implementation_inputs = implementation.inputs or {}
    for slot_name, signature_slot in (signature.inputs or {}).items():
        signature_formats = slot_file_formats(signature_slot)
        implementation_slot = implementation_inputs.get(slot_name)
        if signature_formats is None or implementation_slot is None:
            continue
        implementation_formats = slot_file_formats(implementation_slot)
        if implementation_formats is not None and not set(implementation_formats) <= set(signature_formats):
            widened.append(slot_name)
    return widened


def with_signature_file_formats(*, signature: PipeBlueprint, implementation: PipeBlueprintType) -> PipeBlueprintType:
    """The implementation, each slot it writes with no `file_formats` taking its signature's list.

    The signature's list holds for the pipe it declares whichever declaration wins the merge, so a slot the implementation
    leaves unlisted is checked against the signature's formats, as a caller reading the signature expects.
    """
    implementation_inputs = dict(implementation.inputs or {})
    is_changed = False
    for slot_name, signature_slot in (signature.inputs or {}).items():
        signature_formats = slot_file_formats(signature_slot)
        implementation_slot = implementation_inputs.get(slot_name)
        if signature_formats is None or implementation_slot is None or slot_file_formats(implementation_slot) is not None:
            continue
        if isinstance(implementation_slot, str):
            implementation_inputs[slot_name] = InputSlotBlueprint(concept=implementation_slot, file_formats=list(signature_formats))
        else:
            implementation_inputs[slot_name] = implementation_slot.model_copy(update={"file_formats": list(signature_formats)})
        is_changed = True
    if not is_changed:
        return implementation
    return implementation.model_copy(update={"inputs": implementation_inputs})
