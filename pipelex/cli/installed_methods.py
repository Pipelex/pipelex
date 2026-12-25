"""Discovery, lookup, and installation of installed methods on the filesystem.

Scans ~/.mthds/methods/ (global) and .mthds/methods/ (project-local) for
installed method packages, and owns the write path that installs a fetched
package into that store (one directory per method, `METHODS.toml` at its root —
the same layout the `mthds` CLI's installer writes).
"""

import shutil
import tempfile
from pathlib import Path

from mthds.package.discovery import MANIFEST_FILENAME
from mthds.package.manifest.parser import parse_methods_toml
from mthds.package.manifest.schema import MethodsManifest
from mthds.protocol.problem.registry import CoreCode
from pydantic import BaseModel, ValidationError

from pipelex.cli.exceptions import DuplicateMethodNameError, MethodNotFoundError
from pipelex.methods.exceptions import MethodInstallError
from pipelex.methods.fetching import MethodProvenance
from pipelex.methods.package_reason import MethodPackageReason

GLOBAL_METHODS_DIR = Path.home() / ".mthds" / "methods"
PROJECT_METHODS_DIR = Path(".mthds") / "methods"

# Written beside METHODS.toml when a method is installed by fetch: the address, the tag when one
# was named, the commit SHA of what was actually cloned — tags can move, the SHA explains runs —
# and the display name the manifest declares. A sidecar written before the display name was
# recorded still reads, its display name null.
PROVENANCE_FILENAME = ".provenance.json"

_STAGING_SUFFIX = ".staging"


class InstalledMethod(BaseModel):
    """An installed method discovered from the filesystem.

    ``provenance`` is set only for methods fetched by reference: the address, the tag when
    one was named, the commit SHA of what was actually cloned, and the manifest's display name.
    """

    name: str
    path: Path
    manifest: MethodsManifest
    mthds_files: list[Path]
    provenance: MethodProvenance | None = None


def _read_provenance(*, method_dir: Path) -> MethodProvenance | None:
    """Read the fetch provenance sidecar of an installed method, if present and parseable."""
    provenance_path = method_dir / PROVENANCE_FILENAME
    if not provenance_path.is_file():
        return None
    try:
        # Validated from the bytes, so pydantic reports a sidecar that is not UTF-8 as invalid JSON too.
        return MethodProvenance.model_validate_json(provenance_path.read_bytes())
    except ValidationError:
        # A hand-edited, stale or corrupt sidecar must not break discovery — the method is still usable,
        # it just has no recorded provenance.
        return None


def discover_installed_methods(
    *,
    include_global: bool = True,
    include_project: bool = True,
    extra_search_dirs: list[Path] | None = None,
) -> list[InstalledMethod]:
    """Scan ~/.mthds/methods/ and ./.mthds/methods/ for installed methods.

    For each subdirectory with a METHODS.toml:
    - Parse the manifest and get ``name`` from it (falls back to directory name)
    - Collect all .mthds files recursively

    Args:
        include_global: Whether to scan the global methods directory
        include_project: Whether to scan the project-local methods directory
        extra_search_dirs: Additional .mthds/methods/ directories to scan

    Returns:
        A list of discovered installed methods
    """
    methods: list[InstalledMethod] = []
    seen_dirs: set[Path] = set()
    dirs_to_scan: list[Path] = []

    if include_project:
        project_dir = PROJECT_METHODS_DIR.resolve()
        if project_dir.is_dir():
            dirs_to_scan.append(project_dir)
            seen_dirs.add(project_dir)

    if extra_search_dirs:
        for extra_dir in extra_search_dirs:
            resolved = extra_dir.resolve()
            if resolved.is_dir() and resolved not in seen_dirs:
                dirs_to_scan.append(resolved)
                seen_dirs.add(resolved)

    if include_global:
        global_dir = GLOBAL_METHODS_DIR.resolve()
        if global_dir.is_dir() and global_dir not in seen_dirs:
            dirs_to_scan.append(global_dir)

    for methods_dir in dirs_to_scan:
        for subdir in sorted(methods_dir.iterdir()):
            if not subdir.is_dir():
                continue
            if subdir.name.startswith("."):
                # Dot-prefixed directories are never methods — this also keeps a leftover
                # install-staging directory out of discovery.
                continue
            manifest_path = subdir / MANIFEST_FILENAME
            if not manifest_path.is_file():
                continue

            content = manifest_path.read_text(encoding="utf-8")
            manifest = parse_methods_toml(content)

            name = manifest.name if manifest.name is not None else subdir.name

            mthds_files = sorted(subdir.rglob("*.mthds"))

            methods.append(
                InstalledMethod(
                    name=name,
                    path=subdir,
                    manifest=manifest,
                    mthds_files=mthds_files,
                    provenance=_read_provenance(method_dir=subdir),
                )
            )

    return methods


