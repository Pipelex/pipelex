from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kajson.class_registry import ClassRegistry
from mthds.protocol.problem.registry import CoreCode
from pydantic import BaseModel, Field, PrivateAttr

from pipelex import log
from pipelex.base_exceptions import PipelexUnexpectedError
from pipelex.core.exceptions import PipesAndConceptValidationErrorData
from pipelex.core.qualified_ref import QualifiedRef
from pipelex.core.qualified_ref_exceptions import QualifiedRefError
from pipelex.libraries.concept.concept_library import ConceptLibrary
from pipelex.libraries.concept.exceptions import ConceptLibraryError
from pipelex.libraries.domain.domain_library import DomainLibrary
from pipelex.libraries.exceptions import LibraryError, LibraryLoadingError
from pipelex.libraries.pipe.exceptions import PipeLibraryError, PipeNotFoundError
from pipelex.libraries.pipe.pipe_library import PipeLibrary
from pipelex.libraries.pipe.pipe_suggestions import close_pipe_refs
from pipelex.libraries.pipe_loops import check_pipe_loops_have_exits
from pipelex.pipe_controllers.pipe_controller import PipeController
from pipelex.pipe_machinery.pipe_blueprint import PipeType
from pipelex.tools.typing.pydantic_utils import empty_list_factory_of
from pipelex.validation_error_types import PipeValidationErrorType

if TYPE_CHECKING:
    from pipelex.core.concepts.concept import Concept
    from pipelex.pipe_machinery.pipe_abstract import PipeAbstract


def _describe_unresolved_pipe_dependency(
    *,
    referring_pipe_ref: str,
    missing_ref: str,
    candidates: dict[str, list[str]],
    cause: PipeLibraryError,
) -> str:
    """Explain an unresolved in-body pipe reference to the person who wrote it.

    The hard part is that the ref named here is not the ref they typed. They wrote a bare code; the
    compiler qualified it to their own domain. Without saying so, the message names a pipe that
    appears nowhere in their file and reads like a compiler bug.

    `candidates` comes from the failure-path-only scan in `_index_pipe_refs_by_bare_code`. A hit is a
    suggestion to a human, never a resolution — reaching a pipe in a domain nobody named is the
    behaviour this rule removed.
    """
    # Not every lookup failure is a miss. An ambiguous cross-package code raises here too, and for it
    # "does not exist" is false and the qualification story below never happened — so hand back the
    # real reason rather than a well-written wrong one.
    if not isinstance(cause, PipeNotFoundError):
        return f"Pipe '{referring_pipe_ref}' could not resolve its dependency '{missing_ref}': {cause}"

    lines = [f"Pipe '{referring_pipe_ref}' references '{missing_ref}', which does not exist."]

    # Everything below explains a rewrite, so it must only run on refs that could actually have been
    # rewritten. Three ways a ref reaches here without that being true:
    #   - a cross-package `alias->…` ref, which the pass leaves untouched;
    #   - a ref the author qualified themselves to ANOTHER domain — telling them their bare code was
    #     read as `beta.foo` when they typed `beta.foo` is a fiction, and the candidate scan holds
    #     host pipes that are the wrong thing to suggest for it;
    #   - a malformed ref, which does not parse at all. Parsing it to build a nicer message would
    #     replace a categorized validation error with a raw QualifiedRefError, turning bad user input
    #     into a crash on the way to reporting bad user input.
    if QualifiedRef.has_cross_package_prefix(missing_ref):
        return " ".join(lines)
    try:
        parsed = QualifiedRef.parse(missing_ref)
    except QualifiedRefError:
        return " ".join(lines)

    referring_domain = QualifiedRef.parse(referring_pipe_ref).domain_path
    if parsed.domain_path is not None and parsed.domain_path == referring_domain:
        # After qualification a bare ref and an explicitly-written same-domain ref are
        # indistinguishable, so the wording must not claim which one the author typed.
        local_code = parsed.local_code
        lines.append(
            f"A pipe reference resolves inside its own domain, so '{local_code}' is looked for in domain '{referring_domain}'. "
            "Referencing a pipe in another domain requires writing that domain out."
        )
        elsewhere = sorted(ref for ref in candidates.get(local_code, []) if ref != missing_ref)
        if elsewhere:
            suggestion = "' or '".join(elsewhere)
            lines.append(f"'{local_code}' is declared elsewhere in this library — did you mean '{suggestion}'?")

    return " ".join(lines)


