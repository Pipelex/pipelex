"""The `.mthds` files a run's graph was built from, collected from the library the run loaded.

A graph page embeds them, so its viewer shows the method's own words and the default readings derived from it. They are the
texts the parser read for this run, kept on each bundle (`PipelexBundleBlueprint.mthds_text`): no folder is read again, so
a file edited since the load changes nothing.

Only the files the run's entry pipe reaches are collected, never the whole library: a library directory may hold other
methods, whose source must not travel in a page someone shares. A file is reached when it declares a pipe the entry pipe
runs, however deep, or a concept one of those pipes reads or writes, or one such a concept refines or holds in a field.
A dependency package's files are not the library's own and are not followed.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from pipelex import log
from pipelex.core.concepts.concept_blueprint import ConceptBlueprint
from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint
from pipelex.core.pipes.variable_multiplicity import parse_concept_with_multiplicity
from pipelex.graph.method_source import MethodSource
from pipelex.interpreter_hub import get_current_library, get_library_manager, get_own_pipes
from pipelex.pipeline.input_form import qualify_current_library_crate
from pipelex.tools.log.error_fields import error_fields

if TYPE_CHECKING:
    from pipelex.core.pipes.pipe_output import PipeOutput
    from pipelex.libraries.crate_qualification import QualifiedCrateContent
    from pipelex.mthds_parsing.pipelex_bundle_blueprint import PipelexBundleBlueprint
    from pipelex.pipe_machinery.pipe_abstract import PipeAbstract

_UNNAMED_FILE_NAME = "bundle.mthds"


def collect_method_sources(*, entry_pipe: PipeAbstract) -> list[MethodSource] | None:
    """The files of the current library the entry pipe reaches, in the order they were loaded, each under a name of its own.

    Must run inside the run's library window, as the I/O artifacts do.

    Args:
        entry_pipe: The pipe the run started from, as the current library holds it.

    Returns:
        The files, or None when this process holds no source of the method: the library was loaded from a crate, as a
        worker's is, the entry pipe belongs to a dependency package, or a bundle it reaches was built without a text. A
        method is embedded whole or not at all, since the viewer would derive wrong readings from a part of it.
    """
    blueprints = get_library_manager().get_accumulated_blueprints(get_current_library())
    if not blueprints or not any(own_pipe is entry_pipe for own_pipe in get_own_pipes()):
        return None
    reached_refs = _reached_refs(entry_pipe_ref=entry_pipe.pipe_ref, qualified=qualify_current_library_crate())
    taken_names: set[str] = set()
    sources: list[MethodSource] = []
    for blueprint in blueprints:
        if not _declares_any(blueprint=blueprint, refs=reached_refs):
            continue
        if blueprint.mthds_text is None:
            return None
        name = _unique_name(name=_name_of(blueprint=blueprint), taken_names=taken_names)
        taken_names.add(name)
        sources.append(MethodSource(name=name, content=blueprint.mthds_text))
    return sources or None


def set_method_sources_on_output(*, pipe_output: PipeOutput, entry_pipe: PipeAbstract) -> None:
    """Set the method's files on a run's output, beside its graph, when it has a graph and no files yet.

    Best effort and blind on purpose, like the I/O artifacts: a run calls it in the `finally` ahead of its delivery, so an
    exception escaping here would replace the run's own outcome. The run then keeps its result, and its graph page holds
    the graph alone.
    """
    if pipe_output.graph_spec is None or pipe_output.method_sources is not None:
        return
    try:
        pipe_output.set_method_sources(method_sources=collect_method_sources(entry_pipe=entry_pipe))
    except Exception as collect_error:  # ruff: ignore[blind-except]
        log.warning("The method's files could not be collected for the run's graph", fields=error_fields(exc=collect_error))


def _reached_refs(*, entry_pipe_ref: str, qualified: QualifiedCrateContent) -> set[str]:
    """The refs of every own pipe and concept the entry pipe reaches, itself included.

    A pipe ref and a concept ref never collide, a pipe code being snake_case and a concept code PascalCase. A ref the
    crate does not hold, such as a native concept, a dependency's pipe or a condition's `continue`, leads nowhere.
    """
    reached: set[str] = set()
    pending = [entry_pipe_ref]
    while pending:
        ref = pending.pop()
        if ref in reached:
            continue
        if (pipe_blueprint := qualified.pipes.get(ref)) is not None:
            reached.add(ref)
            pending.extend(pipe_blueprint.pipe_dependencies)
            concept_specs = [*(pipe_blueprint.inputs_concept_specs or {}).values(), pipe_blueprint.output]
            pending.extend(parse_concept_with_multiplicity(concept_spec).concept_ref_or_code for concept_spec in concept_specs)
        elif (concept := qualified.concepts.get(ref)) is not None:
            reached.add(ref)
            if isinstance(concept, ConceptBlueprint):
                pending.extend(_refs_of_concept(concept=concept))
    return reached


def _refs_of_concept(*, concept: ConceptBlueprint) -> list[str]:
    refs: list[str] = []
    if concept.refines:
        refs.append(concept.refines)
    if isinstance(concept.structure, dict):
        for field in concept.structure.values():
            if isinstance(field, ConceptStructureBlueprint):
                refs.extend(ref for ref in (field.concept_ref, field.item_concept_ref) if ref)
    return refs


def _declares_any(*, blueprint: PipelexBundleBlueprint, refs: set[str]) -> bool:
    codes = [*(blueprint.pipe or {}), *(blueprint.concept or {})]
    return any(f"{blueprint.domain}.{code}" in refs for code in codes)


def _name_of(*, blueprint: PipelexBundleBlueprint) -> str:
    """The file's path in its method's tree, else its bare name.

    Never `blueprint.source`, which may be a path of this host: the page travels.
    """
    tree_bundle = blueprint.tree_bundle
    if tree_bundle is not None and tree_bundle.tree_path:
        return tree_bundle.tree_path
    host_file = blueprint.host_bundle_file
    return host_file.name if host_file is not None else _UNNAMED_FILE_NAME


def _unique_name(*, name: str, taken_names: set[str]) -> str:
    """The name, numbered when another file has it already: the viewer refuses two files of one name."""
    path = PurePosixPath(name)
    candidate = name
    number = 2
    while candidate in taken_names:
        candidate = str(path.with_name(f"{path.stem}-{number}{path.suffix}"))
        number += 1
    return candidate
