"""The advisory intent-hints lint (spec: intent-hints.md SHOULD-warn rules): each finding fires
with site attribution, warns without rejecting, and leaves the warned content in the crate.
"""

import pytest

from pipelex.base_exceptions import ValidationErrorCategory
from pipelex.core.concepts.concept_blueprint import ConceptBlueprint
from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint, ConceptStructureBlueprintFieldType
from pipelex.core.domains.domain_blueprint import DomainBlueprint
from pipelex.libraries.crate_qualification import qualify_crate
from pipelex.libraries.library_crate import LibraryCrate
from pipelex.mthds_parsing.pipelex_bundle_blueprint import PipeBlueprintUnion
from pipelex.pipe_machinery.pipe_blueprint import InputSlotBlueprint
from pipelex.pipe_operators.llm.pipe_llm_blueprint import PipeLLMBlueprint
from pipelex.pipeline.hint_warnings import MAX_AUTHORED_TOKEN_LENGTH, MAX_DECLARED_NAME_LENGTH, MAX_HINT_FINDINGS_PER_SITE, build_hint_warnings
from pipelex.pipeline.validation_errors import warning_problem_items
from pipelex.validation_error_types import HintLintErrorType


def _lint(crate: LibraryCrate):
    return build_hint_warnings(qualify_crate(crate))


def _crate(concepts: dict[str, ConceptBlueprint | str], pipes: dict[str, PipeBlueprintUnion] | None = None) -> LibraryCrate:
    return LibraryCrate(
        concepts=concepts,
        pipes=pipes or {},
        domains={"docs": DomainBlueprint(code="docs", description="Docs domain")},
        source_map={},
    )