def _describe_unexported_pipe_dependency(*, referring_pipe_key: str, private_ref: str, package_alias: str) -> str:
    return (
        f"Pipe '{referring_pipe_key}' references '{private_ref}', which the package loaded as '{package_alias}' does not export. "
        "A package's private pipes are called by its own pipes only: call one of its exported pipes, or export this one in the package."
    )


def _pipe_dependency_refusal(
    *, pipe: PipeController, missing_ref: str, error_type: PipeValidationErrorType, message: str, params: dict[str, Any]
) -> LibraryLoadingError:
    """The refusal of a controller's sub-pipe reference, carrying a structured item.

    The item makes the refusal a categorized `pipe_validation` item: `pipe_code` is the referring controller and
    `missing_pipe_code` the reference that does not resolve, or is not visible, so a machine consumer reads both
    without parsing the message. LibraryLoadingError rides the existing `except LibraryError` forwarding in
    translate_to_validate_bundle_error.

    Args:
        pipe: The referring controller.
        missing_ref: The reference that does not resolve, or is not visible.
        error_type: The item's type.
        message: The refusal's message.
        params: The parameters of the item's code the locators do not give: the pipes a reference that resolves to
            nothing may have meant, or the package withholding a pipe and that pipe.
    """
    dependency_error_data = PipesAndConceptValidationErrorData(
        error_type=error_type,
        domain_code=pipe.domain_code,
        pipe_code=pipe.code,
        missing_pipe_code=missing_ref,
        message=message,
        field_path=f"pipe.{pipe.code}",
        params=params,
    )
    return LibraryLoadingError(message=message, pipe_concept_validation_errors=[dependency_error_data])


