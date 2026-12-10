from typing import TYPE_CHECKING, NamedTuple

from mthds.protocol.problem.registry import CoreCode, MethodNameConflictConflict

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.domains.domain_blueprint import DomainBlueprint
from pipelex.libraries.collision_messages import DeclarationKind, duplicate_ref_items, duplicate_ref_msg
from pipelex.libraries.concept.exceptions import ConceptLibraryError
from pipelex.libraries.contract_match import contracts_match, widened_file_format_slots, with_signature_file_formats
from pipelex.libraries.domain.domain_metadata_merge import merge_domain_metadata_field
from pipelex.libraries.library_crate import LibraryCrate
from pipelex.libraries.pipe.exceptions import PipeLibraryError
from pipelex.mthds_parsing.pipelex_bundle_blueprint import ElaborationMetadata, PipeBlueprintUnion, PipelexBundleBlueprint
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

            # Pipes
            if blueprint.pipe is not None:
                for pipe_code, pipe_blueprint in blueprint.pipe.items():
                    pipe_ref = PipeFactory.make_pipe_ref_with_domain(domain_code=domain_code, pipe_code=pipe_code)
                    if pipe_ref in pipes:
                        winner = cls._reconcile_pipe_collision(
                            pipe_ref=pipe_ref,
                            existing=PipeDeclaration(blueprint=pipes[pipe_ref], source=source_map.get(pipe_ref)),
                            incoming=PipeDeclaration(blueprint=pipe_blueprint, source=source),
                            domain_code=domain_code,
                        )
                        # source_map must always track the winner's file (or drop the entry when
                        # the winner has no source) so it never points at the discarded declaration.
                        pipes[pipe_ref] = winner.blueprint
                        if winner.source:
                            source_map[pipe_ref] = winner.source
                        else:
                            source_map.pop(pipe_ref, None)
                        if winner.blueprint is pipe_blueprint:
                            # A result line recorded for the declaration this one beat words it no more: the winner's
                            # own bundle records one below when its manifest has one.
                            result_lines.pop(pipe_ref, None)
                            # The tree a step resolves the files it names in follows the winner too.
                            if tree_bundle_ref is not None:
                                tree_bundles[pipe_ref] = tree_bundle_ref
                            else:
                                tree_bundles.pop(pipe_ref, None)
                            cls._track_elaboration(
                                elaboration_metadata=elaboration_metadata, pipe_ref=pipe_ref, elaboration=blueprint.get_elaboration_for(pipe_code)
                            )
                        continue
                    pipes[pipe_ref] = pipe_blueprint
                    if source:
                        source_map[pipe_ref] = source
                    if tree_bundle_ref is not None:
                        tree_bundles[pipe_ref] = tree_bundle_ref
                    cls._track_elaboration(
                        elaboration_metadata=elaboration_metadata, pipe_ref=pipe_ref, elaboration=blueprint.get_elaboration_for(pipe_code)
                    )

            # The manifest's result line words the runs of its main pipe, which this bundle defines when the loader says so.
            # It follows the declaration the crate kept, so a pipe this bundle lost a collision for takes none from it.
            main_pipe_result_line = blueprint.main_pipe_result_line
            if main_pipe_result_line is not None and blueprint.pipe is not None:
                main_pipe_blueprint = blueprint.pipe.get(main_pipe_result_line.pipe_code)
                main_pipe_ref = PipeFactory.make_pipe_ref_with_domain(domain_code=domain_code, pipe_code=main_pipe_result_line.pipe_code)
                if main_pipe_blueprint is not None and pipes.get(main_pipe_ref) is main_pipe_blueprint:
                    result_lines[main_pipe_ref] = main_pipe_result_line.result_line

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
            fingerprint=fingerprint,
        )

    @staticmethod
    def _track_elaboration(*, elaboration_metadata: dict[str, ElaborationMetadata], pipe_ref: str, elaboration: ElaborationMetadata | None) -> None:
        """Keep the elaboration side-table on the declaration that won ``pipe_ref``, like ``source_map``."""
        if elaboration is None:
            elaboration_metadata.pop(pipe_ref, None)
        else:
            elaboration_metadata[pipe_ref] = elaboration

    @classmethod
    def _reconcile_pipe_collision(
        cls,
        pipe_ref: str,
        *,
        existing: PipeDeclaration,
        incoming: PipeDeclaration,
        domain_code: str,
    ) -> PipeDeclaration:
        """Resolve two declarations of the same pipe_ref into a single winning declaration.

        A PipeSignature is a forward declaration ("header"); a concrete pipe is its
        definition. A concrete beats a signature, and the contracts must agree whenever a
        signature is involved. Two concrete pipes are a genuine duplicate (error). Two
        matching signatures collapse to one via a deterministic, load-order-independent
        tie-break. Returns the winning (blueprint, source) declaration.

        Both declarations share ``domain_code`` (they collided on the same qualified ``pipe_ref``),
        which the contract check uses to normalize bare and same-domain-qualified concept spellings
        to one identity.
        """
        existing_is_signature = existing.blueprint.is_signature
        incoming_is_signature = incoming.blueprint.is_signature

        # Both concrete -> genuine duplicate (unchanged behavior).
        if not existing_is_signature and not incoming_is_signature:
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

        # At least one is a signature: the declarations' contracts must match (normalized identity).
        if not contracts_match(existing=existing.blueprint, incoming=incoming.blueprint, domain_code=domain_code):
            raise PipeLibraryError(cls._contract_mismatch_msg(pipe_ref=pipe_ref, existing=existing, incoming=incoming)).with_error_code(
                CoreCode.METHOD_SIGNATURE_MISMATCH
            )

        # A concrete definition beats a forward declaration, and keeps the file formats its signature promises: it may
        # narrow a slot's list, never widen it, and a slot it leaves unlisted takes the signature's.
        if existing_is_signature and not incoming_is_signature:
            return cls._implementation_of(pipe_ref=pipe_ref, signature=existing, implementation=incoming)
        if incoming_is_signature and not existing_is_signature:
            return cls._implementation_of(pipe_ref=pipe_ref, signature=incoming, implementation=existing)

        # Two signatures with matching contracts: pick a deterministic winner so the merged
        # crate (and therefore its fingerprint) does not depend on bundle load order.
        return min(existing, incoming, key=cls._declaration_sort_key)

    @classmethod
    def _implementation_of(cls, *, pipe_ref: str, signature: PipeDeclaration, implementation: PipeDeclaration) -> PipeDeclaration:
        """The winning implementation, refused when it widens a slot's file formats past its signature's."""
        widened_slots = widened_file_format_slots(signature=signature.blueprint, implementation=implementation.blueprint)
        if widened_slots:
            named_slots = ", ".join(f"'{slot_name}'" for slot_name in widened_slots)
            msg = (
                f"Pipe '{pipe_ref}' widens the file formats its signature promises: in '{implementation.source or 'unknown'}', "
                f"input {named_slots} lists a format the signature in "
                f"'{signature.source or 'unknown'}' leaves out. An implementation may narrow a slot's `file_formats`, never widen them."
            )
            raise PipeLibraryError(msg).with_error_code(CoreCode.METHOD_SIGNATURE_MISMATCH)
        carried = with_signature_file_formats(signature=signature.blueprint, implementation=implementation.blueprint)
        if carried is implementation.blueprint:
            return implementation
        return implementation._replace(blueprint=carried)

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
