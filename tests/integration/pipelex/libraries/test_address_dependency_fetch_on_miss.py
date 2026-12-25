"""Load-path integration for fetch-on-miss: an address-referenced dependency missing from the
installed methods is fetched (mocked to a local fixture package), installed into the (redirected)
global methods directory, and loaded so pipe resolution proceeds.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest
from mthds.package.manifest.parser import parse_methods_toml

from pipelex.cli.installed_methods import PROVENANCE_FILENAME
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.interpreter_hub import get_library_manager
from pipelex.libraries.exceptions import LibraryLoadingError
from pipelex.methods.exceptions import MethodFetchedPythonRefusedError
from pipelex.methods.fetching import FetchedMethodPackage
from pipelex.methods.method_ref import parse_method_ref
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.runtime_hub import get_runtime_hub
from pipelex.system.runtime import IntegrationMode
from pipelex.validation_error_types import PipeValidationErrorType

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

    from pytest_mock import MockerFixture

    from pipelex.methods.method_ref import MethodRef

DEP_ALIAS = "github.com/pipelex-tests/fom-dep-methods/scoring"
COMMIT_SHA = "c" * 40

DEP_MANIFEST = """\
[package]
name = "scoring"
address = "github.com/pipelex-tests/fom-dep-methods"
version = "0.1.0"
description = "Scoring dependency for the fetch-on-miss load test"

[exports.fom_scoring]
pipes = ["fom_compute_score"]
"""

DEP_BUNDLE = """\
domain    = "fom_scoring"
main_pipe = "fom_compute_score"

[concept.FomWeightedScore]
description = "A weighted score result"

[pipe.fom_compute_score]
type        = "PipeLLM"
description = "Compute a weighted score"
output      = "FomWeightedScore"
prompt      = "Compute a weighted score for: {{ item }}"

[pipe.fom_compute_score.inputs]
item = "Text"
"""

CONSUMER_BUNDLE = """\
domain = "fom_consumer"

[concept.FomAnalysisResult]
description = "Analysis result combining scoring"

[pipe.fom_analyze_item]
type = "PipeSequence"
description = "Analyze an item using the scoring dependency"
output = "FomAnalysisResult"
steps = [
  { pipe = "__DEP_ALIAS__->fom_scoring.fom_compute_score" },
  { pipe = "fom_summarize" },
]

[pipe.fom_analyze_item.inputs]
item = "Text"

[pipe.fom_summarize]
type        = "PipeLLM"
description = "Summarize the analysis"
output      = "FomAnalysisResult"
prompt      = "Summarize the analysis for: {{ item }}"

[pipe.fom_summarize.inputs]
item = "Text"
""".replace("__DEP_ALIAS__", DEP_ALIAS)


@pytest.fixture(name="global_methods_dir")
def global_methods_dir_fixture(tmp_path: Path, mocker: MockerFixture) -> Path:
    """Point the global and project methods directories at empty tmp locations."""
    global_dir = tmp_path / "global-methods"
    mocker.patch("pipelex.cli.installed_methods.GLOBAL_METHODS_DIR", global_dir)
    mocker.patch("pipelex.cli.installed_methods.PROJECT_METHODS_DIR", tmp_path / "project-methods")
    # A test serving callers installs into the runtime's own store, under a cache directory of its own.
    mocker.patch.dict(os.environ, {"XDG_CACHE_HOME": str(tmp_path / "cache-home")})
    return global_dir


HELPER_MODULE = """\
def weight() -> float:
    return 1.0
"""

SECOND_DEP_ALIAS = "github.com/pipelex-tests/fom-other-methods/ranking"

TWO_DEPENDENCIES_BUNDLE = CONSUMER_BUNDLE.replace(
    '  { pipe = "fom_summarize" },\n',
    f'  {{ pipe = "{SECOND_DEP_ALIAS}->fom_ranking.fom_rank" }},\n  {{ pipe = "fom_summarize" }},\n',
    1,
)


REPOSITORY_ADDRESS = DEP_ALIAS.rsplit("/", 1)[0]

SCORE_DESCRIPTION = 'description = "A weighted score result"\n'
ANOTHER_FIELD_IN_EACH = SCORE_DESCRIPTION + 'structure = {{ {field} = {{ type = "number", description = "The score" }} }}'
OTHER_HINTS_IN_EACH = SCORE_DESCRIPTION + 'structure = {{ score = {{ type = "number", description = "The score", hints = {{ shown = "{tag}" }} }} }}'

TWO_VERSIONS_BUNDLE = CONSUMER_BUNDLE.replace(
    f'  {{ pipe = "{DEP_ALIAS}->fom_scoring.fom_compute_score" }},\n',
    f'  {{ pipe = "{DEP_ALIAS}@v1.0.0->fom_scoring.fom_compute_score", result = "first" }},\n'
    f'  {{ pipe = "{DEP_ALIAS}@v2.0.0->fom_scoring.fom_compute_score", result = "second" }},\n',
    1,
)


@pytest.fixture(name="serving_callers")
def serving_callers_fixture() -> Generator[None, None, None]:
    """Make this process the API server's for the test: one that runs the methods its callers send it."""
    runtime_hub = get_runtime_hub()
    booted_as = runtime_hub.get_integration_mode()
    runtime_hub.set_integration_mode(integration_mode=IntegrationMode.FASTAPI)
    yield
    runtime_hub.set_integration_mode(integration_mode=booted_as)