def discover_method_at(method_dir: Path, *, seen_dirs: set[Path]) -> InstalledMethod | None:
    """Try to discover a single method at *method_dir*.

    Returns an ``InstalledMethod`` if the directory contains a ``METHODS.toml``,
    or ``None`` otherwise. Updates *seen_dirs* in place.
    """
    resolved = method_dir.resolve()
    if resolved in seen_dirs or not resolved.is_dir():
        return None
    seen_dirs.add(resolved)

    manifest_path = resolved / MANIFEST_FILENAME
    if not manifest_path.is_file():
        return None

    content = manifest_path.read_text(encoding="utf-8")
    manifest = parse_methods_toml(content)

    name = manifest.name if manifest.name is not None else resolved.name

    mthds_files = sorted(resolved.rglob("*.mthds"))

    return InstalledMethod(
        name=name,
        path=resolved,
        manifest=manifest,
        mthds_files=mthds_files,
        provenance=_read_provenance(method_dir=resolved),
    )


def discover_methods_from_library_dirs(
    library_dirs: list[str],
) -> list[InstalledMethod]:
    """Discover methods from explicit library directories.

    For each directory in ``library_dirs``:

    - If the directory itself contains a ``METHODS.toml``, it is recognised as a
      method (the ``-L`` flag points directly to the method directory).
    - Otherwise, the directory is searched recursively for ``METHODS.toml`` files,
      so ``-L .`` finds methods at any depth below the current directory.

    Args:
        library_dirs: Paths to directories that may contain methods

    Returns:
        A list of discovered installed methods, deduplicated by resolved path
    """
    methods: list[InstalledMethod] = []
    seen_dirs: set[Path] = set()

    for dir_str in library_dirs:
        lib_dir = Path(dir_str).resolve()
        if not lib_dir.is_dir():
            continue

        # First, check if the directory itself is a method
        method = discover_method_at(lib_dir, seen_dirs=seen_dirs)
        if method is not None:
            methods.append(method)
            continue

        # Otherwise, recursively find all METHODS.toml files below this directory
        for manifest_path in sorted(lib_dir.rglob(MANIFEST_FILENAME)):
            method_dir = manifest_path.parent
            sub_method = discover_method_at(method_dir, seen_dirs=seen_dirs)
            if sub_method is not None:
                methods.append(sub_method)

    return methods


def find_methods_by_full_address(
    *,
    full_address: str,
    methods: list[InstalledMethod] | None = None,
    extra_search_dirs: list[Path] | None = None,
) -> list[InstalledMethod]:
    """Find every installed copy of a method by its full address, in the order the stores are searched.

    Several stores may each hold a copy of one package, at different versions: a reference pinning a version picks
    among them. Matching is that of :func:`find_method_by_full_address`, which gives the first.

    Args:
        full_address: The full package address to search for
        methods: Pre-discovered methods list; if None, runs discovery
        extra_search_dirs: Additional .mthds/methods/ directories to scan

    Returns:
        The matching installed methods, empty when there is none
    """
    if methods is None:
        methods = discover_installed_methods(extra_search_dirs=extra_search_dirs)
    folded = full_address.casefold()
    return [method for method in methods if f"{method.manifest.address}/{method.name}".casefold() == folded]


