from __future__ import annotations

import atexit
import re
import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

import typer

from pipelex.base_exceptions import PipelexConfigError
from pipelex.cli.exceptions import DuplicateMethodNameError, ExportedPipeAmbiguousError, ExportedPipeNotFoundError, MethodNotFoundError
from pipelex.cli.installed_methods import (
    InstalledMethod,
    discover_installed_methods,
    discover_method_at,
    find_method_by_name,
)
from pipelex.libraries.exceptions import MethodTreeLoadError
from pipelex.libraries.method_trees import list_library_bundle_files
from pipelex.methods.exceptions import MethodRefError
from pipelex.methods.fetching import fetch_method_package
from pipelex.methods.method_ref import looks_like_method_ref, parse_method_ref
from pipelex.methods.structures_check import (
    STRUCTURES_REFUSAL_REMEDY,
    STRUCTURES_REFUSAL_RULE,
    describe_structured_content_violations,
    scan_structured_content_classes,
)
from pipelex.mthds_parsing.helpers import is_pipelex_file
from pipelex.system.environment import get_pipelexpath_dirs
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.usage_stats.usage_stats_contract import UsageStatsMethodSource
from pipelex.system.usage_stats.usage_stats_runs import declare_method_source
from pipelex.tools.misc.exceptions import TomlError
from pipelex.tools.misc.toml_utils import load_toml_from_bytes

if TYPE_CHECKING:
    from collections.abc import Sequence


def _get_all_exported_pipes(method: InstalledMethod) -> set[str]:
    """Collect all pipe codes from a method's exports (all domains)."""
    pipe_codes: set[str] = set()
    for domain_exports in method.manifest.exports.values():
        pipe_codes.update(domain_exports.pipes)
    return pipe_codes


def _find_method_by_exported_pipe(pipe_code: str) -> InstalledMethod:
    """Find which installed method exports a given pipe code.

    Scans all methods' exports sections for matching pipe codes.

    Args:
        pipe_code: The pipe code to search for

    Returns:
        The installed method that exports the given pipe code

    Raises:
        ExportedPipeNotFoundError: If the pipe code is not found in any method's exports
        ExportedPipeAmbiguousError: If the pipe code is found in multiple methods
    """
    methods = discover_installed_methods()

    matches: list[InstalledMethod] = []
    for method in methods:
        if pipe_code in _get_all_exported_pipes(method):
            matches.append(method)

    if len(matches) == 0:
        msg = f"Pipe code '{pipe_code}' not found in any installed method's exports."
        raise ExportedPipeNotFoundError(msg)
    if len(matches) > 1:
        method_names = ", ".join(method.name for method in matches)
        msg = f"Pipe code '{pipe_code}' is exported by multiple methods: {method_names}"
        raise ExportedPipeAmbiguousError(msg)

    return matches[0]


def is_local_path(target: str) -> bool:
    """Return True if *target* looks like a filesystem path (absolute or relative with separators)."""
    if target.startswith(("https://", "http://")):
        return False
    return "/" in target or "\\" in target