def _make_fetched_dep(tmp_path: Path, *, with_python: bool = False) -> FetchedMethodPackage:
    """Build the dependency package on disk and wrap it as a fetch result."""
    package_dir = tmp_path / "fetched-dep"
    package_dir.mkdir(parents=True)
    (package_dir / "METHODS.toml").write_text(DEP_MANIFEST, encoding="utf-8")
    (package_dir / "scoring.mthds").write_text(DEP_BUNDLE, encoding="utf-8")
    if with_python:
        (package_dir / "helpers.py").write_text(HELPER_MODULE, encoding="utf-8")
    return FetchedMethodPackage(
        ref=parse_method_ref(DEP_ALIAS),
        full_address=DEP_ALIAS,
        commit_sha=COMMIT_SHA,
        clone_dir=tmp_path,
        package_dir=package_dir,
        manifest=parse_methods_toml(DEP_MANIFEST),
    )


def _make_fetched_version(package_dir: Path, *, ref: MethodRef, commit_sha: str, bundle: str, name: str = "scoring") -> FetchedMethodPackage:
    """The dependency as a fetch of `ref` gives it, holding `bundle`."""
    package_dir.mkdir()
    manifest = DEP_MANIFEST.replace('name = "scoring"', f'name = "{name}"')
    (package_dir / "METHODS.toml").write_text(manifest, encoding="utf-8")
    (package_dir / "scoring.mthds").write_text(bundle, encoding="utf-8")
    return FetchedMethodPackage(
        ref=ref,
        full_address=f"{REPOSITORY_ADDRESS}/{name}",
        commit_sha=commit_sha,
        clone_dir=package_dir.parent,
        package_dir=package_dir,
        manifest=parse_methods_toml(manifest),
    )


