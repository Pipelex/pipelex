from typing import TYPE_CHECKING, NamedTuple

from mthds.protocol.problem.registry import CoreCode, MethodNameConflictConflict

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.domains.domain_blueprint import DomainBlueprint
from pipelex.libraries.collision_messages import DeclarationKind, duplicate_ref_items, duplicate_ref_msg
from pipelex.libraries.concept.exceptions import ConceptLibraryError
from pipelex.libraries.contract_match import contracts_match, slot_file_formats, widened_file_format_slots, with_signature_file_formats
from pipelex.libraries.domain.domain_metadata_merge import merge_domain_metadata_field
from pipelex.libraries.library_crate import LibraryCrate, SignatureSlotFileFormats
from pipelex.libraries.pipe.exceptions import PipeLibraryError
from pipelex.mthds_parsing.pipelex_bundle_blueprint import ElaborationMetadata, PipeBlueprintUnion, PipelexBundleBlueprint
from pipelex.pipe_machinery.pipe_blueprint import InputSlotBlueprint
from pipelex.pipe_machinery.pipe_factory import PipeFactory

if TYPE_CHECKING:
    from pipelex.core.concepts.concept_blueprint import ConceptBlueprint
    from pipelex.core.method_trees.tree_bundle import TreeBundleRef


class PipeDeclaration(NamedTuple):
    """One declaration of a pipe: its blueprint paired with the bundle file it came from.

    Used by the library merge to reconcile two declarations of the same pipe_ref while keeping
    the winning blueprint and its source together (so source_map always follows the winner).
    """

    blueprint: PipeBlueprintUnion
    source: str | None


class _PipeDeclarationSite(NamedTuple):
    """One declaration of a pipe with what its bundle brings with it, which follows the declaration if it wins the pipe."""

    declaration: PipeDeclaration
    domain_code: str
    tree_bundle_ref: "TreeBundleRef | None"
    """The method tree of the declaring bundle, which a step resolves the files it names in."""
    elaboration: ElaborationMetadata | None
    """How the bundle elaborator made the declaration, when it did."""
    result_line: str | None
    """The declaring bundle's manifest result line, when the pipe is that manifest's main pipe."""