class TestHintLintFindings:
    def test_unknown_hint_key_warns_with_concept_attribution(self):
        warnings = _lint(_crate({"docs.Essay": ConceptBlueprint(description="an essay", hints={"emphasis": "strong"})}))
        assert len(warnings) == 1
        warning = warnings[0]
        assert warning.error_type == HintLintErrorType.HINT_UNKNOWN_KEY
        assert warning.category == ValidationErrorCategory.BLUEPRINT_VALIDATION
        assert warning.concept_code == "Essay"
        assert warning.domain_code == "docs"
        assert "emphasis" in warning.message
        # The key the finding is about, which its problem item names as `method.hint_invalid`'s `hint`.
        assert warning.hint_key == "emphasis"

    def test_unknown_intent_word_warns(self):
        warnings = _lint(_crate({"docs.Essay": ConceptBlueprint(description="an essay", hints={"intent": "poetry"})}))
        assert len(warnings) == 1
        assert warnings[0].error_type == HintLintErrorType.HINT_UNKNOWN_INTENT
        assert "poetry" in warnings[0].message
        # An intent finding is about the `intent` key, whatever word it holds.
        assert warnings[0].hint_key == "intent"

    def test_choice_field_is_not_a_text_site(self):
        """Choices dominate the declared type (the deriver emits an enum), so a text intent on a
        typed-choice field is inapplicable and must warn.
        """
        warnings = _lint(
            _crate(
                {
                    "docs.Card": ConceptBlueprint(
                        description="a card",
                        structure={
                            "mood": ConceptStructureBlueprint(
                                description="the mood",
                                type=ConceptStructureBlueprintFieldType.TEXT,
                                choices=["calm", "wild"],
                                hints={"intent": "prose"},
                            )
                        },
                    )
                }
            )
        )
        assert len(warnings) == 1
        assert warnings[0].error_type == HintLintErrorType.HINT_INAPPLICABLE_INTENT

    @pytest.mark.parametrize(
        ("structure", "intent", "expected_error_types"),
        [
            # A `structure = "TextContent"` concept IS the native Text payload: the deriver honors a `prose`/`label`
            # hint there, so the lint must not call it inapplicable.
            pytest.param("TextContent", "prose", [], id="native_text_takes_text_intents"),
            pytest.param("NumberContent", "rating", [], id="native_number_takes_number_intents"),
            # A registered non-native class is an object payload: intent words do not apply.
            pytest.param("SomeProjectClass", "prose", [HintLintErrorType.HINT_INAPPLICABLE_INTENT], id="project_class_is_not_a_hint_site"),
        ],
    )
    def test_class_backed_concept_takes_the_intents_of_its_native(
        self, structure: str, intent: str, expected_error_types: list[HintLintErrorType]
    ) -> None:
        warnings = _lint(_crate({"docs.Backed": ConceptBlueprint(description="class backed", structure=structure, hints={"intent": intent})}))
        assert [warning.error_type for warning in warnings] == expected_error_types

    def test_inapplicable_intent_warns_on_structured_concept(self):
        # A structured concept is neither text- nor number-valued: `prose` does not apply there.
        warnings = _lint(
            _crate(
                {
                    "docs.Card": ConceptBlueprint(
                        description="a card",
                        structure={"title": ConceptStructureBlueprint(description="the title", type=ConceptStructureBlueprintFieldType.TEXT)},
                        hints={"intent": "prose"},
                    )
                }
            )
        )
        assert len(warnings) == 1
        assert warnings[0].error_type == HintLintErrorType.HINT_INAPPLICABLE_INTENT

    def test_inapplicable_intent_warns_on_number_field_with_text_word(self):
        warnings = _lint(
            _crate(
                {
                    "docs.Review": ConceptBlueprint(
                        description="a review",
                        structure={
                            "stars": ConceptStructureBlueprint(
                                description="the stars", type=ConceptStructureBlueprintFieldType.INTEGER, hints={"intent": "prose"}
                            )
                        },
                    )
                }
            )
        )
        assert len(warnings) == 1
        warning = warnings[0]
        assert warning.error_type == HintLintErrorType.HINT_INAPPLICABLE_INTENT
        assert warning.concept_code == "Review"
        assert warning.field_name == "stars"

    def test_inapplicable_intent_warns_on_slot_with_attribution(self):
        warnings = _lint(
            _crate(
                {"docs.Amount": ConceptBlueprint(description="an amount", refines="Number")},
                {
                    "docs.write": PipeLLMBlueprint(
                        description="write",
                        inputs={"amount": InputSlotBlueprint(concept="Amount", hints={"intent": "label"})},
                        output="Text",
                        prompt="Use $amount",
                    )
                },
            )
        )
        assert len(warnings) == 1
        warning = warnings[0]
        assert warning.error_type == HintLintErrorType.HINT_INAPPLICABLE_INTENT
        assert warning.pipe_code == "write"
        assert warning.variable_names == ["amount"]

    def test_webpage_intent_warns_on_image_and_text_slots(self):
        """`webpage` applies to a document-valued site only (standard 11.1.0)."""
        warnings = _lint(
            _crate(
                {},
                {
                    "docs.read": PipeLLMBlueprint(
                        description="read",
                        inputs={
                            "picture": InputSlotBlueprint(concept="Image", hints={"intent": "webpage"}),
                            "address": InputSlotBlueprint(concept="Text", hints={"intent": "webpage"}),
                        },
                        output="Text",
                        prompt="Use $address and $picture",
                    )
                },
            )
        )
        assert [warning.error_type for warning in warnings] == [HintLintErrorType.HINT_INAPPLICABLE_INTENT] * 2
        assert sorted(name for warning in warnings for name in warning.variable_names or []) == ["address", "picture"]
        for warning in warnings:
            assert "document-valued" in warning.message
            assert warning.hint_key == "intent"

    # Payload bounds. Authored hint content is interpolated raw into `message`, and one finding
    # fires per unknown key — so a site naming many keys, or one very long value, could inflate
    # the warning payload of a channel an author invokes casually. Both are bounded.
    def test_undefined_keys_beyond_the_cap_collapse_into_one_tail(self):
        hints = {f"key_{index:02d}": "value" for index in range(MAX_HINT_FINDINGS_PER_SITE + 4)}
        warnings = _lint(_crate({"docs.Essay": ConceptBlueprint(description="an essay", hints=hints)}))

        assert len(warnings) == MAX_HINT_FINDINGS_PER_SITE + 1
        assert all(warning.error_type == HintLintErrorType.HINT_UNKNOWN_KEY for warning in warnings)
        assert warnings[-1].message.startswith("...and 4 more hint key(s) on concept 'docs.Essay'")
        # The tail stands for every key past the cap and names the first of them.
        assert warnings[-1].hint_key == f"key_{MAX_HINT_FINDINGS_PER_SITE:02d}"

    def test_exactly_the_cap_reports_every_key_with_no_tail(self):
        hints = {f"key_{index:02d}": "value" for index in range(MAX_HINT_FINDINGS_PER_SITE)}
        warnings = _lint(_crate({"docs.Essay": ConceptBlueprint(description="an essay", hints=hints)}))

        assert len(warnings) == MAX_HINT_FINDINGS_PER_SITE
        assert not any("more hint key(s)" in warning.message for warning in warnings)

    def test_the_cap_is_per_site_not_per_crate(self):
        hints = {f"key_{index:02d}": "value" for index in range(MAX_HINT_FINDINGS_PER_SITE)}
        warnings = _lint(
            _crate(
                {
                    "docs.Essay": ConceptBlueprint(description="an essay", hints=hints),
                    "docs.Memo": ConceptBlueprint(description="a memo", hints=hints),
                }
            )
        )
        assert len(warnings) == 2 * MAX_HINT_FINDINGS_PER_SITE

    def test_a_long_authored_key_is_elided_in_the_message(self):
        long_key = "k" * (MAX_AUTHORED_TOKEN_LENGTH + 50)
        warnings = _lint(_crate({"docs.Essay": ConceptBlueprint(description="an essay", hints={long_key: "value"})}))

        assert len(warnings) == 1
        assert long_key not in warnings[0].message
        assert f"'{'k' * MAX_AUTHORED_TOKEN_LENGTH}...'" in warnings[0].message
        # The key rides elided, as the message quotes it.
        assert warnings[0].hint_key == f"{'k' * MAX_AUTHORED_TOKEN_LENGTH}..."

    def test_a_long_authored_intent_value_is_elided_in_the_message(self):
        long_word = "w" * (MAX_AUTHORED_TOKEN_LENGTH + 50)
        warnings = _lint(_crate({"docs.Essay": ConceptBlueprint(description="an essay", hints={"intent": long_word})}))

        assert len(warnings) == 1
        assert warnings[0].error_type == HintLintErrorType.HINT_UNKNOWN_INTENT
        assert long_word not in warnings[0].message
        assert f"'{'w' * MAX_AUTHORED_TOKEN_LENGTH}...'" in warnings[0].message

    def test_a_token_at_the_length_limit_is_quoted_whole(self):
        exact_key = "k" * MAX_AUTHORED_TOKEN_LENGTH
        warnings = _lint(_crate({"docs.Essay": ConceptBlueprint(description="an essay", hints={exact_key: "value"})}))

        assert f"'{exact_key}'" in warnings[0].message
        assert "..." not in warnings[0].message


