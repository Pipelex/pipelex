"""Helpers that install invented method packages under a temporary `.mthds/methods/` and write a consumer beside them."""

import shutil
from pathlib import Path

from pytest_mock import MockerFixture

from pipelex.libraries.exceptions import LibraryLoadingError
from pipelex.libraries.library import Library
from pipelex.pipe_controllers.sequence.pipe_sequence import PipeSequence
from pipelex.validation_error_types import PipeValidationErrorType
from tests.integration.pipelex.libraries.cases import AddressRefinesCases, ProbePackageCases


def isolate_installed_methods(*, mocker: MockerFixture, root: Path) -> None:
    """Point package discovery at `root` and disable fetch-on-miss, so only the packages a test installs exist."""
    mocker.patch("pipelex.cli.installed_methods.GLOBAL_METHODS_DIR", root / "global-methods")
    mocker.patch("pipelex.cli.installed_methods.PROJECT_METHODS_DIR", root / "project-methods")
    mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=False)


def install_package(*, root: Path, method_name: str, manifest: str, bundles: dict[str, str]) -> None:
    package_dir = root / ".mthds" / "methods" / method_name
    package_dir.mkdir(parents=True)
    (package_dir / "METHODS.toml").write_text(manifest, encoding="utf-8")
    for file_name, bundle in bundles.items():
        (package_dir / file_name).write_text(bundle, encoding="utf-8")


def install_probe(
    *,
    root: Path,
    manifest: str = ProbePackageCases.MANIFEST_EXPORTING_EVERYTHING,
    bundle: str = ProbePackageCases.DEP_BUNDLE,
) -> None:
    install_package(root=root, method_name=ProbePackageCases.METHOD_NAME, manifest=manifest, bundles={"probe_dep.mthds": bundle})


def vendor_probe(
    *,
    methods_dir: Path,
    manifest: str = ProbePackageCases.MANIFEST_EXPORTING_EVERYTHING,
    bundle: str = ProbePackageCases.DEP_BUNDLE,
) -> Path:
    """Write the probe package into a methods directory, laid out as `<methods_dir>/probe/…`, and return the directory."""
    package_dir = methods_dir / ProbePackageCases.METHOD_NAME
    package_dir.mkdir(parents=True)
    (package_dir / "METHODS.toml").write_text(manifest, encoding="utf-8")
    (package_dir / "probe_dep.mthds").write_text(bundle, encoding="utf-8")
    return methods_dir


def install_probe_globally(*, root: Path, bundle: str = ProbePackageCases.DEP_BUNDLE) -> None:
    """Install the probe package into the global store `isolate_installed_methods` points at under `root`."""
    vendor_probe(methods_dir=root / "global-methods", bundle=bundle)


def install_shipped_packages(*, root: Path, mocker: MockerFixture) -> None:
    """Make the fixtures' packages the only ones installed on this host, with fetching off."""
    isolate_installed_methods(mocker=mocker, root=root)
    shutil.copytree(AddressRefinesCases.SHIPPED_METHODS_DIR, root / "global-methods")


def write_consumer(*, root: Path, bundles: dict[str, str]) -> list[Path]:
    paths: list[Path] = []
    for file_name, bundle in bundles.items():
        path = root / file_name
        path.write_text(bundle, encoding="utf-8")
        paths.append(path)
    return paths


def sole_step_target(*, library: Library, pipe_key: str) -> str:
    """The pipe ref the single step of the sequence held under `pipe_key` names."""
    pipe = library.pipe_library.get_required_pipe(pipe_code=pipe_key)
    assert isinstance(pipe, PipeSequence)
    assert len(pipe.sequential_sub_pipes) == 1
    return pipe.pipe_steps[0].pipe_code


def refusal_types(exc: LibraryLoadingError) -> list[PipeValidationErrorType | None]:
    return [item.error_type for item in exc.pipe_concept_validation_errors or []]
