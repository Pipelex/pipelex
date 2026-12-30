from collections.abc import Iterator

import pytest
from kajson import kajson
from kajson.class_registry import ClassRegistry
from kajson.kajson_manager import KajsonManager
from pydantic import ValidationError
from pytest_mock import MockerFixture

from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint
from pipelex.interpreter_hub import clear_current_library, get_library_manager, set_current_library
from pipelex.language import contract_facts
from pipelex.libraries.library_crate import LibraryCrate
from pipelex.libraries.library_crate_factory import LibraryCrateFactory
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.tools.jinja2.jinja2_parsing import trusting_authored_templates

# Every place where a method states a value beside a `pattern`: a field's examples and its default, a field typed by a
# concept, and an input slot. The options of a field and its list are beside them.
MTHDS = """\
domain = "trusted_examples"
description = "A crate whose examples a trusted load does not judge again"
main_pipe = "read"

[concept.Label]
description = "A label"
refines = "Text"

[concept.Order]
description = "An order"

[concept.Order.structure]
reference = { type = "text", description = "The reference", pattern = "^[A-Z]{2}-[0-9]+$", examples = ["AB-1", "CD-22"] }
currency = { type = "text", description = "The currency", pattern = "^[A-Z]{3}$", default_value = "EUR" }
status = { description = "The status", choices = ["open", "closed"], default_value = "open" }
lines = { type = "list", item_type = "text", description = "The lines" }
label = { type = "concept", concept_ref = "Label", description = "The label", pattern = "^[a-z]+$", examples = ["blue"] }

[pipe.read]
type = "PipeCompose"
description = "Read an order"
output = "Text"
template = "$order.reference $note"

[pipe.read.inputs]
order = "Order"
note = { concept = "Text", pattern = "^[a-z ]+$", examples = ["a note"] }
"""
LIBRARY_ID = "trusted-examples"


@pytest.fixture
def crate_library() -> Iterator[str]:
    """A fresh library with its own class registry, as a worker opens one for a run."""
    library_manager = get_library_manager()
    library = library_manager.open_fresh_library(library_id=LIBRARY_ID)
    class_registry = ClassRegistry()
    class_registry.register_classes_dict(KajsonManager.get_class_registry().get_classes_dict())
    library.set_class_registry(class_registry)
    set_current_library(library_id=LIBRARY_ID)
    yield LIBRARY_ID
    clear_current_library()
    library_manager.teardown(library_id=LIBRARY_ID)


def _make_crate() -> LibraryCrate:
    return LibraryCrateFactory.make_from_blueprints(blueprints=[MthdsParser.make_pipelex_bundle_blueprint(mthds_content=MTHDS)])


class TestTrustedCrateExampleJudgments:
    def test_a_trusted_decode_and_load_search_no_example(self, mocker: MockerFixture, crate_library: str) -> None:
        crate_json = kajson.dumps(_make_crate())
        search_spy = mocker.spy(contract_facts, "search_pattern")

        with trusting_authored_templates():
            crate = kajson.loads(crate_json)
        assert isinstance(crate, LibraryCrate)
        get_library_manager().load_from_crate(library_id=crate_library, crate=crate, is_crate_prevalidated=True)

        assert search_spy.call_count == 0

    def test_a_trusted_decode_builds_the_same_crate(self) -> None:
        crate_json = kajson.dumps(_make_crate())

        with trusting_authored_templates():
            trusted_crate = kajson.loads(crate_json)

        assert trusted_crate == kajson.loads(crate_json)

    def test_an_untrusted_decode_and_load_judge_every_example(self, mocker: MockerFixture, crate_library: str) -> None:
        crate_json = kajson.dumps(_make_crate())
        search_spy = mocker.spy(contract_facts, "search_pattern")

        crate = kajson.loads(crate_json)
        get_library_manager().load_from_crate(library_id=crate_library, crate=crate)

        searched = {call.kwargs["text"] for call in search_spy.call_args_list}
        assert searched == {"AB-1", "CD-22", "EUR", "blue", "a note"}

    def test_only_a_trusted_build_takes_an_example_that_breaks_its_pattern(self) -> None:
        field = {"type": "text", "description": "The reference", "pattern": "^[0-9]+$", "examples": ["AB"]}

        with pytest.raises(ValidationError, match="does not match the pattern"):
            ConceptStructureBlueprint.model_validate(field)
        with trusting_authored_templates():
            assert ConceptStructureBlueprint.model_validate(field).examples == ["AB"]
        with pytest.raises(ValidationError, match="does not match the pattern"):
            ConceptStructureBlueprint.model_validate(field)

    def test_a_trusted_build_still_refuses_facts_that_contradict_each_other(self) -> None:
        field = {"type": "text", "description": "The reference", "min_length": 5, "max_length": 2}

        with trusting_authored_templates(), pytest.raises(ValidationError, match="min_length"):
            ConceptStructureBlueprint.model_validate(field)