class TestHintLintSilence:
    def test_applicable_hints_produce_no_warning(self):
        warnings = _lint(
            _crate(
                {
                    # Description-only concept: text-valued -> `prose` applies.
                    "docs.Essay": ConceptBlueprint(description="an essay", hints={"intent": "prose"}),
                    # Refinement chain to native.Number -> `rating` applies.
                    "docs.Score": ConceptBlueprint(description="a score", refines="Number", hints={"intent": "rating"}),
                    # Text field -> `label` applies.
                    "docs.Card": ConceptBlueprint(
                        description="a card",
                        structure={
                            "title": ConceptStructureBlueprint(
                                description="the title", type=ConceptStructureBlueprintFieldType.TEXT, hints={"intent": "label"}
                            ),
                            # List of text: plural site judged per item -> text-valued.
                            "tags": ConceptStructureBlueprint(
                                description="the tags",
                                type=ConceptStructureBlueprintFieldType.LIST,
                                item_type="text",
                                hints={"intent": "label"},
                            ),
                        },
                    ),
                },
                {
                    # Slot with multiplicity: judged per item against the concept.
                    "docs.write": PipeLLMBlueprint(
                        description="write",
                        inputs={"essays": InputSlotBlueprint(concept="Essay[]", hints={"intent": "prose"})},
                        output="Text",
                        prompt="Use $essays",
                    )
                },
            )
        )
        assert warnings == []

    def test_webpage_intent_on_document_slots_produces_no_warning(self):
        """A document input marked as a web page validates clean, one document and a list of them alike."""
        warnings = _lint(
            _crate(
                {"docs.Article": ConceptBlueprint(description="an article", refines="Document", hints={"intent": "webpage"})},
                {
                    "docs.read": PipeLLMBlueprint(
                        description="read",
                        inputs={
                            "page": InputSlotBlueprint(concept="Document", hints={"intent": "webpage"}),
                            "pages": InputSlotBlueprint(concept="Document[]", hints={"intent": "webpage"}),
                            "article": InputSlotBlueprint(concept="Article"),
                        },
                        output="Text",
                        prompt="Summarize $page, $pages and $article.",
                    )
                },
            )
        )
        assert warnings == []

    def test_hint_free_crate_produces_no_warning(self):
        warnings = _lint(
            _crate(
                {
                    "docs.Plain": ConceptBlueprint(description="plain"),
                    "docs.Str": "a string-described concept",
                }
            )
        )
        assert warnings == []

    def test_warned_content_stays_in_the_crate(self):
        # The lint names the finding; the crate keeps the authored entry untouched.
        crate = _crate({"docs.Essay": ConceptBlueprint(description="an essay", hints={"emphasis": "strong"})})
        warnings = _lint(crate)
        assert len(warnings) == 1
        qualified = qualify_crate(crate)
        essay = qualified.concepts["docs.Essay"]
        assert isinstance(essay, ConceptBlueprint)
        assert essay.hints == {"emphasis": "strong"}


