from collections.abc import Generator
from pathlib import Path

import pytest
from mthds.method_tree.digest import digest_of_contents
from mthds.method_tree.models import MethodTree

from pipelex.base_exceptions import PipelexUnexpectedError
from pipelex.errors.problem import ProblemView
from pipelex.libraries.written_trees import WRITTEN_METHOD_TREES, write_method_tree
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.validate_bundle import validate_bundle
from pipelex.pipeline.validate_in_process import validate_bundles_in_process

_GREET_MTHDS = b"""\
domain = "greeting"
main_pipe = "greet"

[pipe.greet]
type = "PipeCompose"
description = "Greet"
inputs = { text = "Text" }
output = "Text"
template = "Hello $text"
"""

_SECOND_GREET_MTHDS = _GREET_MTHDS.replace(b'domain = "greeting"', b'domain = "greeting_too"')

_LIBRARY_MTHDS = """\
domain = "shouting"

[pipe.shout]
type = "PipeCompose"
description = "Shout"
inputs = { text = "Text" }
output = "Text"
template = "HEY $text"
"""

_BROKEN_PYTHON = b"def ok():\n    return 1\n\n\ndef oops(:\n    pass\n"

_MANIFEST_DECLARING_CATEGORIES = b"""\
[package]
address = "github.com/pipelex-tests/greeting"
version = "1.0.0"
description = "A method a catalog offers under its categories"
main_pipe = "greet"
categories = ["human-resources", "general"]

[exports.greeting]
pipes = ["greet"]
"""


_PRESENTING_MANIFEST = """\
[package]
address = "github.com/pipelex-tests/greeting"
version = "1.0.0"
description = "A method wording its result and offering examples"
main_pipe = "greet"
result_line = "{result_line}"
examples = [{examples}]

[exports.greeting]
pipes = ["greet"]
"""
_GOOD_EXAMPLE = b'{"text": {"concept": "native.Text", "content": {"text": "Ada"}}}'
_STRAY_EXAMPLE = b'{"name": {"concept": "native.Text", "content": {"text": "Ada"}}}'


@pytest.fixture(name="held_tree")
def held_tree_fixture(tmp_path: Path) -> Generator[Path, None, None]:
    """The default tree, written and held as a host holds a request's tree, its directory yielded."""
    contents = {"greet.mthds": _GREET_MTHDS, "notes/readme.txt": b"notes"}
    written = write_method_tree(contents=contents, destination=tmp_path / "tree", expected_digest=digest_of_contents(contents))
    with WRITTEN_METHOD_TREES.holding(tree=written):
        yield tmp_path / "tree"


def _written(*, tmp_path: Path, contents: dict[str, bytes]) -> tuple[MethodTree, Path]:
    """A tree written out as a host writes a request's tree, and the directory it was written as."""
    destination = tmp_path / "tree"
    return write_method_tree(contents=contents, destination=destination, expected_digest=digest_of_contents(contents)), destination