class TestAddressDependencyFetchOnMiss:
    def test_load_fetches_missing_dependency_and_resolution_proceeds(self, global_methods_dir: Path, tmp_path: Path, mocker: MockerFixture) -> None:
        """A missed address dependency is fetched, installed, and loaded — the aliased pipe resolves."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        fetched = _make_fetched_dep(tmp_path)
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", return_value=fetched)

        library_manager = get_library_manager()
        library_id, library = library_manager.open_library()
        try:
            blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=CONSUMER_BUNDLE)
            loaded_pipes = library_manager.load_from_blueprints(library_id=library_id, blueprints=[blueprint])

            assert {pipe.code for pipe in loaded_pipes} == {"fom_analyze_item", "fom_summarize"}
            assert DEP_ALIAS in library.dependency_libraries
            aliased_pipe = library.pipe_library.get_required_pipe(pipe_code=f"{DEP_ALIAS}->fom_scoring.fom_compute_score")
            assert aliased_pipe.code == "fom_compute_score"
            assert fetch_mock.call_count == 1

            installed_dir = global_methods_dir / "scoring"
            assert (installed_dir / "scoring.mthds").is_file()
            assert (installed_dir / PROVENANCE_FILENAME).is_file()
        finally:
            library_manager.teardown(library_id=library_id)

    @pytest.mark.usefixtures("global_methods_dir", "serving_callers")
    @pytest.mark.parametrize(
        ("concept", "addresses", "is_loaded"),
        [
            pytest.param(SCORE_DESCRIPTION, (DEP_ALIAS, DEP_ALIAS), True, id="no structure"),
            pytest.param(
                OTHER_HINTS_IN_EACH,
                (DEP_ALIAS, DEP_ALIAS),
                True,
                id="other hints alone",
            ),
            pytest.param('description = "The score at {tag}"\n', (DEP_ALIAS, DEP_ALIAS), False, id="another description, with no structure"),
            pytest.param(
                'description = "The score at {tag}"\nstructure = {{ score = {{ type = "number", description = "The score" }} }}',
                (DEP_ALIAS, DEP_ALIAS),
                False,
                id="another description, with one structure",
            ),
            pytest.param(
                f'{SCORE_DESCRIPTION}structure = {{{{ score = {{{{ type = "number", description = "Score at {{tag}}" }}}} }}}}',
                (DEP_ALIAS, DEP_ALIAS),
                False,
                id="another field description",
            ),
            pytest.param(ANOTHER_FIELD_IN_EACH, (DEP_ALIAS, REPOSITORY_ADDRESS), False, id="another field, the package's address written two ways"),
            pytest.param(ANOTHER_FIELD_IN_EACH, (REPOSITORY_ADDRESS, REPOSITORY_ADDRESS), False, id="another field, in a package renamed since"),
        ],
    )
    def test_two_tags_of_one_package_load_side_by_side_where_callers_methods_run(
        self, tmp_path: Path, mocker: MockerFixture, concept: str, addresses: tuple[str, str], is_loaded: bool
    ) -> None:
        """A method calling one package at two tags gets each version under its own reference, unless they declare a concept differently."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        commits = {"v1.0.0": "1" * 40, "v2.0.0": "2" * 40}

        def fetch_version(*, ref: MethodRef, **_kwargs: object) -> FetchedMethodPackage:
            assert ref.tag is not None
            bundle = DEP_BUNDLE.replace("Compute a weighted score for", f"Score at {ref.tag}")
            bundle = bundle.replace(SCORE_DESCRIPTION, concept.format(tag=ref.tag, field=f"score_{ref.tag[1]}"))
            name = f"scoring_{ref.tag[1]}" if addresses == (REPOSITORY_ADDRESS, REPOSITORY_ADDRESS) else "scoring"
            return _make_fetched_version(tmp_path / f"fetched-{ref.tag}", ref=ref, commit_sha=commits[ref.tag], bundle=bundle, name=name)

        def find_commit(*, ref: MethodRef, **_kwargs: object) -> str:
            assert ref.tag is not None
            return commits[ref.tag]

        mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", side_effect=fetch_version)
        mocker.patch("pipelex.methods.fetch_on_miss.find_remote_commit_sha", side_effect=find_commit)

        library_manager = get_library_manager()
        library_id, library = library_manager.open_library()
        try:
            second_alias = f"{addresses[1]}@v2.0.0"
            bundle = TWO_VERSIONS_BUNDLE.replace(f"{DEP_ALIAS}@v1.0.0", f"{addresses[0]}@v1.0.0").replace(f"{DEP_ALIAS}@v2.0.0", second_alias)
            blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=bundle)
            if not is_loaded:
                with pytest.raises(LibraryLoadingError, match="with different fields or descriptions") as exc_info:
                    library_manager.load_from_blueprints(library_id=library_id, blueprints=[blueprint])
                items = exc_info.value.pipe_concept_validation_errors or []
                assert [item.missing_pipe_code for item in items] == [f"{second_alias}->fom_scoring.fom_compute_score"]
                assert "'fom_scoring.FomWeightedScore'" in items[0].message
                return
            library_manager.load_from_blueprints(library_id=library_id, blueprints=[blueprint])

            assert set(library.dependency_libraries) == {f"{DEP_ALIAS}@{tag}" for tag in commits}
            for tag in commits:
                pipe = library.pipe_library.get_required_pipe(pipe_code=f"{DEP_ALIAS}@{tag}->fom_scoring.fom_compute_score")
                assert f"Score at {tag}" in str(pipe)
        finally:
            library_manager.teardown(library_id=library_id)

    @pytest.mark.usefixtures("global_methods_dir")
    def test_packages_that_cannot_be_fetched_are_refused_in_the_order_the_bundle_calls_them(self, mocker: MockerFixture) -> None:
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=False)

        library_manager = get_library_manager()
        library_id, _library = library_manager.open_library()
        try:
            unpinned_first = TWO_VERSIONS_BUNDLE.replace(f"{DEP_ALIAS}@v1.0.0", DEP_ALIAS)
            blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=unpinned_first)
            with pytest.raises(LibraryLoadingError) as exc_info:
                library_manager.load_from_blueprints(library_id=library_id, blueprints=[blueprint])
            items = exc_info.value.pipe_concept_validation_errors or []
            assert [item.missing_pipe_code for item in items] == [
                f"{DEP_ALIAS}->fom_scoring.fom_compute_score",
                f"{DEP_ALIAS}@v2.0.0->fom_scoring.fom_compute_score",
            ]
        finally:
            library_manager.teardown(library_id=library_id)

    @pytest.mark.usefixtures("global_methods_dir")
    def test_the_copy_of_a_pinned_reference_answers_an_unpinned_one_before_it(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """A person's store holds one copy of a package: the pinned reference is fetched first, and its copy answers both."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)

        def fetch_version(*, ref: MethodRef, **_kwargs: object) -> FetchedMethodPackage:
            return _make_fetched_version(tmp_path / "fetched", ref=ref, commit_sha=COMMIT_SHA, bundle=DEP_BUNDLE)

        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", side_effect=fetch_version)

        library_manager = get_library_manager()
        library_id, library = library_manager.open_library()
        try:
            unpinned_first = TWO_VERSIONS_BUNDLE.replace(f"{DEP_ALIAS}@v1.0.0", DEP_ALIAS)
            blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=unpinned_first)
            library_manager.load_from_blueprints(library_id=library_id, blueprints=[blueprint])
            assert set(library.dependency_libraries) == {DEP_ALIAS, f"{DEP_ALIAS}@v2.0.0"}
            assert fetch_mock.call_count == 1
        finally:
            library_manager.teardown(library_id=library_id)

    @pytest.mark.usefixtures("global_methods_dir", "serving_callers")
    def test_a_fetched_dependency_shipping_python_is_refused_where_callers_methods_run(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """On the API server with PipeFunc in-process, a fetched package holding Python is refused as a request's Python is."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", return_value=_make_fetched_dep(tmp_path, with_python=True))

        library_manager = get_library_manager()
        library_id, library = library_manager.open_library()
        try:
            blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=CONSUMER_BUNDLE)
            with pytest.raises(MethodFetchedPythonRefusedError) as exc_info:
                library_manager.load_from_blueprints(library_id=library_id, blueprints=[blueprint])
            assert DEP_ALIAS not in library.dependency_libraries
        finally:
            library_manager.teardown(library_id=library_id)

        assert exc_info.value.resolve_error_code() == PipelexErrorCode.DEPLOYMENT_CUSTOM_CODE_REQUIRES_SANDBOX
        assert exc_info.value.problem_params() == {"origin": "package"}
        assert DEP_ALIAS in exc_info.value.message

    @pytest.mark.usefixtures("global_methods_dir", "serving_callers")
    def test_a_fetched_dependency_shipping_python_loads_on_a_sandbox_hosted_server(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """Where PipeFunc runs in a sandbox, the server loads a fetched package holding Python."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        mocker.patch("pipelex.config.is_pipe_func_sandbox_hosted", return_value=True)
        mocker.patch("pipelex.methods.fetch_on_miss.is_pipe_func_sandbox_hosted", return_value=False)
        mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", return_value=_make_fetched_dep(tmp_path, with_python=True))

        library_manager = get_library_manager()
        library_id, library = library_manager.open_library()
        try:
            blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=CONSUMER_BUNDLE)
            library_manager.load_from_blueprints(library_id=library_id, blueprints=[blueprint])
            assert DEP_ALIAS in library.dependency_libraries
        finally:
            library_manager.teardown(library_id=library_id)

    @pytest.mark.usefixtures("global_methods_dir")
    def test_a_fetched_dependency_shipping_python_loads_for_its_own_user(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """A person's own tools load a fetched package holding Python: the refusal is the API server's."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", return_value=_make_fetched_dep(tmp_path, with_python=True))

        library_manager = get_library_manager()
        library_id, library = library_manager.open_library()
        try:
            blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=CONSUMER_BUNDLE)
            library_manager.load_from_blueprints(library_id=library_id, blueprints=[blueprint])
            assert DEP_ALIAS in library.dependency_libraries
        finally:
            library_manager.teardown(library_id=library_id)

    @pytest.mark.usefixtures("global_methods_dir")
    def test_a_load_needing_more_fetches_than_one_load_makes_fetches_none(self, mocker: MockerFixture) -> None:
        """A load that would fetch more packages than one load fetches is refused before any fetch, an item per package."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        mocker.patch("pipelex.libraries.library_manager.MAX_FETCHES_PER_LOAD", 1)
        mocker.patch("pipelex.methods.fetch_on_miss.MAX_FETCHES_PER_LOAD", 1)
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package")

        library_manager = get_library_manager()
        library_id, _library = library_manager.open_library()
        try:
            blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=TWO_DEPENDENCIES_BUNDLE)
            with pytest.raises(LibraryLoadingError) as exc_info:
                library_manager.load_from_blueprints(library_id=library_id, blueprints=[blueprint])
        finally:
            library_manager.teardown(library_id=library_id)

        items = exc_info.value.pipe_concept_validation_errors or []
        assert [item.missing_pipe_code for item in items] == [
            f"{DEP_ALIAS}->fom_scoring.fom_compute_score",
            f"{SECOND_DEP_ALIAS}->fom_ranking.fom_rank",
        ]
        assert all(item.error_type == PipeValidationErrorType.UNRESOLVED_PACKAGE_DEPENDENCY for item in items)
        assert all("more than the 1 one load fetches" in item.message for item in items)
        fetch_mock.assert_not_called()