def find_method_by_full_address(
    full_address: str,
    *,
    methods: list[InstalledMethod] | None = None,
    extra_search_dirs: list[Path] | None = None,
) -> InstalledMethod | None:
    """Find an installed method by its full address (manifest address + "/" + name).

    The full address is computed as ``manifest.address + "/" + name`` for each
    discovered installed method. For example, a package with
    ``address = "github.com/Pipelex/methods"`` and ``name = "documents"`` has
    the full address ``"github.com/Pipelex/methods/documents"``. Matching is
    case-insensitive, mirroring GitHub's own owner/repository semantics (and the
    fetch path's manifest-identity matching).

    Args:
        full_address: The full package address to search for
        methods: Pre-discovered methods list; if None, runs discovery
        extra_search_dirs: Additional .mthds/methods/ directories to scan

    Returns:
        The matching InstalledMethod, or None if no match is found
    """
    return next(iter(find_methods_by_full_address(full_address=full_address, methods=methods, extra_search_dirs=extra_search_dirs)), None)


def find_method_by_name(
    method_name: str,
    *,
    methods: list[InstalledMethod] | None = None,
    library_dirs: list[str] | None = None,
) -> InstalledMethod:
    """Find a method by name.

    Args:
        method_name: The method name to search for
        methods: Pre-discovered methods list; if None, runs discovery
        library_dirs: Additional directories to check for methods

    Returns:
        The matching InstalledMethod

    Raises:
        MethodNotFoundError: If no method matches the given name
        DuplicateMethodNameError: If multiple methods share the same name
    """
    if methods is None:
        methods = discover_installed_methods()

    # Merge in methods discovered from library dirs, deduplicating by resolved path
    all_methods = list(methods)
    if library_dirs:
        seen_paths = {method.path.resolve() for method in all_methods}
        for lib_method in discover_methods_from_library_dirs(library_dirs):
            if lib_method.path.resolve() not in seen_paths:
                all_methods.append(lib_method)
                seen_paths.add(lib_method.path.resolve())

    matches = [method for method in all_methods if method.name == method_name]

    if len(matches) == 0:
        msg = f"No installed method named '{method_name}' found."
        raise MethodNotFoundError(msg)
    if len(matches) > 1:
        locations = ", ".join(str(method.path) for method in matches)
        msg = f"Multiple methods named '{method_name}' found: {locations}"
        raise DuplicateMethodNameError(msg)

    return matches[0]


def _resolve_occupied_install_target(*, final_dir: Path, name: str, full_address: str | None) -> InstalledMethod:
    """Decide what an already-occupied install target means: the same package, or a collision.

    When the occupant is a method package whose full address matches *full_address* (another
    process won the install race), the occupant is returned and used as-is. Anything else — a
    package with a different address (two packages sharing the bare name *name*), or content
    that is not a method package — is a loud collision error; the wrong package is never
    silently loaded and the occupant is never silently overwritten.

    Raises:
        MethodInstallError: The occupant is not the same package.
    """
    occupant = discover_method_at(final_dir, seen_dirs=set())
    occupant_address: str | None = None
    if occupant is not None:
        # A fetched copy records the address it was fetched under, which its directory's name does not alter when the
        # manifest declares no name.
        occupant_address = occupant.provenance.address if occupant.provenance is not None else f"{occupant.manifest.address}/{occupant.name}"
    if occupant is not None and full_address is not None and occupant_address is not None and occupant_address.casefold() == full_address.casefold():
        return occupant
    requested = full_address or name
    occupant_desc = f"method '{occupant_address}'" if occupant_address else "content that is not a method package"
    msg = (
        f"Cannot install method '{requested}': '{final_dir}' is already occupied by {occupant_desc} — "
        f"two method packages share the directory name '{name}'. Remove '{final_dir}' to let this package install there."
    )
    raise MethodInstallError(msg)