@pytest.mark.asyncio(loop_scope="class")
class TestValidateMethodDir:
    async def test_a_held_tree_validates_whole_its_bundles_named_by_tree_path(self, held_tree: Path) -> None:
        result = await validate_bundle(method_dir=held_tree)

        assert [blueprint.source for blueprint in result.blueprints] == ["greet.mthds"]
        assert [pipe.code for pipe in result.pipes] == ["greet"]

    async def test_every_python_file_of_the_tree_is_read_for_its_syntax(self, tmp_path: Path) -> None:
        """No step names the module, yet the tree's validation refuses it, by tree path and line, before anything loads."""
        tree, method_dir = _written(tmp_path=tmp_path, contents={"greet.mthds": _GREET_MTHDS, "helpers/broken.py": _BROKEN_PYTHON})
        with WRITTEN_METHOD_TREES.holding(tree=tree), pytest.raises(ValidateBundleError) as exc_info:
            await validate_bundle(method_dir=method_dir)

        (item,) = exc_info.value.pipelex_bundle_blueprint_validation_errors or []
        assert item.source == "helpers/broken.py"
        assert item.line == 5
        assert str(tmp_path) not in exc_info.value.message

    async def test_a_python_file_that_is_not_utf8_is_refused_by_tree_path(self, tmp_path: Path) -> None:
        tree, method_dir = _written(tmp_path=tmp_path, contents={"greet.mthds": _GREET_MTHDS, "helpers/latin.py": b"NAME = '\xe9'\n"})
        with WRITTEN_METHOD_TREES.holding(tree=tree), pytest.raises(ValidateBundleError) as exc_info:
            await validate_bundle(method_dir=method_dir)

        (item,) = exc_info.value.pipelex_bundle_blueprint_validation_errors or []
        assert item.source == "helpers/latin.py"
        assert "not UTF-8" in item.message

    async def test_the_graph_is_the_trees_entry_pipe(self, held_tree: Path) -> None:
        report = await validate_bundles_in_process(method_dir=held_tree, library_dirs_are_callers=True)

        assert report.graph_spec is not None
        assert report.graph_spec.pipeline_ref.domain == "greeting"
        assert report.graph_spec.pipeline_ref.main_pipe == "greet"

    async def test_a_tree_whose_manifest_declares_categories_validates_from_its_entry_pipe(self, tmp_path: Path) -> None:
        """The load and the entry rule both read the manifest, and neither stops at the categories a catalog offers it under."""
        tree, method_dir = _written(tmp_path=tmp_path, contents={"METHODS.toml": _MANIFEST_DECLARING_CATEGORIES, "greet.mthds": _GREET_MTHDS})
        with WRITTEN_METHOD_TREES.holding(tree=tree):
            report = await validate_bundles_in_process(method_dir=method_dir, library_dirs_are_callers=True)

        assert report.graph_spec is not None
        assert report.graph_spec.pipeline_ref.domain == "greeting"
        assert report.graph_spec.pipeline_ref.main_pipe == "greet"

    async def test_a_tree_with_no_entry_pipe_validates_without_a_graph(self, tmp_path: Path) -> None:
        """Two bundles declaring a main_pipe and no manifest leave a run naming no pipe nothing to start at, so nothing is drawn."""
        tree, method_dir = _written(tmp_path=tmp_path, contents={"a.mthds": _GREET_MTHDS, "b.mthds": _SECOND_GREET_MTHDS})
        with WRITTEN_METHOD_TREES.holding(tree=tree):
            report = await validate_bundles_in_process(method_dir=method_dir, library_dirs_are_callers=True)

        assert report.graph_spec is None

    async def test_the_callers_library_loads_beside_the_folder_while_only_the_folders_pipes_are_judged(self, tmp_path: Path) -> None:
        """A command run over the caller's own disk: the ``-L`` directories load with the method, but are not the method."""
        method_dir = tmp_path / "method"
        method_dir.mkdir()
        (method_dir / "greet.mthds").write_bytes(_GREET_MTHDS)
        library_dir = tmp_path / "library"
        library_dir.mkdir()
        (library_dir / "shout.mthds").write_text(_LIBRARY_MTHDS, encoding="utf-8")

        result = await validate_bundle(method_dir=method_dir, library_dirs=[method_dir, library_dir], library_dirs_are_callers=True)

        assert [pipe.code for pipe in result.pipes] == ["greet"]
        assert [Path(blueprint.source or "") for blueprint in result.blueprints] == [method_dir / "greet.mthds"]

    @pytest.mark.parametrize("with_library_dir", [False, True], ids=["alone", "beside_a_library_dir"])
    async def test_a_nested_packages_pipes_load_but_are_never_judged_whatever_loads_beside_the_method(
        self, tmp_path: Path, with_library_dir: bool
    ) -> None:
        """One rule for which pipes are judged: the tree's own, whether or not ``-L`` directories load beside it."""
        method_dir = tmp_path / "method"
        nested_dir = method_dir / "vendored"
        nested_dir.mkdir(parents=True)
        (method_dir / "greet.mthds").write_bytes(_GREET_MTHDS)
        (nested_dir / "METHODS.toml").write_text(
            '[package]\naddress = "github.com/pipelex-tests/vendored"\nversion = "1.0.0"\ndescription = "A package nested in the method"\n',
            encoding="utf-8",
        )
        (nested_dir / "shout.mthds").write_text(_LIBRARY_MTHDS, encoding="utf-8")
        library_dirs: list[Path] | None = None
        if with_library_dir:
            library_dir = tmp_path / "library"
            library_dir.mkdir()
            (library_dir / "whisper.mthds").write_text(_LIBRARY_MTHDS.replace('domain = "shouting"', 'domain = "whispering"'), encoding="utf-8")
            library_dirs = [method_dir, library_dir]

        result = await validate_bundle(method_dir=method_dir, library_dirs=library_dirs, library_dirs_are_callers=with_library_dir)

        assert [pipe.code for pipe in result.pipes] == ["greet"]
        assert [Path(blueprint.source or "") for blueprint in result.blueprints] == [method_dir / "greet.mthds"]

    async def test_a_hosts_library_never_loads_beside_a_method(self, tmp_path: Path) -> None:
        library_dir = tmp_path / "library"
        library_dir.mkdir()

        with pytest.raises(PipelexUnexpectedError, match="only the caller's own directories load beside method_dir"):
            await validate_bundle(method_dir=tmp_path, library_dirs=[library_dir])

    @pytest.mark.parametrize(
        ("result_line", "examples", "files", "expected"),
        [
            ("{{ output.text }}", '"examples/ada.json"', {"examples/ada.json": _GOOD_EXAMPLE}, None),
            (
                "{{ text }}",
                "",
                {},
                ("method.package_invalid", {"reason": "result_line_invalid"}),
            ),
            (
                "{{ output.text }}",
                '"examples/missing.json"',
                {},
                ("method.resource_missing", {"file": "examples/missing.json", "reason": "not_in_tree"}),
            ),
            (
                "{{ output.text }}",
                '"examples/stray.json"',
                {"examples/stray.json": _STRAY_EXAMPLE},
                ("method.package_invalid", {"reason": "example_invalid", "path": "examples/stray.json"}),
            ),
            (
                " ",
                "",
                {},
                ("method.package_invalid", {"reason": "result_line_invalid", "path": "METHODS.toml"}),
            ),
        ],
        ids=["accepted", "line_reads_an_input", "example_not_in_tree", "example_names_no_input", "empty_line"],
    )
    async def test_the_manifest_presentation_keys_are_judged_against_the_method(
        self, tmp_path: Path, result_line: str, examples: str, files: dict[str, bytes], expected: tuple[str, dict[str, str]] | None
    ) -> None:
        """A result line reading anything but `output`, an example naming no file of the tree, or one filling no input of
        the main pipe, refuses the method under the code and reason the manifest format names.
        """
        manifest = _PRESENTING_MANIFEST.format(result_line=result_line, examples=examples).encode("utf-8")
        tree, method_dir = _written(tmp_path=tmp_path, contents={"METHODS.toml": manifest, "greet.mthds": _GREET_MTHDS, **files})
        with WRITTEN_METHOD_TREES.holding(tree=tree):
            if expected is None:
                result = await validate_bundle(method_dir=method_dir)
                assert [pipe.code for pipe in result.pipes] == ["greet"]
                return
            with pytest.raises(ValidateBundleError) as exc_info:
                await validate_bundle(method_dir=method_dir)
        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert [(item.code, item.params.as_wire() if item.params is not None else None) for item in problem.errors or []] == [expected]

    async def test_the_examples_are_judged_against_the_pipe_the_manifest_exports(self, tmp_path: Path) -> None:
        """A pipe of the main pipe's code in a domain the manifest does not export it from neither hides the fault nor is judged for it."""
        manifest = _PRESENTING_MANIFEST.format(result_line="{{ output.text }}", examples='"examples/stray.json"').encode("utf-8")
        contents = {
            "METHODS.toml": manifest,
            "greet.mthds": _GREET_MTHDS,
            "greet_too.mthds": _SECOND_GREET_MTHDS,
            "examples/stray.json": _STRAY_EXAMPLE,
        }
        tree, method_dir = _written(tmp_path=tmp_path, contents=contents)
        with WRITTEN_METHOD_TREES.holding(tree=tree), pytest.raises(ValidateBundleError) as exc_info:
            await validate_bundle(method_dir=method_dir)
        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert [(item.code, item.params.as_wire() if item.params is not None else None) for item in problem.errors or []] == [
            ("method.package_invalid", {"reason": "example_invalid", "path": "examples/stray.json"})
        ]
