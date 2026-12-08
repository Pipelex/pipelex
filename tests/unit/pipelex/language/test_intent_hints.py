"""Unit tests for the shared intent-hints language module (spec: mthds/docs/spec/intent-hints.md)."""

import pytest
from mthds.protocol.intent_hints import IntentSiteClass
from mthds.protocol.intent_hints import IntentWord as MthdsIntentWord

from pipelex.language.intent_hints import (
    INTENT_HINT_KEY,
    KNOWN_HINT_KEYS,
    HintSiteValueKind,
    IntentWord,
    applicable_intent,
    intent_applicable_kinds,
    intent_word_applies,
    is_intent_word_known,
    merge_hints,
)


class TestMergeHints:
    def test_later_layer_wins_key_by_key(self):
        base = {"intent": "prose", "extra": "kept"}
        site = {"intent": "label"}
        assert merge_hints([base, site]) == {"intent": "label", "extra": "kept"}

    def test_none_and_empty_layers_are_transparent(self):
        assert merge_hints([None, {"intent": "prose"}, None, {}]) == {"intent": "prose"}

    def test_empty_merge_is_none(self):
        assert merge_hints([]) is None
        assert merge_hints([None, {}]) is None

    def test_key_overridden_not_cleared(self):
        """No layer can unset an inherited key — an unknown word replaces, absence inherits."""
        base = {"intent": "prose"}
        assert merge_hints([base, {"intent": "banana"}]) == {"intent": "banana"}
        assert merge_hints([base, {}]) == {"intent": "prose"}

    def test_result_is_a_fresh_dict(self):
        base = {"intent": "prose"}
        merged = merge_hints([base])
        assert merged == base
        assert merged is not base

    def test_result_is_sorted_by_key(self):
        """Merged results are installed via model_copy, bypassing the sorting validators — the
        merge itself must hand back the canonical order (spec: hints entries emitted sorted by key).
        """
        merged = merge_hints([{"zeta": "1"}, {"alpha": "2"}])
        assert merged is not None
        assert list(merged) == ["alpha", "zeta"]


class TestVocabulary:
    def test_known_words(self):
        for word in ("prose", "label", "rating", "quantity", "scan", "webpage"):
            assert is_intent_word_known(word)
        assert not is_intent_word_known("banana")
        assert not is_intent_word_known("")

    def test_the_intent_vocabulary_is_the_mthds_package_s(self):
        """Pipelex reads the `intent` vocabulary from `mthds` rather than keeping a copy of its own."""
        assert IntentWord is MthdsIntentWord

    def test_known_keys(self):
        assert INTENT_HINT_KEY in KNOWN_HINT_KEYS


class TestApplicability:
    @pytest.mark.parametrize(
        ("word", "site_kind", "applies"),
        [
            (IntentWord.PROSE, HintSiteValueKind.TEXT_VALUED, True),
            (IntentWord.LABEL, HintSiteValueKind.TEXT_VALUED, True),
            (IntentWord.RATING, HintSiteValueKind.TEXT_VALUED, False),
            (IntentWord.QUANTITY, HintSiteValueKind.TEXT_VALUED, False),
            (IntentWord.PROSE, HintSiteValueKind.NUMBER_VALUED, False),
            (IntentWord.LABEL, HintSiteValueKind.NUMBER_VALUED, False),
            (IntentWord.RATING, HintSiteValueKind.NUMBER_VALUED, True),
            (IntentWord.QUANTITY, HintSiteValueKind.NUMBER_VALUED, True),
            (IntentWord.PROSE, HintSiteValueKind.OTHER, False),
            (IntentWord.RATING, HintSiteValueKind.OTHER, False),
            (IntentWord.WEBPAGE, HintSiteValueKind.DOCUMENT_VALUED, True),
            (IntentWord.WEBPAGE, HintSiteValueKind.IMAGE_VALUED, False),
            (IntentWord.WEBPAGE, HintSiteValueKind.TEXT_VALUED, False),
            (IntentWord.WEBPAGE, HintSiteValueKind.AUDIO_VALUED, False),
            (IntentWord.SCAN, HintSiteValueKind.DOCUMENT_VALUED, True),
            (IntentWord.SCAN, HintSiteValueKind.IMAGE_VALUED, True),
            (IntentWord.PHOTO, HintSiteValueKind.DOCUMENT_VALUED, False),
        ],
    )
    def test_intent_word_applies(self, word: IntentWord, site_kind: HintSiteValueKind, applies: bool):
        assert intent_word_applies(word, site_kind=site_kind) is applies

    def test_every_word_applies_to_one_value_kind_except_scan(self):
        # `scan` alone applies to two kinds, an image and a document; every other word to exactly one.
        for word in IntentWord:
            applicable = [kind for kind in HintSiteValueKind if intent_word_applies(word, site_kind=kind)]
            match word:
                case IntentWord.SCAN:
                    assert applicable == [HintSiteValueKind.IMAGE_VALUED, HintSiteValueKind.DOCUMENT_VALUED]
                case IntentWord.WEBPAGE:
                    assert applicable == [HintSiteValueKind.DOCUMENT_VALUED]
                case (
                    IntentWord.PROSE
                    | IntentWord.LABEL
                    | IntentWord.RATING
                    | IntentWord.QUANTITY
                    | IntentWord.CODE
                    | IntentWord.IDENTIFIER
                    | IntentWord.QUESTION
                    | IntentWord.PHOTO
                    | IntentWord.SCREENSHOT
                ):
                    assert len(applicable) == 1
        assert HintSiteValueKind.OTHER not in {kind for word in IntentWord for kind in intent_applicable_kinds(word=word)}

    def test_every_standard_site_class_has_one_site_kind(self):
        """Each value class the standard judges an intent word against is exactly one of pipelex's site kinds."""
        classified = [kind.intent_site_class for kind in HintSiteValueKind if kind.intent_site_class is not None]
        assert sorted(classified) == sorted(IntentSiteClass)


class TestApplicableIntent:
    def test_known_and_applicable(self):
        assert applicable_intent({"intent": "prose"}, site_kind=HintSiteValueKind.TEXT_VALUED) == "prose"
        assert applicable_intent({"intent": "rating"}, site_kind=HintSiteValueKind.NUMBER_VALUED) == "rating"

    def test_absent_unknown_and_inapplicable_answer_none(self):
        assert applicable_intent(None, site_kind=HintSiteValueKind.TEXT_VALUED) is None
        assert applicable_intent({}, site_kind=HintSiteValueKind.TEXT_VALUED) is None
        assert applicable_intent({"other": "x"}, site_kind=HintSiteValueKind.TEXT_VALUED) is None
        assert applicable_intent({"intent": "banana"}, site_kind=HintSiteValueKind.TEXT_VALUED) is None
        assert applicable_intent({"intent": "rating"}, site_kind=HintSiteValueKind.TEXT_VALUED) is None
        assert applicable_intent({"intent": "prose"}, site_kind=HintSiteValueKind.OTHER) is None
