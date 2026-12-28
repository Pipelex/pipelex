import hashlib
import json
from operator import itemgetter
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

from pipelex.core.concepts.concept_blueprint import ConceptBlueprint
from pipelex.core.domains.domain_blueprint import DomainBlueprint
from pipelex.core.method_trees.tree_bundle import TreeBundleRef
from pipelex.mthds_parsing.pipelex_bundle_blueprint import ElaborationMetadata, PipeBlueprintUnion

if TYPE_CHECKING:
    from collections.abc import Iterable


class SignatureSlotFileFormats(BaseModel):
    """The `file_formats` one signature of a pipe lists on one of its input slots, as its author wrote them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    slot_name: str
    file_formats: list[str]
    source: str | None = None
    """The file of the signature, for the refusal's locator."""


class LibraryCrate(BaseModel):
    """Complete library content as qualified blueprints, ready to load into a live Library.

    The crate is a flat, domain-agnostic snapshot of all concepts, pipes, and domain metadata.
    Domain is encoded in the dictionary keys (e.g. 'scoring.WeightedScore',
    'scoring.compute_score'), not in a structural container.

    Includes source information so that validation errors can trace back to origin files.
    """

    model_config = ConfigDict(extra="forbid")

    mthds_version: str = ""
    """MTHDS standard version the crate was normalized against (empty for a non-normalized transport crate)."""

    concepts: dict[str, ConceptBlueprint | str] = Field(default_factory=dict)
    """concept_ref (domain.ConceptCode) -> ConceptBlueprint or string description"""

    pipes: dict[str, PipeBlueprintUnion] = Field(default_factory=dict)
    """pipe_ref (domain.pipe_code) -> PipeBlueprintUnion"""

    domains: dict[str, DomainBlueprint] = Field(default_factory=dict)
    """domain_code -> DomainBlueprint (first-write-wins across bundles)"""

    source_map: dict[str, str] = Field(default_factory=dict)
    """concept_ref or pipe_ref -> source file path (for error reporting)"""

    elaboration_metadata: dict[str, ElaborationMetadata] = Field(default_factory=dict)
    """pipe_ref -> how the bundle elaborator generated that synthetic pipe (the helpers of a
    ``preliminary_text`` PipeLLM), so a refusal raised while building a helper is reported on the pipe
    and the field the author wrote. Like ``source_map``, it is excluded from the fingerprint."""

    tree_bundles: dict[str, TreeBundleRef] = Field(default_factory=dict)
    """pipe_ref -> the method tree the pipe's bundle belongs to, named by its digest, and the bundle's tree path there.

    A pipe reads a file its bundle names, such as a PipeDocGen `template_file`, only by resolving it in its bundle's
    tree, never through `source_map`: a source is a label, which a caller sends with content strings and a bundle's own
    text can write. The crate carries no tree's files nor listing, and no path of the host that assembled it: a pipe
    built from the crate resolves a reference lexically and reads nothing, and the process that uses a file, a
    `PipeFunc` call or a `PipeDocGen` print, reads it through the method file store by the tree's digest. Bundles parsed
    from content strings name the tree of the files submitted with them, with no tree path, and none when no file was
    submitted. Transport-only: EXCLUDED from the fingerprint and from the normalized crate.
    """

    result_lines: dict[str, str] = Field(default_factory=dict)
    """pipe_ref -> the `result_line` of the manifest whose `main_pipe` the pipe is, the template its runs are worded with
    (spec: manifest-format.md, "Result Line"). A manifest belongs to a package, not to the language, so it stays out of the
    normalized crate; it is in the fingerprint only when present, so a library with no result line keeps its fingerprint
    while a change of line is a different crate.
    """

    signature_file_formats: dict[str, list[SignatureSlotFileFormats]] = Field(default_factory=dict)
    """pipe_ref -> the `file_formats` each signature of the pipe lists on a slot, as written, beside the declaration that won.

    The crate's pipe carries the reconciled list, which an implementation narrowing a signature's list may leave short of
    it, so a token a signature promises its callers and its slot's concept rules out would otherwise go unjudged. The
    loader judges each list against the slot's concept (`ensure_contract_fact_sites_valid`). Load-time only: EXCLUDED from
    the fingerprint, and a crate restricted to one pipe or prevalidated is never judged again.
    """

    def tree_digests(self) -> list[str]:
        """The digest of every tree the crate's pipes belong to, each once, sorted."""
        return sorted({tree_bundle_ref.tree_digest for tree_bundle_ref in self.tree_bundles.values()})

    def concepts_only(self) -> "LibraryCrate":
        """The crate's concepts and domains, with none of its pipes: what a process typing the run's data loads.

        Its fingerprint is its own, computed from its concepts, so two runs whose methods declare the same concepts share
        it whatever their pipes.
        """
        return LibraryCrate(
            mthds_version=self.mthds_version,
            concepts=dict(self.concepts),
            domains=dict(self.domains),
            fingerprint=self.compute_fingerprint_from_content(concepts=self.concepts, pipes={}, result_lines={}),
        )

    def restricted_to_pipe(self, *, pipe_ref: str) -> "LibraryCrate | None":
        """The crate's concepts and domains with its one pipe `pipe_ref`: what a process running that step alone loads.

        A process that runs one step, such as a sandbox running a `PipeFunc` call, builds that step and no other, so no
        check of a sibling step that depends on its environment, such as a `PipeDocGen` step's document engine, can stop it.
        The pipe keeps its source, its tree bundle, its elaboration metadata and its result line; the fingerprint is the
        restricted crate's own.

        Returns:
            The restricted crate, or None when the crate holds no pipe `pipe_ref`.
        """
        pipe_blueprint = self.pipes.get(pipe_ref)
        if pipe_blueprint is None:
            return None
        pipes = {pipe_ref: pipe_blueprint}
        source_map = {ref: source for ref, source in self.source_map.items() if ref in self.concepts or ref == pipe_ref}
        tree_bundle_ref = self.tree_bundles.get(pipe_ref)
        elaboration = self.elaboration_metadata.get(pipe_ref)
        result_line = self.result_lines.get(pipe_ref)
        result_lines = {pipe_ref: result_line} if result_line is not None else {}
        return LibraryCrate(
            mthds_version=self.mthds_version,
            concepts=dict(self.concepts),
            pipes=pipes,
            domains=dict(self.domains),
            source_map=source_map,
            elaboration_metadata={pipe_ref: elaboration} if elaboration is not None else {},
            tree_bundles={pipe_ref: tree_bundle_ref} if tree_bundle_ref is not None else {},
            result_lines=result_lines,
            fingerprint=self.compute_fingerprint_from_content(concepts=self.concepts, pipes=pipes, result_lines=result_lines),
        )

    fingerprint: str = ""
    """SHA-256 hex digest of the serialized concepts + pipes content, and the result lines when present (source is intentionally excluded)."""

    @staticmethod
    def compute_fingerprint_from_content(
        *,
        concepts: dict[str, "ConceptBlueprint | str"],
        pipes: dict[str, PipeBlueprintUnion],
        result_lines: dict[str, str],
    ) -> str:
        """Compute SHA-256 fingerprint from concepts and pipes content, and the result lines when there are any.

        Uses deterministic JSON serialization of concepts and pipes (excludes domains, source_map, and fingerprint
        itself). The result lines join the payload only when there are some, so a crate with none keeps the fingerprint
        it had before crates carried them.
        """
        concepts_json: dict[str, object] = {}
        for ref, value in sorted(concepts.items()):
            concepts_json[ref] = value if isinstance(value, str) else value.model_dump(mode="json")
        pipes_json = {ref: blueprint.model_dump(mode="json") for ref, blueprint in sorted(pipes.items())}
        payload: dict[str, object] = {"concepts": concepts_json, "pipes": pipes_json}
        if result_lines:
            payload["result_lines"] = dict(sorted(result_lines.items()))
        serialized = json.dumps(payload, sort_keys=True, ensure_ascii=True)
        return hashlib.sha256(serialized.encode()).hexdigest()

    @property
    def structure_field_order(self) -> tuple[tuple[str, tuple[str, ...]], ...]:
        """Each concept declaring a structure table, by ref, with its field names in declaration order.

        The fingerprint sorts every key it hashes, so two crates whose concepts declare the same fields in another order
        share it, while the order is the one a concept's structure class and its graph's `fields` follow. Whatever is
        built from a crate and kept by its fingerprint is kept with this order too (`CrateClassCache`).
        """
        return tuple(
            (concept_ref, tuple(value.structure))
            for concept_ref, value in sorted(self.concepts.items())
            if isinstance(value, ConceptBlueprint) and isinstance(value.structure, dict)
        )

    def compute_fingerprint(self) -> str:
        """Compute SHA-256 fingerprint from this crate's concepts and pipes, and its result lines when it has any."""
        return self.compute_fingerprint_from_content(concepts=self.concepts, pipes=self.pipes, result_lines=self.result_lines)

    @staticmethod
    def compute_normalized_fingerprint(
        *,
        concepts: dict[str, "ConceptBlueprint | str"],
        pipes: dict[str, PipeBlueprintUnion],
        domains: dict[str, DomainBlueprint],
    ) -> str:
        """Compute the semantic fingerprint of a normalized crate (D2 scope: concepts + pipes + domains).

        The hashed payload is `{concepts, pipes, domains}` with each object's provenance `source`
        removed (a change of file location must not change the digest); `source_map`, `mthds_version`,
        and the `fingerprint` member itself are excluded. Serialization is canonical — keys sorted at
        every level, no inter-token whitespace, non-ASCII as literal UTF-8 — so two producers agree
        byte-for-byte. This matches RFC 8785 (JSON Canonicalization Scheme) for the object / array /
        string / bool / integer payload a crate contains; full JCS number canonicalization is the
        forward contract for the rare float default value.
        """
        # Hashed one declaration at a time, in the order the whole payload's sorted keys give, so the text of the payload,
        # which writes a refined concept's fields once per concept refining it, is never held whole.
        digest = hashlib.sha256()
        members: list[tuple[str, Iterable[tuple[str, ConceptBlueprint | str | PipeBlueprintUnion | DomainBlueprint]]]] = [
            ("concepts", concepts.items()),
            ("domains", domains.items()),
            ("pipes", pipes.items()),
        ]
        member_opening = "{"
        for member_name, declarations in members:
            digest.update(f'{member_opening}"{member_name}":{{'.encode())
            separator = ""
            for ref, declaration in sorted(declarations, key=itemgetter(0)):
                value = declaration if isinstance(declaration, str) else _strip_source(declaration.model_dump(mode="json"))
                digest.update(f"{separator}{_canonical_json(value=ref)}:{_canonical_json(value=value)}".encode())
                separator = ","
            digest.update(b"}")
            member_opening = ","
        digest.update(b"}")
        return digest.hexdigest()

    def compute_normalized(self) -> str:
        """Compute the normalized (D2-scope) fingerprint from this crate's concepts, pipes, and domains."""
        return self.compute_normalized_fingerprint(concepts=self.concepts, pipes=self.pipes, domains=self.domains)


def _canonical_json(*, value: object) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _strip_source(dumped: dict[str, object]) -> dict[str, object]:
    """Drop the provenance `source` member from a dumped blueprint before hashing (it is not semantic)."""
    return {key: value for key, value in dumped.items() if key != "source"}
