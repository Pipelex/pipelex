"""The MTHDS Test Corpus loader — how a consumer takes a view of the corpus.

Contract: ``conformance/specs/mthds-test-corpus.md`` (the cross-repo spec, kept in the ``conformance``
repo), section "Loader API".
A consumer selects entries by the axes it declares rather than by path convention, so
reorganizing storage never breaks it.
"""

import re
from collections.abc import Iterator
from pathlib import Path

from mthds.method_tree.discovery import BUNDLE_SUFFIX
from pydantic import BaseModel, ConfigDict

from pipelex.libraries.exceptions import MethodTreeLoadError
from pipelex.libraries.method_trees import list_local_method_tree_at_root
from pipelex.mthds_parsing.exceptions import MthdsParserError
from pipelex.pipeline.default_file_names import DEFAULT_INPUTS_FILE_NAME
from pipelex.pipeline.exceptions import MethodEntryError
from pipelex.pipeline.method_entry import select_method_entry
from pipelex.test_extras.mthds_corpus.exceptions import CorpusEntryError
from pipelex.test_extras.mthds_corpus.manifest import (
    ENTRY_NAME_PATTERN,
    MANIFEST_FILE_NAME,
    CorpusEntryManifest,
    EntryGranularity,
    EntryTier,
    EntryValidity,
)
from pipelex.test_extras.mthds_corpus.resources import entries_root
from pipelex.tools.misc.toml_utils import load_toml_from_path


class CorpusEntry(BaseModel):
    """One corpus entry: its manifest, its directory, and the paths a consumer needs."""

    model_config = ConfigDict(frozen=True)

    manifest: CorpusEntryManifest
    directory: Path
    bundle_path: Path
    inputs_path: Path | None

    @property
    def name(self) -> str:
        return self.manifest.name


def _resolve_bundle_path(*, directory: Path) -> Path:
    """Pick the entry's bundle file by the MTHDS protocol's entry rule, the one ``pipelex run bundle <dir>`` starts at.

    The contract says an entry directory is a valid CLI argument as it stands: a method's folder whose entry the rule
    selects, the ``main_pipe`` of its ``METHODS.toml`` or, with no manifest, the one its bundles declare, so ``run
    bundle <dir>`` starts at it while ``validate bundle <dir>`` judges the folder whole. That claim is made true by
    calling the rule the CLI calls (``select_method_entry`` over the folder's method tree) rather than by keeping a
    corpus copy of it: a copy is how the two drift. The rule reads only the manifest and the bundles' declarations,
    never validating a pipe, so an entry with no manifest whose bundle is deliberately invalid resolves as long as it
    declares its ``main_pipe``. Only the rendering of a failure is ours.

    The rule refuses a bundle whose declarations it cannot read, a ``main_pipe`` that is no pipe code among them, as
    ``run bundle <dir>`` refuses it. An entry authored to trigger that refusal holds that one bundle, which is the
    bundle the refusal names, so a single-bundle entry the rule cannot read resolves to its bundle.

    The entry directory is listed as its own root, with no Manifest Discovery: the corpus ships inside an installed
    package, and a ``METHODS.toml`` in one of its ancestors, such as a project above ``site-packages``, is no part of it.
    """
    try:
        tree = list_local_method_tree_at_root(root=directory)
    except MethodTreeLoadError as exc:
        msg = f"Corpus entry '{directory.name}' does not resolve to a bundle: {exc.message}"
        raise CorpusEntryError(msg) from exc
    try:
        entry = select_method_entry(tree=tree)
    except MthdsParserError as exc:
        bundle_paths = [tree_path for tree_path in tree.tree_paths if tree_path.endswith(BUNDLE_SUFFIX)]
        if len(bundle_paths) != 1:
            msg = f"Corpus entry '{directory.name}' does not resolve to a bundle: {exc.message}"
            raise CorpusEntryError(msg) from exc
        return tree.file_location(bundle_paths[0])
    except MethodEntryError as exc:
        msg = f"Corpus entry '{directory.name}' does not resolve to a bundle: {exc.message}"
        raise CorpusEntryError(msg) from exc
    return tree.file_location(entry.tree_path)


def load_entry(*, directory: Path) -> CorpusEntry:
    """Load one entry from its directory, enforcing the layout rules the contract pins."""
    manifest_path = directory / MANIFEST_FILE_NAME
    if not manifest_path.is_file():
        msg = f"Corpus entry '{directory.name}' has no '{MANIFEST_FILE_NAME}'"
        raise CorpusEntryError(msg)
    manifest = CorpusEntryManifest.model_validate(load_toml_from_path(manifest_path))
    if manifest.name != directory.name:
        msg = f"Corpus entry directory '{directory.name}' declares the name '{manifest.name}'; the two must match"
        raise CorpusEntryError(msg)
    inputs_path = directory / DEFAULT_INPUTS_FILE_NAME
    return CorpusEntry(
        manifest=manifest,
        directory=directory,
        bundle_path=_resolve_bundle_path(directory=directory),
        inputs_path=inputs_path if inputs_path.is_file() else None,
    )


def get_entry(*, name: str) -> CorpusEntry:
    """Load the one entry with this name — what a consumer that wants a specific method calls."""
    # A name is a name. Checking it against the pattern the contract already pins for entry names
    # is what keeps a path from being joined onto the entries root and resolving somewhere else.
    if not re.match(ENTRY_NAME_PATTERN, name):
        msg = f"'{name}' is not a corpus entry name; entry names are lowercase snake_case"
        raise CorpusEntryError(msg)
    directory = entries_root() / name
    if not directory.is_dir():
        msg = f"There is no corpus entry named '{name}'"
        raise CorpusEntryError(msg)
    return load_entry(directory=directory)


def iter_entries(
    *,
    tags: frozenset[str] | None = None,
    tier: EntryTier | None = None,
    validity: EntryValidity | None = None,
    granularity: EntryGranularity | None = None,
) -> Iterator[CorpusEntry]:
    """Yield the corpus entries matching every filter given, in entry-name order.

    Filters compose conjunctively, and omitting one places no restriction on that axis:

    - ``tags`` matches an entry that covers **all** the requested tags.
    - ``tier`` matches an entry whose tier is the requested one or cheaper, which is what a
      consumer running at a given tier can actually execute.
    - ``validity`` and ``granularity`` match exactly.

    Ordering is entry-name lexicographic and stable, so parametrized test ids do not churn.
    """
    for directory in sorted(entries_root().iterdir(), key=lambda path: path.name):
        if not directory.is_dir():
            continue
        entry = load_entry(directory=directory)
        if tags is not None and not tags.issubset(entry.manifest.covers):
            continue
        if tier is not None and entry.manifest.tier.rank > tier.rank:
            continue
        if validity is not None and entry.manifest.validity != validity:
            continue
        if granularity is not None and entry.manifest.granularity != granularity:
            continue
        yield entry