def install_method_package(
    *,
    package_dir: Path,
    name: str,
    full_address: str | None = None,
    provenance: MethodProvenance | None = None,
    methods_dir: Path | None = None,
    dir_name: str | None = None,
) -> InstalledMethod:
    """Install a method package directory into the installed-methods store.

    Copies *package_dir* into ``<methods_dir>/<dir_name>/`` (the global
    ``~/.mthds/methods/`` by default, *name* by default) using a per-attempt unique staging directory
    and an atomic rename, stripping any ``.git/`` and writing the fetch provenance
    sidecar when one is given — so a partially-written install is never discovered
    and concurrent installers never share staging state.

    An already-occupied target is resolved by identity, before and after the copy:
    an occupant whose full address matches *full_address* (a concurrent install of
    the same package) is returned and used as-is; any other occupant is a loud
    collision error — bare directory names are not unique across addresses, and
    the wrong package must never be silently loaded or overwritten.

    Args:
        package_dir: The package directory to copy from (e.g. inside a fresh clone).
        name: The method name — becomes the install directory's name unless *dir_name* names another.
        full_address: The package's full address, used to verify an occupant's identity
            and to name the package in collision errors.
        provenance: The fetch provenance to record beside the manifest, if any.
        methods_dir: Override for the installed-methods root (tests, project-local installs).
        dir_name: The install directory's name, when it is not *name*: a store keyed by more than
            the name, such as a runtime's own store of fetched packages, keyed by address and commit.

    Returns:
        The installed method, discovered from its final location — freshly written, or a
        matching occupant a concurrent installer put there first.

    Raises:
        MethodInstallError: If *name* escapes the methods directory, the target is
            occupied by a different package, or the copy fails.
    """
    target_root = (methods_dir or GLOBAL_METHODS_DIR).resolve()
    target_root.mkdir(parents=True, exist_ok=True)

    install_dir_name = dir_name or name
    final_dir = (target_root / install_dir_name).resolve()
    if final_dir == target_root or final_dir.parent != target_root or install_dir_name.startswith("."):
        msg = f"Cannot install method '{name}': the name escapes the methods directory '{target_root}' or is not a valid method directory name."
        raise MethodInstallError(msg).with_error_code(CoreCode.METHOD_PACKAGE_INVALID).with_params(reason=MethodPackageReason.PACKAGE_NAME_INVALID)
    if final_dir.exists():
        return _resolve_occupied_install_target(final_dir=final_dir, name=install_dir_name, full_address=full_address)

    staging_dir = Path(tempfile.mkdtemp(dir=target_root, prefix=f".{install_dir_name}{_STAGING_SUFFIX}-"))
    try:
        shutil.copytree(package_dir, staging_dir, dirs_exist_ok=True)
        git_dir = staging_dir / ".git"
        if git_dir.exists():
            shutil.rmtree(git_dir)
        if provenance is not None:
            (staging_dir / PROVENANCE_FILENAME).write_text(provenance.model_dump_json(indent=2) + "\n", encoding="utf-8")
        staging_dir.rename(final_dir)
    except OSError as exc:
        shutil.rmtree(staging_dir, ignore_errors=True)
        if final_dir.exists():
            # The rename lost a race: someone installed into the target between our existence
            # check and our rename. Resolve the occupant by identity, exactly as above.
            return _resolve_occupied_install_target(final_dir=final_dir, name=install_dir_name, full_address=full_address)
        msg = f"Failed to install method '{name}' into '{target_root}': {exc}"
        raise MethodInstallError(msg) from exc

    installed = discover_method_at(final_dir, seen_dirs=set())
    if installed is None:
        shutil.rmtree(final_dir, ignore_errors=True)
        msg = f"Installed method '{name}' at '{final_dir}' carries no {MANIFEST_FILENAME} — the source package was not a method package."
        raise MethodInstallError(msg).with_error_code(CoreCode.METHOD_PACKAGE_INVALID).with_params(reason=MethodPackageReason.MANIFEST_MISSING)
    return installed