class Library(BaseModel):
    """A Library bundles together domain, concept, and pipe libraries for a specific context.

    This represents a complete set of Pipelex definitions (domains, concepts, pipes)
    that can be loaded and used together, typically for a single pipeline run.

    Limitations: It lacks the Func Registry library and Class Registry library

    Each Library (except BASE) inherits native concepts and base pipes from the BASE library.
    """

    domain_library: DomainLibrary
    concept_library: ConceptLibrary
    pipe_library: PipeLibrary
    loaded_mthds_paths: list[Path] = Field(default_factory=empty_list_factory_of(Path))
    dependency_libraries: dict[str, "Library"] = Field(default_factory=dict)
    _class_registry: ClassRegistry | None = PrivateAttr(default=None)

    def get_class_registry(self) -> ClassRegistry | None:
        return self._class_registry

    def set_class_registry(self, class_registry: ClassRegistry) -> None:
        self._class_registry = class_registry

    def get_domain_library(self) -> DomainLibrary:
        return self.domain_library

    def get_concept_library(self) -> ConceptLibrary:
        return self.concept_library

    def get_pipe_library(self) -> PipeLibrary:
        return self.pipe_library

    def resolve_concept(self, concept_ref: str) -> "Concept | None":
        """Resolve a concept ref, routing cross-package refs through child libraries.

        For cross-package refs (containing '->'), splits into alias and remainder,
        then looks up the concept in the corresponding child library's concept_library.
        For local refs, looks up in the main concept_library.

        Args:
            concept_ref: A concept ref, possibly cross-package (e.g. "alias->domain.Code")

        Returns:
            The resolved Concept, or None if not found
        """
        if QualifiedRef.has_cross_package_prefix(concept_ref):
            alias, remainder = QualifiedRef.split_cross_package_ref(concept_ref)
            child_library = self.dependency_libraries.get(alias)
            if child_library is None:
                return None
            return child_library.concept_library.get_optional_concept(concept_ref=remainder)
        return self.concept_library.get_optional_concept(concept_ref=concept_ref)

    def teardown(self) -> None:
        # Tear down child libraries first
        for child_library in self.dependency_libraries.values():
            child_library.teardown()
        self.dependency_libraries = {}
        self.pipe_library.teardown()
        self.concept_library.teardown()
        self.domain_library.teardown()
        self.loaded_mthds_paths = []
        # Drop this library's dynamically generated structure classes with the library itself.
        # The registry object would be garbage anyway once the manager forgets the Library, but
        # a caller holding its own reference must not keep resolving a torn-down library's classes.
        if self._class_registry is not None:
            self._class_registry.teardown()
            self._class_registry = None

    def validate_library(self) -> None:
        self.validate_domain_library_with_libraries()
        self.validate_concept_library_with_libraries()
        self.validate_pipe_library_with_libraries()

    def validate_pipe_library_with_libraries(self) -> None:
        # Diagnostic index of bare code -> qualified refs, built at most once per validation run and
        # ONLY once something has already failed to resolve. This is the same crate-wide scan that was
        # deleted from `PipeLibrary.get_optional_pipe`; it lives on the FAILURE PATH ONLY and must stay
        # there. It suggests a spelling to a human — it never resolves a reference. Wiring it into a
        # lookup would restore the cross-domain fall-through and make `[exports]` unenforceable again.
        # Built once because the run this matters on is the mass-breakage one right after an upgrade,
        # where per-error scanning would go quadratic.
        bare_code_candidates: dict[str, list[str]] | None = None

        for pipe_key, pipe in self.pipe_library.root.items():
            # Determine if this pipe comes from a dependency (aliased key like "alias->pipe_code")
            dep_alias: str | None = None
            if QualifiedRef.has_cross_package_prefix(pipe_key):
                dep_alias, _remainder = QualifiedRef.split_cross_package_ref(pipe_key)

            # Validate concept dependencies exist
            # Note: This should NEVER fail as concepts are validated during pipe construction via get_required_concept()
            # TODO: Make this non mandatory in production, or a test
            for concept in pipe.concept_dependencies:
                try:
                    self.concept_library.is_concept_exists(concept_ref=concept.concept_ref)
                except ConceptLibraryError as concept_error:
                    msg = (
                        f"INTERNAL ERROR: Pipe '{pipe.code}' references concept '{concept.concept_ref}' "
                        f"which doesn't exist in the concept library. This should be impossible as concepts are "
                        f"validated during pipe construction (via get_required_concept() in pipe factories). "
                        f"This indicates a bug in the system. Original error: {concept_error}"
                    )
                    raise PipelexUnexpectedError(msg) from concept_error

            # Validate pipe dependencies exist for pipe controllers
            if isinstance(pipe, PipeController):
                for sub_pipe_code in pipe.pipe_dependencies():
                    if QualifiedRef.has_cross_package_prefix(sub_pipe_code):
                        self._validate_cross_package_pipe_dependency(pipe=pipe, pipe_key=pipe_key, dep_alias=dep_alias, sub_pipe_code=sub_pipe_code)
                        continue
                    try:
                        self.pipe_library.get_required_pipe(pipe_code=sub_pipe_code)
                    except PipeLibraryError as pipe_error:
                        if bare_code_candidates is None:
                            bare_code_candidates = self._index_pipe_refs_by_bare_code()
                        msg = _describe_unresolved_pipe_dependency(
                            referring_pipe_ref=pipe.pipe_ref,
                            missing_ref=sub_pipe_code,
                            candidates=bare_code_candidates,
                            cause=pipe_error,
                        )
                        candidate_refs = [pipe_ref for pipe_refs in bare_code_candidates.values() for pipe_ref in pipe_refs]
                        raise _pipe_dependency_refusal(
                            pipe=pipe,
                            missing_ref=sub_pipe_code,
                            error_type=PipeValidationErrorType.UNRESOLVED_PIPE_DEPENDENCY,
                            message=msg,
                            params={"candidates": close_pipe_refs(name=sub_pipe_code, pipe_refs=candidate_refs)},
                        ) from pipe_error

        # Pipes may call each other round a loop when a condition on it can leave it; a loop no condition can leave is
        # refused now, naming it, before any pipe is judged against the pipes it calls.
        check_pipe_loops_have_exits(pipes=self.pipe_library.root.values(), resolve_pipe=self.pipe_library.get_optional_pipe)

        validated_controllers: list[PipeController] = []
        for pipe in self._pipes_in_validation_order():
            if isinstance(pipe, PipeController):
                # Skip full validation for pipe controllers with unresolved cross-package dependencies
                if self._has_unresolved_cross_package_deps(pipe):
                    continue
                validated_controllers.append(pipe)
            pipe.validate_with_libraries()
        # Once every pipe is judged, so that a refusal always comes from the pipe at fault.
        for controller in validated_controllers:
            controller.walk_for_runs()

    def _pipes_in_validation_order(self) -> "list[PipeAbstract]":
        """The pipes in the order they were declared, except that each PipeBatch and PipeCondition comes first, after the pipes
        it runs.

        The load reports the first refusal it meets, and a pipe is judged against the declarations of those it calls. A batch or a
        condition declaring one value while it gives a list would have the sequence calling it told, by a fix applied without
        asking, to declare one value as well, so it is judged before its callers. It is itself judged against the declarations of
        the pipes it runs, so whatever they reach is judged before it.
        """
        ordered: dict[str, PipeAbstract] = {}
        seen: set[str] = set()
        for judged_first in self.pipe_library.root.values():
            # Told by its type rather than its class, whose module imports the hub that imports this one.
            if judged_first.type not in {PipeType.PIPE_BATCH, PipeType.PIPE_CONDITION}:
                continue
            # Each entry is a pipe with whether the pipes it calls were stacked already, in which case its own turn has come.
            stack: list[tuple[PipeAbstract, bool]] = [(judged_first, False)]
            while stack:
                pipe, is_turn = stack.pop()
                if is_turn:
                    ordered[pipe.visit_key] = pipe
                    continue
                if pipe.visit_key in seen:
                    continue
                seen.add(pipe.visit_key)
                stack.append((pipe, True))
                if isinstance(pipe, PipeController):
                    called_pipes = [self.pipe_library.get_optional_pipe(called_ref) for called_ref in sorted(pipe.pipe_dependencies())]
                    stack.extend((called_pipe, False) for called_pipe in reversed(called_pipes) if called_pipe is not None)
        for pipe in self.pipe_library.root.values():
            ordered.setdefault(pipe.visit_key, pipe)
        return list(ordered.values())

    def _validate_cross_package_pipe_dependency(self, *, pipe: PipeController, pipe_key: str, dep_alias: str | None, sub_pipe_code: str) -> None:
        """Refuse a reference into a dependency package that names a pipe the package does not have or does not export.

        A dependency's own references carry its alias (`crate_qualification.qualify_crate`), so this covers a
        package's calls to its own pipes as well as a consumer's calls into it. A reference whose alias names no
        loaded package is tolerated: that is a crate loaded without its packages, as a worker loads one, and the
        package is validated where it is loaded. So is a dependency's reference to another package: a dependency's own
        dependencies are never loaded, and its alias for one may name a different package the consumer loaded.

        A reference naming a pipe the package declares but could not build is refused naming that failure before
        anything is looked up, so a bare `alias->code` never falls through to another pipe of the same code.

        Raises:
            LibraryLoadingError: The package is loaded and has no such pipe, withholds it, or holds it as private
                while the referring pipe is not the package's own.
        """
        ref_alias, remainder = QualifiedRef.split_cross_package_ref(sub_pipe_code)
        if ref_alias not in self.dependency_libraries or (dep_alias is not None and ref_alias != dep_alias):
            return
        unbuilt_reason = self.pipe_library.unbuilt_dependency_pipe_reason(pipe_code=sub_pipe_code)
        if unbuilt_reason is not None:
            msg = (
                f"Pipe '{pipe_key}' references '{sub_pipe_code}', which the package loaded as '{ref_alias}' declares "
                f"but could not build: {unbuilt_reason}"
            )
            # The package declares the pipe: no other pipe is the one it meant.
            raise _pipe_dependency_refusal(
                pipe=pipe,
                missing_ref=sub_pipe_code,
                error_type=PipeValidationErrorType.UNRESOLVED_PIPE_DEPENDENCY,
                message=msg,
                params={"candidates": []},
            )
        try:
            sub_pipe = self.pipe_library.get_optional_pipe(pipe_code=sub_pipe_code)
        except PipeLibraryError as pipe_error:
            msg = _describe_unresolved_pipe_dependency(referring_pipe_ref=pipe.pipe_ref, missing_ref=sub_pipe_code, candidates={}, cause=pipe_error)
            raise _pipe_dependency_refusal(
                pipe=pipe,
                missing_ref=sub_pipe_code,
                error_type=PipeValidationErrorType.UNRESOLVED_PIPE_DEPENDENCY,
                message=msg,
                params={
                    "candidates": self._dependency_pipe_candidates(alias=ref_alias, missing_ref=sub_pipe_code, is_package_own=dep_alias == ref_alias)
                },
            ) from pipe_error
        if sub_pipe is None:
            if self.pipe_library.is_withheld_dependency_pipe(pipe_code=sub_pipe_code):
                raise _pipe_dependency_refusal(
                    pipe=pipe,
                    missing_ref=sub_pipe_code,
                    error_type=PipeValidationErrorType.UNEXPORTED_PIPE_DEPENDENCY,
                    message=_describe_unexported_pipe_dependency(referring_pipe_key=pipe_key, private_ref=sub_pipe_code, package_alias=ref_alias),
                    params={"pipe": sub_pipe_code, "package": ref_alias},
                )
            msg = (
                f"Pipe '{pipe_key}' references '{sub_pipe_code}', which does not exist. "
                f"The package loaded as '{ref_alias}' has no pipe '{remainder}'."
            )
            raise _pipe_dependency_refusal(
                pipe=pipe,
                missing_ref=sub_pipe_code,
                error_type=PipeValidationErrorType.UNRESOLVED_PIPE_DEPENDENCY,
                message=msg,
                params={
                    "candidates": self._dependency_pipe_candidates(alias=ref_alias, missing_ref=sub_pipe_code, is_package_own=dep_alias == ref_alias)
                },
            )
        # A package's private pipe is visible to that package's own pipes, and to nothing else.
        if ref_alias != dep_alias and self.pipe_library.is_private_dependency_pipe(pipe_key=f"{ref_alias}->{sub_pipe.pipe_ref}"):
            raise _pipe_dependency_refusal(
                pipe=pipe,
                missing_ref=sub_pipe_code,
                error_type=PipeValidationErrorType.UNEXPORTED_PIPE_DEPENDENCY,
                message=_describe_unexported_pipe_dependency(referring_pipe_key=pipe_key, private_ref=sub_pipe_code, package_alias=ref_alias),
                params={"pipe": sub_pipe_code, "package": ref_alias},
            )

    def _dependency_pipe_candidates(self, *, alias: str, missing_ref: str, is_package_own: bool) -> list[str]:
        """The pipes of the package loaded as ``alias`` nearest the reference that names none of them, each as a reference into it.

        Only the pipes the referring pipe may name are offered: those the package exports, and its private ones too when
        the reference is written in the package itself, which alone may name them.
        """
        dependency_refs = self.pipe_library.dependency_pipe_keys(alias=alias, with_private=is_package_own)
        return close_pipe_refs(name=missing_ref, pipe_refs=dependency_refs)

    def _index_pipe_refs_by_bare_code(self) -> dict[str, list[str]]:
        """Group every pipe ref in this library by its bare code, for failure-path diagnostics only.

        Aliased dependency entries are excluded: suggesting a pipe that only exists because some
        unrelated package happens to be installed is worse than suggesting nothing.
        """
        by_code: dict[str, list[str]] = defaultdict(list)
        # The own pipes a caller may be offered: beside a host's library directories, the caller's alone.
        for pipe_ref in self.pipe_library.selectable_own_pipe_refs():
            by_code[QualifiedRef.parse(pipe_ref).local_code].append(pipe_ref)
        return by_code

    def _has_unresolved_cross_package_deps(self, pipe: PipeController) -> bool:
        """Check if a pipe controller has cross-package dependencies that aren't loaded.

        A cross-package dep is only "unresolved" if the alias has no child library
        AND the pipe isn't found in the main pipe library.

        Args:
            pipe: The pipe controller to check

        Returns:
            True if the pipe has unresolved cross-package dependencies
        """
        for dep_code in pipe.pipe_dependencies():
            if QualifiedRef.has_cross_package_prefix(dep_code):
                # Check main pipe library first (aliased entries)
                if self.pipe_library.get_optional_pipe(dep_code) is not None:
                    continue
                # Check if the alias has a child library
                alias, _remainder = QualifiedRef.split_cross_package_ref(dep_code)
                if alias not in self.dependency_libraries:
                    return True
        return False

    def validate_concept_library_with_libraries(self) -> None:
        """Validate cross-package concept refines have their targets available.

        For each concept with a cross-package refines, verify the target exists
        in the corresponding child library via resolve_concept(). A load that resolves
        its bundles' dependencies refuses an unresolved one earlier, located on its
        `refines`, so one whose package is not loaded reaches this check only from a load
        that resolves none: a crate's, which carries no packages, or a dependency's own
        concepts, whose package's dependencies are not loaded. It is let through.
        """
        for concept in self.concept_library.root.values():
            if concept.refines and QualifiedRef.has_cross_package_prefix(concept.refines):
                resolved = self.resolve_concept(concept.refines)
                if resolved is None:
                    alias, remainder = QualifiedRef.split_cross_package_ref(concept.refines)
                    if alias in self.dependency_libraries:
                        msg = (
                            f"Concept '{concept.concept_ref}' refines cross-package concept '{concept.refines}' "
                            f"but '{remainder}' was not found in dependency '{alias}'"
                        )
                        raise LibraryError(msg).with_error_code(CoreCode.METHOD_CONCEPT_UNRESOLVED)
                    log.verbose(
                        f"The validation of concept '{concept.concept_ref}' was skipped: it refines cross-package concept "
                        f"'{concept.refines}' from unloaded dependency '{alias}'"
                    )

    def validate_domain_library_with_libraries(self) -> None:
        pass
