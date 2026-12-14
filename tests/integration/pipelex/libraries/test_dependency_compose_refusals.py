"""A dependency package's `PipeCompose` that cannot be used refuses only the consumer that calls it.

The packages are invented and installed under a temporary `.mthds/methods/`, with fetch-on-miss disabled.
"""

from pathlib import Path

import pytest
from pytest_mock import MockerFixture

from pipelex.interpreter_hub import get_library_manager
from pipelex.libraries.exceptions import LibraryLoadingError
from pipelex.validation_error_types import PipeValidationErrorType
from tests.integration.pipelex.libraries.installed_packages import install_package, isolate_installed_methods, refusal_types, write_consumer

_ALIAS = "github.com/invented/boat-yard/slips"

_MANIFEST = """[package]
name        = "slips"
address     = "github.com/invented/boat-yard"
version     = "1.0.0"
description = "Papers of an invented boat yard"

[exports.boat_yard]
pipes = ["greet", "write_slip"]
"""

_DEPENDENCY_BUNDLE = """
domain      = "boat_yard"
description = "Papers of a boat yard"

[concept.HireSlip]
description = "The slip handed over with the boat"

[concept.HireSlip.structure]
skipper = { type = "text", description = "Who is taking the helm", required = true }

[concept.HireFolder]
description = "The folder holding the slip"

[concept.HireFolder.structure]
slip = { type = "concept", concept_ref = "boat_yard.HireSlip", description = "The slip", required = true }

[pipe.greet]
type        = "PipeCompose"
description = "Greets the customer"
inputs      = { skipper = "Text" }
output      = "Text"
template    = "Welcome aboard, $skipper"

[pipe.write_slip]
type        = "PipeCompose"
description = "Writes the slip"
"""

_CONSTRUCT = """
inputs = { skipper = "Text?" }
output = "HireSlip"

[pipe.write_slip.construct]
skipper = { from = "skipper" }
"""

_NESTED_CONSTRUCT = """
inputs = { skipper = "Text?" }
output = "HireFolder"

[pipe.write_slip.construct]
slip = { skipper = { from = "skipper" } }
"""

_TEMPLATE = """
inputs   = { skipper = "Text" }
output   = "HireSlip"
template = "Skipper: $skipper"
"""


def _consumer_bundle(*, pipe_code: str, skipper_concept: str) -> str:
    return f"""
domain      = "harbour_desk"
description = "The harbour desk, which uses the boat yard's papers"
main_pipe   = "serve"

[pipe.serve]
type        = "PipeSequence"
description = "Serves a customer"
inputs      = {{ skipper = "{skipper_concept}" }}
output      = "Anything"
steps       = [{{ pipe = "{_ALIAS}->boat_yard.{pipe_code}", result = "served" }}]
"""


class TestDependencyComposeRefusals:
    def _load_consumer(self, *, mocker: MockerFixture, root: Path, broken_pipe: str, consumer_bundle: str) -> set[str]:
        """Load a consumer of the package, returning the keys of the pipes its library holds."""
        isolate_installed_methods(mocker=mocker, root=root)
        install_package(root=root, method_name="slips", manifest=_MANIFEST, bundles={"boat_yard.mthds": _DEPENDENCY_BUNDLE + broken_pipe})
        consumer_files = write_consumer(root=root, bundles={"consumer.mthds": consumer_bundle})
        library_manager = get_library_manager()
        library_id, library = library_manager.open_library()
        try:
            library_manager.load_libraries(library_id=library_id, library_file_paths=consumer_files)
            return set(library.pipe_library.get_pipes_dict())
        finally:
            library_manager.teardown(library_id=library_id)

    @pytest.mark.parametrize(
        ("topic", "broken_pipe"),
        [("construct", _CONSTRUCT), ("nested_construct", _NESTED_CONSTRUCT), ("template_output", _TEMPLATE)],
    )
    def test_a_consumer_that_never_calls_the_broken_pipe_loads(self, topic: str, broken_pipe: str, tmp_path: Path, mocker: MockerFixture):
        loaded_pipes = self._load_consumer(
            mocker=mocker,
            root=tmp_path,
            broken_pipe=broken_pipe,
            consumer_bundle=_consumer_bundle(pipe_code="greet", skipper_concept="Text"),
        )

        assert f"{_ALIAS}->boat_yard.greet" in loaded_pipes, topic
        assert f"{_ALIAS}->boat_yard.write_slip" not in loaded_pipes, topic

    @pytest.mark.parametrize(
        ("topic", "broken_pipe", "skipper_concept", "reason"),
        [
            ("construct", _CONSTRUCT, "Text?", "the field 'skipper' of the output"),
            ("nested_construct", _NESTED_CONSTRUCT, "Text?", "the field 'slip.skipper' of the output"),
            ("template_output", _TEMPLATE, "Text", "must be strictly compatible with the Text or Html concept"),
        ],
    )
    def test_a_consumer_that_calls_the_broken_pipe_is_refused_naming_why(
        self, topic: str, broken_pipe: str, skipper_concept: str, reason: str, tmp_path: Path, mocker: MockerFixture
    ):
        with pytest.raises(LibraryLoadingError) as exc_info:
            self._load_consumer(
                mocker=mocker,
                root=tmp_path,
                broken_pipe=broken_pipe,
                consumer_bundle=_consumer_bundle(pipe_code="write_slip", skipper_concept=skipper_concept),
            )

        assert refusal_types(exc_info.value) == [PipeValidationErrorType.UNRESOLVED_PIPE_DEPENDENCY], topic
        assert "could not build" in str(exc_info.value), topic
        assert reason in str(exc_info.value), topic