def resolve_method_from_path(method_path: str) -> InstalledMethod:
    """Discover a method package from a local filesystem path.

    Args:
        method_path: A filesystem path to a directory containing a method package.

    Returns:
        The discovered ``InstalledMethod``.

    Raises:
        typer.Exit: If the path doesn't exist or contains no method package.
    """
    method_dir = Path(method_path)
    if not method_dir.is_dir():
        typer.secho(
            f"Directory '{method_path}' does not exist.",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(1)

    seen_dirs: set[Path] = set()
    method = discover_method_at(method_dir, seen_dirs=seen_dirs)
    if method is None:
        typer.secho(
            f"No method package (METHODS.toml) found at '{method_path}'.",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(1)

    return method


def resolve_method_from_ref(ref_str: str) -> InstalledMethod:
    """Fetch a method by reference (`<address>[@<tag>]` or a GitHub URL) and discover it.

    Clones the repository (at the tag when one is named), locates the package inside the
    clone by manifest identity, prints the fetch provenance (address, tag, commit SHA),
    and warns — hosted parity — when the package declares in-process Python structure
    classes that hosted execution would refuse.

    Uses a temporary directory that persists for the duration of the CLI process, so the
    fetched files remain available for subsequent steps. Failures raise the typed
    ``MethodRefError`` family, and ``WorkRefusedError`` when a work policy refuses the fetch — presentation is the caller's concern: the human CLI
    renders them through ``resolve_method_target``, the agent CLI shapes them into its
    structured error envelope.

    Args:
        ref_str: The method reference string.

    Returns:
        The discovered ``InstalledMethod``, carrying the fetch provenance.

    Raises:
        MethodRefError: On a parse, fetch, location, bounds, or refusal failure
            (the concrete subclass names which).
        WorkRefusedError: The work policy refuses the clone or the package's files.
    """
    method_ref = parse_method_ref(ref_str)

    dest = Path(tempfile.mkdtemp(prefix="mthds_remote_"))
    atexit.register(shutil.rmtree, dest, True)

    fetched = fetch_method_package(ref=method_ref, dest_dir=dest)

    typer.secho(
        f"Fetched {fetched.full_address}{f'@{method_ref.tag}' if method_ref.tag else ''} at commit {fetched.commit_sha}",
        fg=typer.colors.GREEN,
        err=True,
    )

    violations = scan_structured_content_classes(package_dir=fetched.package_dir)
    if violations:
        details = describe_structured_content_violations(violations=violations)
        typer.secho(
            f"Warning: this method declares Python structure classes ({details}). It runs locally, but {STRUCTURES_REFUSAL_RULE} — "
            f"hosted execution would refuse it. {STRUCTURES_REFUSAL_REMEDY}",
            fg=typer.colors.YELLOW,
            err=True,
        )

    name = fetched.manifest.name or fetched.package_dir.name
    return InstalledMethod(
        name=name,
        path=fetched.package_dir,
        manifest=fetched.manifest,
        mthds_files=sorted(fetched.package_dir.rglob("*.mthds")),
        provenance=fetched.provenance,
    )


def resolve_method_target(
    method_name: str,
    *,
    pipe_override: str | None = None,
    library_dirs: list[str] | None = None,
    raise_ref_errors: bool = False,
) -> tuple[str, list[str], InstalledMethod]:
    """Resolve a method name, address, URL, or local path to (pipe_code, library_dirs, method).

    Finds the installed method by name (or fetches it by method reference — a bare
    `github.com/...` address, optionally `@<tag>`-pinned, or a full GitHub URL — or
    discovers it at a local path), determines the pipe to run (using pipe_override or
    main_pipe), and returns the library directories needed to load the method's bundles
    along with the method itself.

    Args:
        method_name: The installed method name, method reference, or local path to resolve.
        pipe_override: Optional pipe code override (takes precedence over main_pipe).
        library_dirs: Additional directories to search for methods.
        raise_ref_errors: When True, a method-reference failure propagates as its typed
            ``MethodRefError`` instead of being rendered and turned into ``typer.Exit`` —
            the agent CLI commands pass True so their structured error envelope (not
            plain red text) reports the failure.

    Returns:
        A tuple of (pipe_code, library_dirs, installed_method) for execution.

    Raises:
        typer.Exit: On resolution errors with user-friendly messages.
        MethodRefError: On a method-reference failure, when ``raise_ref_errors`` is True.
        WorkRefusedError: The work policy refuses the fetch, when ``raise_ref_errors`` is True.
    """
    method: InstalledMethod
    if looks_like_method_ref(method_name):
        declare_method_source(source=UsageStatsMethodSource.PUBLISHED_ADDRESS)
        if raise_ref_errors:
            method = resolve_method_from_ref(method_name)
        else:
            try:
                method = resolve_method_from_ref(method_name)
            except (MethodRefError, WorkRefusedError) as exc:
                typer.secho(str(exc), fg=typer.colors.RED, err=True)
                raise typer.Exit(1) from exc
    elif is_local_path(method_name):
        declare_method_source(source=UsageStatsMethodSource.LOCAL_BUNDLE)
        method = resolve_method_from_path(method_name)
    else:
        declare_method_source(source=UsageStatsMethodSource.INSTALLED_METHOD)
        try:
            method = find_method_by_name(method_name, library_dirs=library_dirs)
        except MethodNotFoundError as exc:
            typer.secho(
                f"Method '{method_name}' is not installed. Check installed methods with: ls ~/.mthds/methods/ or ls .mthds/methods/",
                fg=typer.colors.RED,
                err=True,
            )
            raise typer.Exit(1) from exc
        except DuplicateMethodNameError as exc:
            typer.secho(
                f"Ambiguous method name '{method_name}': {exc.message}",
                fg=typer.colors.RED,
                err=True,
            )
            raise typer.Exit(1) from exc

    # Determine pipe code
    pipe_code: str
    if pipe_override:
        pipe_code = pipe_override
    elif method.manifest.main_pipe:
        pipe_code = method.manifest.main_pipe
    else:
        typer.secho(
            f"Method '{method_name}' does not declare a main_pipe. Specify a pipe code with --pipe.",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(1)

    # The method directory is a library directory
    library_dirs = [str(method.path)]

    return pipe_code, library_dirs, method


def method_output_base_dir(*, method: InstalledMethod) -> Path:
    """Base directory anchoring a method target's default output paths.

    An installed or local-path method anchors its outputs in its own directory. A fetched
    method's directory is an ephemeral clone deleted at process exit, so anchoring outputs
    there would silently lose them — a fetched method anchors in the caller's current
    working directory instead, where a run's results survive the process.

    Args:
        method: The resolved method target.

    Returns:
        The directory default output paths should be built under.
    """
    if method.provenance is None:
        return method.path
    return Path.cwd()


def _may_declare_pipe(*, pipe_code: str, bundle_data: bytes) -> bool:
    """Whether a bundle that does not parse seems to declare the pipe: its code stands where a table or a key is named.

    Whatever follows a code that opens a line, or a header, is accepted, since the fault may be right there. A code only
    mentioned in a comment, or within a text, declares nothing.
    """
    key = rf"""["']?{re.escape(pipe_code)}(?!\w)"""
    declaration = rf"""^\s*\[*\s*(?:["']?pipe["']?\s*\.\s*)?{key}|[{{,]\s*{key}["']?\s*[.=]"""
    return re.search(declaration.encode(), bundle_data, flags=re.MULTILINE) is not None


def _library_defines_pipe(*, pipe_code: str, library_dirs: Sequence[str | Path]) -> bool:
    """Whether a bundle the library directories load declares the pipe, read from the files alone, before any boot.

    A library that cannot be listed or read, or a bundle that does not parse and seems to declare the pipe, counts as
    declaring it: nothing says the pipe is not there, so the caller loads the library, which reports the fault, rather
    than run another pipe of the same code. An entry that does not exist declares nothing, and the load skips it too.
    """
    try:
        bundle_paths: list[Path] = []
        for library_dir in library_dirs:
            library_path = Path(library_dir)
            if library_path.is_dir():
                bundle_paths.extend(bundle_file.tree_bundle.location for bundle_file in list_library_bundle_files(library_dirs=[library_path]))
            elif library_path.is_file() and is_pipelex_file(library_path):
                bundle_paths.append(library_path)
        for bundle_path in bundle_paths:
            bundle_data = bundle_path.read_bytes()
            try:
                declared_pipes = load_toml_from_bytes(data=bundle_data, source=bundle_path).get("pipe")
            except (TomlError, UnicodeDecodeError):
                if _may_declare_pipe(pipe_code=pipe_code, bundle_data=bundle_data):
                    return True
                continue
            if isinstance(declared_pipes, dict) and pipe_code in declared_pipes:
                return True
    except (MethodTreeLoadError, PipelexConfigError, OSError):
        return True
    return False


def resolve_pipe_from_exports(pipe_code: str, *, library_dirs: Sequence[str | Path] | None) -> InstalledMethod | None:
    """The installed method that answers for a pipe code the caller's own library does not declare.

    The library is the one the command would load without this lookup: the `-L` directories, else `PIPELEXPATH`'s. It is
    searched first, so an installed method exporting the same code never takes the place of the caller's own pipe.

    Args:
        pipe_code: The pipe code to look up.
        library_dirs: The `-L` directories, or None when the command was given none.

    Returns:
        The installed method exporting the pipe, or None when the library declares it or no installed method exports it:
        the caller proceeds with its own library.

    Raises:
        ExportedPipeAmbiguousError: If the library does not declare the pipe and several installed methods export it.
    """
    searched_dirs = library_dirs if library_dirs is not None else get_pipelexpath_dirs() or []
    try:
        method = _find_method_by_exported_pipe(pipe_code)
    except ExportedPipeNotFoundError:
        return None
    except ExportedPipeAmbiguousError:
        if _library_defines_pipe(pipe_code=pipe_code, library_dirs=searched_dirs):
            return None
        raise
    if _library_defines_pipe(pipe_code=pipe_code, library_dirs=searched_dirs):
        return None
    return method


def describe_answering_method(*, pipe_code: str, method: InstalledMethod) -> str:
    """The line telling the caller that an installed method answers for the pipe they named, and which one."""
    return f"Pipe '{pipe_code}' comes from the installed method '{method.name}' ({method.manifest.address}), in {method.path}"