class LibraryCrateFactory:
    """Builds a LibraryCrate from parsed bundle blueprints."""

    @classmethod
    def make_from_blueprints(
        cls,
        blueprints: list[PipelexBundleBlueprint],
    ) -> LibraryCrate:
        """Build a LibraryCrate from parsed bundle blueprints.

        For each bundle:
        1. Qualify concept codes with the bundle's domain -> concept_ref keys
        2. Qualify pipe codes with the bundle's domain -> pipe_ref keys
        3. Preserve string-described concepts as-is (no normalization to ConceptBlueprint)
        4. Collect domain metadata (order-independent, omission-quiet merge per domain code)
        5. Track source file for each concept_ref and pipe_ref
        6. Detect duplicate refs across bundles (raise ConceptLibraryError / PipeLibraryError)
        7. Carry the manifest's result line on the main pipe a loader marked a bundle as defining
        8. Compute SHA-256 fingerprint

        Args:
            blueprints: List of parsed MTHDS bundle blueprints, each naming the method tree it belongs to, if any

        Returns:
            A LibraryCrate with all content merged and fingerprinted
        """
        concepts: dict[str, ConceptBlueprint | str] = {}
        pipes: dict[str, PipeBlueprintUnion] = {}
        domains: dict[str, DomainBlueprint] = {}
        source_map: dict[str, str] = {}
        tree_bundles: dict[str, TreeBundleRef] = {}
        elaboration_metadata: dict[str, ElaborationMetadata] = {}
        result_lines: dict[str, str] = {}
        signature_file_formats: dict[str, list[SignatureSlotFileFormats]] = {}
        declarations: dict[str, list[_PipeDeclarationSite]] = {}

        for blueprint in blueprints:
            domain_code = blueprint.domain
            source = blueprint.source
            # The method tree the bundle belongs to, by digest, which a step reading a file the bundle names resolves it
            # in; None for a bundle parsed from a string with no file submitted beside it.
            tree_bundle_ref = blueprint.tree_bundle.make_ref() if blueprint.tree_bundle is not None else None

            # Domain metadata: order-independent, omission-quiet merge (see merge_domain_metadata_field).
            if domain_code not in domains:
                domains[domain_code] = DomainBlueprint(
                    source=source,
                    code=domain_code,
                    description=blueprint.description or "",
                    system_prompt=blueprint.system_prompt,
                    main_pipe=blueprint.main_pipe,
                )
            else:
                # Fold this file's domain metadata into the established blueprint: an omitted field
                # defers to whichever same-domain file declared it, so the root's header wins over
                # membership-only siblings regardless of load order. `main_pipe` is crate metadata
                # too: codegen consumers use it to select the default pipe, even though the runtime
                # Domain currently drops it.
                existing = domains[domain_code]
                existing.description = (
                    merge_domain_metadata_field(
                        domain_code=domain_code,
                        metadata_field="description",
                        established=existing.description,
                        incoming=blueprint.description,
                        show_values_on_conflict=True,
                    )
                    or ""
                )
                existing.system_prompt = merge_domain_metadata_field(
                    domain_code=domain_code,
                    metadata_field="system_prompt",
                    established=existing.system_prompt,
                    incoming=blueprint.system_prompt,
                    show_values_on_conflict=False,
                )
                existing.main_pipe = merge_domain_metadata_field(
                    domain_code=domain_code,
                    metadata_field="main_pipe",
                    established=existing.main_pipe,
                    incoming=blueprint.main_pipe,
                    show_values_on_conflict=True,
                )

            # Concepts
            if blueprint.concept is not None:
                for concept_code, value in blueprint.concept.items():
                    concept_ref = ConceptFactory.make_concept_ref_with_domain(domain_code=domain_code, concept_code=concept_code)
                    if concept_ref in concepts:
                        raise (
                            ConceptLibraryError(
                                duplicate_ref_msg(
                                    ref_kind=DeclarationKind.CONCEPT,
                                    ref=concept_ref,
                                    existing_source=source_map.get(concept_ref),
                                    incoming_source=source,
                                ),
                                blueprint_validation_errors=duplicate_ref_items(
                                    ref_kind=DeclarationKind.CONCEPT,
                                    ref=concept_ref,
                                    existing_source=source_map.get(concept_ref),
                                    incoming_source=source,
                                ),
                            )
                            .with_error_code(CoreCode.METHOD_NAME_CONFLICT)
                            .with_params(name=concept_ref, conflict=MethodNameConflictConflict.DUPLICATE_DECLARATION)
                        )
                    concepts[concept_ref] = value
                    if source:
                        source_map[concept_ref] = source

            # Pipes: every declaration is collected, and a pipe declared more than once is reconciled once all of them are
            # known, so the declaration that wins it, and the lists its signatures promise, never depend on bundle order.
            if blueprint.pipe is not None:
                main_pipe_result_line = blueprint.main_pipe_result_line
                for pipe_code, pipe_blueprint in blueprint.pipe.items():
                    pipe_ref = PipeFactory.make_pipe_ref_with_domain(domain_code=domain_code, pipe_code=pipe_code)
                    # The manifest's result line words the runs of its main pipe, which this bundle defines when the loader
                    # says so, and follows the declaration the crate keeps.
                    result_line = (
                        main_pipe_result_line.result_line
                        if main_pipe_result_line is not None and main_pipe_result_line.pipe_code == pipe_code
                        else None
                    )
                    declarations.setdefault(pipe_ref, []).append(
                        _PipeDeclarationSite(
                            declaration=PipeDeclaration(blueprint=pipe_blueprint, source=source),
                            domain_code=domain_code,
                            tree_bundle_ref=tree_bundle_ref,
                            elaboration=blueprint.get_elaboration_for(pipe_code),
                            result_line=result_line,
                        )
                    )

        for pipe_ref, pipe_sites in declarations.items():
            # Each list a signature writes is judged against its slot's concept at load, whatever the reconciliation keeps.
            authored_lists = [
                SignatureSlotFileFormats(slot_name=slot_name, file_formats=list(slot_value.file_formats), source=site.declaration.source)
                for site in pipe_sites
                if site.declaration.blueprint.is_signature
                for slot_name, slot_value in (site.declaration.blueprint.inputs or {}).items()
                if isinstance(slot_value, InputSlotBlueprint) and slot_value.file_formats is not None
            ]
            if authored_lists:
                signature_file_formats[pipe_ref] = authored_lists
            winning_site = pipe_sites[0]
            winning_blueprint = winning_site.declaration.blueprint
            if len(pipe_sites) > 1:
                winning_site, winning_blueprint = cls._reconcile_pipe_declarations(pipe_ref=pipe_ref, sites=pipe_sites)
            # Everything a pipe's declaration brings follows the declaration that won it, tracked apart from the blueprint
            # the crate keeps, which may be a copy of it carrying its signatures' file formats: its file, the method tree a
            # step resolves the files it names in, the elaboration that made it and its manifest's result line.
            pipes[pipe_ref] = winning_blueprint
            if winning_site.declaration.source:
                source_map[pipe_ref] = winning_site.declaration.source
            if winning_site.tree_bundle_ref is not None:
                tree_bundles[pipe_ref] = winning_site.tree_bundle_ref
            if winning_site.elaboration is not None:
                elaboration_metadata[pipe_ref] = winning_site.elaboration
            if winning_site.result_line is not None:
                result_lines[pipe_ref] = winning_site.result_line

        # Concept-reference validation is NOT done here: this factory performs a world-agnostic
        # structural merge. Same-domain concept references resolve against the live library (which
        # may hold concepts from prior load batches), so that check lives in the loader
        # (`LibraryManager.load_from_blueprints` -> `validate_concept_references_in_blueprints`).
        fingerprint = LibraryCrate.compute_fingerprint_from_content(concepts=concepts, pipes=pipes, result_lines=result_lines)
        return LibraryCrate(
            concepts=concepts,
            pipes=pipes,
            domains=domains,
            source_map=source_map,
            tree_bundles=tree_bundles,
            elaboration_metadata=elaboration_metadata,
            result_lines=result_lines,
            signature_file_formats=signature_file_formats,
            fingerprint=fingerprint,
        )

    @classmethod
    def _reconcile_pipe_declarations(cls, *, pipe_ref: str, sites: list["_PipeDeclarationSite"]) -> tuple["_PipeDeclarationSite", PipeBlueprintUnion]:
        """Resolve every declaration of one pipe_ref into the declaration that wins it and the blueprint the crate keeps.

        A PipeSignature is a forward declaration ("header"); a concrete pipe is its definition. A concrete beats every
        signature, and the contracts must agree whenever a signature is involved. Two concrete pipes are a genuine duplicate
        (error). Matching signatures with no concrete collapse to one via a deterministic, load-order-independent tie-break.

        The file formats the signatures list on a slot bind the pipe whichever declaration wins: they are reconciled with
        one another first, two signatures listing different formats for one slot being refused, and the winner may narrow
        a listed slot, never widen it, a slot it leaves unlisted taking the signatures' list. All the declarations are
        known by then, so neither the winner nor a refusal depends on the order the bundles load in.

        All the declarations share their pipe_ref, so their domain, which the contract check uses to normalize bare and
        same-domain-qualified concept spellings to one identity.

        Returns:
            The winning declaration's site, and its blueprint as the crate keeps it, carrying its signatures' lists.
        """
        concrete_sites = [site for site in sites if not site.declaration.blueprint.is_signature]
        signature_sites = sorted(
            (site for site in sites if site.declaration.blueprint.is_signature), key=lambda site: cls._declaration_sort_key(site.declaration)
        )

        # Two concrete -> genuine duplicate (unchanged behavior).
        if len(concrete_sites) > 1:
            existing, incoming = concrete_sites[0].declaration, concrete_sites[1].declaration
            raise PipeLibraryError(
                duplicate_ref_msg(
                    ref_kind=DeclarationKind.PIPE,
                    ref=pipe_ref,
                    existing_source=existing.source,
                    incoming_source=incoming.source,
                ),
                blueprint_validation_errors=duplicate_ref_items(
                    ref_kind=DeclarationKind.PIPE,
                    ref=pipe_ref,
                    existing_source=existing.source,
                    incoming_source=incoming.source,
                ),
            ).with_params(name=pipe_ref, conflict=MethodNameConflictConflict.DUPLICATE_DECLARATION)

        # A concrete beats a forward declaration; with none, a deterministic tie-break picks one of the signatures, so the
        # merged crate (and therefore its fingerprint) does not depend on bundle load order.
        winning_site = concrete_sites[0] if concrete_sites else signature_sites[0]
        domain_code = winning_site.domain_code

        # Every signature's contract must match the winner's (normalized identity, which is an equivalence).
        for signature_site in signature_sites:
            if signature_site is winning_site:
                continue
            if not contracts_match(
                existing=signature_site.declaration.blueprint, incoming=winning_site.declaration.blueprint, domain_code=domain_code
            ):
                raise PipeLibraryError(
                    cls._contract_mismatch_msg(pipe_ref=pipe_ref, existing=signature_site.declaration, incoming=winning_site.declaration)
                ).with_error_code(CoreCode.METHOD_SIGNATURE_MISMATCH)

        signatures = [signature_site.declaration for signature_site in signature_sites]
        cls._ensure_signatures_agree_on_file_formats(pipe_ref=pipe_ref, signatures=signatures)
        winning_blueprint = winning_site.declaration.blueprint
        for signature in signatures:
            if signature.blueprint is winning_site.declaration.blueprint:
                continue
            if not winning_blueprint.is_signature:
                cls._ensure_implementation_narrows(pipe_ref=pipe_ref, signature=signature, implementation=winning_site.declaration)
            winning_blueprint = with_signature_file_formats(signature=signature.blueprint, implementation=winning_blueprint)
        return winning_site, winning_blueprint

    @staticmethod
    def _ensure_signatures_agree_on_file_formats(*, pipe_ref: str, signatures: list[PipeDeclaration]) -> None:
        """Refuse signatures of one pipe that list different file formats for the same slot.

        Each list is a promise to a caller of the pipe, and two different promises for one slot cannot both hold. A
        signature listing none for a slot promises nothing beyond its concept, so it agrees with any list.
        """
        listed_by_slot: dict[str, tuple[frozenset[str], PipeDeclaration]] = {}
        for signature in signatures:
            for slot_name, slot_value in (signature.blueprint.inputs or {}).items():
                formats = slot_file_formats(slot_value)
                if formats is None:
                    continue
                first_listed = listed_by_slot.setdefault(slot_name, (frozenset(formats), signature))
                if first_listed[0] != frozenset(formats):
                    msg = (
                        f"Pipe '{pipe_ref}' is declared by signatures promising different file formats for input '{slot_name}': "
                        f"'{first_listed[1].source or 'unknown'}' lists {sorted(first_listed[0])} and "
                        f"'{signature.source or 'unknown'}' lists {sorted(formats)}. The signatures of one pipe must list the same formats."
                    )
                    raise PipeLibraryError(msg).with_error_code(CoreCode.METHOD_SIGNATURE_MISMATCH)

    @staticmethod
    def _ensure_implementation_narrows(*, pipe_ref: str, signature: PipeDeclaration, implementation: PipeDeclaration) -> None:
        """Refuse an implementation that widens a slot's file formats past its signature's."""
        widened_slots = widened_file_format_slots(signature=signature.blueprint, implementation=implementation.blueprint)
        if widened_slots:
            named_slots = ", ".join(f"'{slot_name}'" for slot_name in widened_slots)
            msg = (
                f"Pipe '{pipe_ref}' widens the file formats its signature promises: in '{implementation.source or 'unknown'}', "
                f"input {named_slots} lists a format the signature in "
                f"'{signature.source or 'unknown'}' leaves out. An implementation may narrow a slot's `file_formats`, never widen them."
            )
            raise PipeLibraryError(msg).with_error_code(CoreCode.METHOD_SIGNATURE_MISMATCH)

    @staticmethod
    def _declaration_sort_key(declaration: PipeDeclaration) -> tuple[str, str]:
        """Order-independent key for tie-breaking two pipe signatures with matching contracts."""
        return (declaration.blueprint.model_dump_json(), declaration.source or "")

    @staticmethod
    def _contract_mismatch_msg(pipe_ref: str, *, existing: PipeDeclaration, incoming: PipeDeclaration) -> str:
        return (
            f"Pipe '{pipe_ref}' is declared with mismatched contracts: "
            f"'{existing.source or 'unknown'}' has inputs={existing.blueprint.inputs_concept_specs or {}}, output='{existing.blueprint.output}' "
            f"while '{incoming.source or 'unknown'}' has inputs={incoming.blueprint.inputs_concept_specs or {}}, "
            f"output='{incoming.blueprint.output}'. "
            "A forward declaration (PipeSignature) and the matching declaration must agree on inputs and output."
        )