class TestHintLintOrdering:
    def test_findings_are_deterministically_ordered(self):
        crate = _crate(
            {
                "docs.Beta": ConceptBlueprint(description="b", hints={"zz": "1"}),
                "docs.Alpha": ConceptBlueprint(description="a", hints={"aa": "1"}),
            }
        )
        first = [(w.error_type, w.concept_code) for w in _lint(crate)]
        second = [(w.error_type, w.concept_code) for w in _lint(crate)]
        assert first == second
        assert [code for _, code in first] == ["Alpha", "Beta"]

    def test_each_finding_s_problem_item_says_which_declaration_the_hint_is_on(self):
        """`method.hint_invalid` names the hint and why, never where it is written: its location says which declaration.

        A concept is located at its bundle-root path, a field of its structure at the field's, and a pipe's input at the
        pipe and the input.
        """
        warnings = _lint(
            _crate(
                {
                    "docs.Invoice": ConceptBlueprint(
                        description="an invoice",
                        structure={
                            "total": ConceptStructureBlueprint(
                                description="the total", type=ConceptStructureBlueprintFieldType.TEXT, hints={"typo": "x"}
                            )
                        },
                        hints={"typo": "x"},
                    )
                },
                {
                    "docs.summarize": PipeLLMBlueprint(
                        description="summarize",
                        inputs={"invoice": InputSlotBlueprint(concept="Invoice", hints={"typo": "x"})},
                        output="Text",
                        prompt="Summarize $invoice",
                    )
                },
            )
        )

        items = warning_problem_items(warnings=warnings)

        dumped = [item.model_dump(mode="json", exclude_none=True) for item in items]
        assert [(item["code"], item["params"], item.get("location")) for item in dumped] == [
            ("method.hint_invalid", {"reason": "unknown_key", "hint": "typo"}, {"field": "concept.Invoice"}),
            ("method.hint_invalid", {"reason": "unknown_key", "hint": "typo"}, {"field": "concept.Invoice.structure.total"}),
            ("method.hint_invalid", {"reason": "unknown_key", "hint": "typo"}, {"pipe": "summarize", "input": "invoice"}),
        ]


class TestHintLintLongNames:
    def test_a_message_quotes_the_start_of_a_very_long_name(self):
        """The message says where the hint is by the start of the name; the item locates it by the whole name."""
        long_code = "Essay" + "s" * 1000
        warnings = _lint(_crate({f"docs.{long_code}": ConceptBlueprint(description="an essay", hints={"emphasis": "strong"})}))
        assert len(warnings) == 1
        assert f"'{f'docs.{long_code}'[:MAX_DECLARED_NAME_LENGTH]}...'" in warnings[0].message
        assert long_code not in warnings[0].message
        assert warnings[0].concept_code == long_code
