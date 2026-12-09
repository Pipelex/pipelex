from pathlib import Path
from typing import Any

import pytest
from pytest_mock import MockerFixture

from pipelex.interpreter_hub import get_library_manager
from tests.integration.pipelex.libraries.installed_packages import install_package, isolate_installed_methods, write_consumer

_ALIAS = "github.com/invented/meaning-lib/meaning"
_MANIFEST = """[package]
name        = "meaning"
address     = "github.com/invented/meaning-lib"
version     = "1.0.0"
description = "An invented package stating units, hints and a structure"

[exports.meaning_dep]
pipes = ["entry"]
"""
_DEPENDENCY = """domain      = "meaning_dep"
description = "The dependency's concepts"

[concept.Amount]
description = "An amount"
refines = "Number"
unit = "EUR"

[concept.Price]
description = "A price, in its base's unit"
refines = "Amount"

[concept.Fee]
description = "A fee"
refines = "Number"
unit = "CHF"

[concept.Quote]
description = "A quote"

[concept.Quote.structure]
amount = { type = "concept", concept_ref = "Price", description = "The quoted price" }
note = { type = "text", description = "A note", hints = { part = "evidence" } }

[pipe.entry]
type        = "PipeLLM"
description = "The package's entry"
inputs      = { data = "Text" }
output      = "Text"
prompt      = "Read: $data"
"""
_CONSUMER = f"""domain      = "meaning_consumer"
description = "A consumer naming the dependency's concepts"

[concept.Verdict]
description = "A verdict"

[concept.Verdict.structure]
total = {{ type = "concept", concept_ref = "{_ALIAS}->meaning_dep.Price", description = "The total" }}
direct = {{ type = "concept", concept_ref = "{_ALIAS}->meaning_dep.Amount", description = "A direct amount" }}

[concept.LocalPrice]
description = "A price refining the dependency's"
refines = "{_ALIAS}->meaning_dep.Price"

[concept.LocalQuote]
description = "A quote refining the dependency's structured one"
refines = "{_ALIAS}->meaning_dep.Quote"

[pipe.go]
type        = "PipeSequence"
description = "Call the package"
inputs      = {{ data = "Text" }}
output      = "Text"
steps       = [{{ pipe = "{_ALIAS}->meaning_dep.entry", result = "out" }}]
"""
_CONSUMER_SAME_DOMAIN = f"""domain = "meaning_dep"
description = "The consumer's own concepts in the dependency's domain name"

[concept.Amount]
description = "The consumer's own amount"
refines = "Number"
unit = "USD"

[concept.Fee]
description = "The consumer's fee, refining the dependency's fee of the same name"
refines = "{_ALIAS}->meaning_dep.Fee"
"""

_EXPECTED_CONSUMER_FACTS: dict[str, Any] = {
    "meaning_consumer.Verdict": {"fields": {"total": {"unit": "EUR"}, "direct": {"unit": "EUR"}}},
    "meaning_consumer.LocalPrice": {"unit": "EUR"},
    "meaning_consumer.LocalQuote": {"fields": {"amount": {"unit": "EUR"}, "note": {"hints": {"part": "evidence"}}}},
}


def _meaning_facts_by_key(*, tmp_path: Path, mocker: MockerFixture, bundles: dict[str, str]) -> dict[str, Any]:
    """The registry members of every concept the consumer's library holds outside the natives, by library key."""
    isolate_installed_methods(mocker=mocker, root=tmp_path)
    install_package(root=tmp_path, method_name="meaning", manifest=_MANIFEST, bundles={"meaning_dep.mthds": _DEPENDENCY})
    files = write_consumer(root=tmp_path, bundles=bundles)
    manager = get_library_manager()
    library_id, library = manager.open_library()
    try:
        manager.load_libraries(library_id=library_id, library_file_paths=files)
        return {
            key: concept.meaning_facts.registry_members() if concept.meaning_facts is not None else None
            for key, concept in library.concept_library.root.items()
            if "meaning" in key
        }
    finally:
        manager.teardown(library_id=library_id)


@pytest.mark.asyncio(loop_scope="class")
class TestMeaningFactsAcrossPackages:
    @pytest.mark.parametrize("declares_the_same_domain", [False, True], ids=["consumer_alone", "consumer_shares_the_domain_name"])
    async def test_a_dependency_concept_keeps_the_facts_of_its_own_package(
        self, tmp_path: Path, mocker: MockerFixture, declares_the_same_domain: bool
    ) -> None:
        """A unit inherited from, or held by, a dependency's concept, and fields inherited from its structure, are the package's own.

        The consumer declaring a `meaning_dep.Amount` of its own, in USD, changes nothing the dependency's concepts state,
        and its `meaning_dep.Fee` refining the dependency's `meaning_dep.Fee` inherits the package's CHF rather than reading
        as a cycle.
        """
        bundles = {"consumer.mthds": _CONSUMER}
        if declares_the_same_domain:
            bundles["consumer_same_domain.mthds"] = _CONSUMER_SAME_DOMAIN
        facts_by_key = _meaning_facts_by_key(tmp_path=tmp_path, mocker=mocker, bundles=bundles)

        for concept_key, expected_facts in _EXPECTED_CONSUMER_FACTS.items():
            assert facts_by_key[concept_key] == expected_facts, concept_key
        assert facts_by_key[f"{_ALIAS}->meaning_dep.Price"] == {"unit": "EUR"}
        assert facts_by_key[f"{_ALIAS}->meaning_dep.Quote"] == _EXPECTED_CONSUMER_FACTS["meaning_consumer.LocalQuote"]
        if declares_the_same_domain:
            assert facts_by_key["meaning_dep.Amount"] == {"unit": "USD"}
            assert facts_by_key["meaning_dep.Fee"] == {"unit": "CHF"}
