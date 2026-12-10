"""The advisory lint of a pipe's own hints (spec: intent-hints.md, "The pipe vocabularies"): an unknown pipe word warns, a
pipe key on a value site and a value key on a pipe apply to nothing and warn, and none of them rejects.
"""

import pytest
from mthds.protocol.intent_hints import TaskWord

from pipelex.core.concepts.concept_blueprint import ConceptBlueprint
from pipelex.core.domains.domain_blueprint import DomainBlueprint
from pipelex.libraries.crate_qualification import qualify_crate
from pipelex.libraries.library_crate import LibraryCrate
from pipelex.mthds_parsing.pipelex_bundle_blueprint import PipeBlueprintUnion
from pipelex.pipe_machinery.pipe_blueprint import InputSlotBlueprint
from pipelex.pipe_operators.llm.pipe_llm_blueprint import PipeLLMBlueprint
from pipelex.pipeline.hint_warnings import build_hint_warnings
from pipelex.pipeline.validation_errors import warning_problem_items
from pipelex.validation_error_types import HintLintErrorType


def _crate(*, concepts: dict[str, ConceptBlueprint | str] | None = None, pipes: dict[str, PipeBlueprintUnion] | None = None) -> LibraryCrate:
    return LibraryCrate(
        concepts=concepts or {},
        pipes=pipes or {},
        domains={"docs": DomainBlueprint(code="docs", description="Docs domain")},
        source_map={},
    )


def _pipe(*, hints: dict[str, str] | None = None, inputs: dict[str, str | InputSlotBlueprint] | None = None) -> PipeLLMBlueprint:
    return PipeLLMBlueprint(type="PipeLLM", description="Summarize the brief", inputs=inputs, output="Text", prompt="Summarize $brief", hints=hints)


class TestPipeHintWarnings:
    def test_known_pipe_words_on_a_pipe_warn_nothing(self):
        pipes: dict[str, PipeBlueprintUnion] = {
            "docs.summarize": _pipe(hints={"stage": "analysis", "task": "summarization", "focus": "key", "stakes": "high"}, inputs={"brief": "Text"})
        }
        assert build_hint_warnings(qualify_crate(_crate(pipes=pipes))) == []

    @pytest.mark.parametrize("task_word", ["consolidation", *TaskWord])
    def test_every_task_word_of_the_standard_warns_nothing(self, task_word: str):
        """Every word of the standard's `task` vocabulary is known, `consolidation` (MTHDS 11.2.0) included."""
        pipes: dict[str, PipeBlueprintUnion] = {"docs.summarize": _pipe(hints={"task": task_word}, inputs={"brief": "Text"})}
        assert build_hint_warnings(qualify_crate(_crate(pipes=pipes))) == []

    @pytest.mark.parametrize(
        ("key", "word", "error_type"),
        [
            ("stage", "wrapping_up", HintLintErrorType.HINT_UNKNOWN_STAGE),
            ("task", "pondering", HintLintErrorType.HINT_UNKNOWN_TASK),
            ("focus", "central", HintLintErrorType.HINT_UNKNOWN_FOCUS),
            ("stakes", "low", HintLintErrorType.HINT_UNKNOWN_STAKES),
        ],
    )
    def test_an_unknown_pipe_word_warns(self, key: str, word: str, error_type: HintLintErrorType):
        pipes: dict[str, PipeBlueprintUnion] = {"docs.summarize": _pipe(hints={key: word}, inputs={"brief": "Text"})}
        warnings = build_hint_warnings(qualify_crate(_crate(pipes=pipes)))
        assert [warning.error_type for warning in warnings] == [error_type]
        assert warnings[0].pipe_code == "summarize"
        assert warnings[0].hint_key == key
        assert word in warnings[0].message

    @pytest.mark.parametrize(
        ("key", "word", "error_type"),
        [
            ("stage", "intake", HintLintErrorType.HINT_INAPPLICABLE_STAGE),
            ("task", "extraction", HintLintErrorType.HINT_INAPPLICABLE_TASK),
            ("focus", "minor", HintLintErrorType.HINT_INAPPLICABLE_FOCUS),
            ("stakes", "high", HintLintErrorType.HINT_INAPPLICABLE_STAKES),
        ],
    )
    def test_a_pipe_key_on_a_concept_applies_to_nothing(self, key: str, word: str, error_type: HintLintErrorType):
        concepts: dict[str, ConceptBlueprint | str] = {"docs.Brief": ConceptBlueprint(description="A brief", refines="Text", hints={key: word})}
        warnings = build_hint_warnings(qualify_crate(_crate(concepts=concepts)))
        assert [warning.error_type for warning in warnings] == [error_type]
        assert "a pipe only" in warnings[0].message

    def test_a_pipe_key_on_an_input_slot_applies_to_nothing(self):
        pipes: dict[str, PipeBlueprintUnion] = {
            "docs.summarize": _pipe(inputs={"brief": InputSlotBlueprint(concept="Text", hints={"stage": "intake"})}),
        }
        warnings = build_hint_warnings(qualify_crate(_crate(pipes=pipes)))
        assert [warning.error_type for warning in warnings] == [HintLintErrorType.HINT_INAPPLICABLE_STAGE]
        assert warnings[0].variable_names == ["brief"]

    @pytest.mark.parametrize(
        ("key", "word", "error_type"),
        [
            ("intent", "prose", HintLintErrorType.HINT_INAPPLICABLE_INTENT),
            ("role", "subject", HintLintErrorType.HINT_INAPPLICABLE_ROLE),
            ("part", "title", HintLintErrorType.HINT_INAPPLICABLE_PART),
        ],
    )
    def test_a_value_key_on_a_pipe_applies_to_nothing(self, key: str, word: str, error_type: HintLintErrorType):
        pipes: dict[str, PipeBlueprintUnion] = {"docs.summarize": _pipe(hints={key: word}, inputs={"brief": "Text"})}
        warnings = build_hint_warnings(qualify_crate(_crate(pipes=pipes)))
        assert [warning.error_type for warning in warnings] == [error_type]

    @pytest.mark.parametrize(
        ("site", "key", "error_type"),
        [
            pytest.param("pipe", "intent", HintLintErrorType.HINT_INAPPLICABLE_INTENT, id="intent-on-a-pipe"),
            pytest.param("pipe", "role", HintLintErrorType.HINT_INAPPLICABLE_ROLE, id="role-on-a-pipe"),
            pytest.param("pipe", "part", HintLintErrorType.HINT_INAPPLICABLE_PART, id="part-on-a-pipe"),
            pytest.param("concept", "stage", HintLintErrorType.HINT_INAPPLICABLE_STAGE, id="stage-on-a-concept"),
            pytest.param("concept", "role", HintLintErrorType.HINT_INAPPLICABLE_ROLE, id="role-on-a-concept"),
            pytest.param("concept", "part", HintLintErrorType.HINT_INAPPLICABLE_PART, id="part-on-a-concept"),
            pytest.param("slot", "part", HintLintErrorType.HINT_INAPPLICABLE_PART, id="part-on-a-slot"),
            pytest.param("slot", "task", HintLintErrorType.HINT_INAPPLICABLE_TASK, id="task-on-a-slot"),
        ],
    )
    def test_a_key_that_never_applies_at_its_site_is_inapplicable_whatever_its_word(self, site: str, key: str, error_type: HintLintErrorType):
        """The site is judged first: an unknown word of a key that applies nowhere at its site is not reported as unknown."""
        hints = {key: "bogus"}
        concepts: dict[str, ConceptBlueprint | str] = {}
        pipes: dict[str, PipeBlueprintUnion] = {}
        match site:
            case "pipe":
                pipes["docs.summarize"] = _pipe(hints=hints, inputs={"brief": "Text"})
            case "concept":
                concepts["docs.Brief"] = ConceptBlueprint(description="A brief", refines="Text", hints=hints)
            case _:
                pipes["docs.summarize"] = _pipe(inputs={"brief": InputSlotBlueprint(concept="Text", hints=hints)})
        warnings = build_hint_warnings(qualify_crate(_crate(concepts=concepts, pipes=pipes)))
        assert [(warning.error_type, warning.hint_key) for warning in warnings] == [(error_type, key)]
        assert "bogus" in warnings[0].message

    def test_an_unknown_word_of_a_key_that_applies_is_unknown(self):
        pipes: dict[str, PipeBlueprintUnion] = {
            "docs.summarize": _pipe(inputs={"brief": InputSlotBlueprint(concept="Text", hints={"role": "bogus"})})
        }
        warnings = build_hint_warnings(qualify_crate(_crate(pipes=pipes)))
        assert [warning.error_type for warning in warnings] == [HintLintErrorType.HINT_UNKNOWN_ROLE]

    def test_an_unknown_key_on_a_pipe_warns_as_unknown(self):
        pipes: dict[str, PipeBlueprintUnion] = {"docs.summarize": _pipe(hints={"mood": "calm"}, inputs={"brief": "Text"})}
        warnings = build_hint_warnings(qualify_crate(_crate(pipes=pipes)))
        assert [warning.error_type for warning in warnings] == [HintLintErrorType.HINT_UNKNOWN_KEY]

    def test_a_pipe_finding_projects_onto_method_hint_invalid_with_its_reason(self):
        pipes: dict[str, PipeBlueprintUnion] = {"docs.summarize": _pipe(hints={"stage": "wrapping_up"}, inputs={"brief": "Text"})}
        items = warning_problem_items(warnings=build_hint_warnings(qualify_crate(_crate(pipes=pipes))))
        dumped = [item.model_dump(mode="json", exclude_none=True) for item in items]
        assert [(item["code"], item["params"], item.get("location")) for item in dumped] == [
            ("method.hint_invalid", {"reason": "unknown_stage", "hint": "stage"}, {"pipe": "summarize"}),
        ]
