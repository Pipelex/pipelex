import pytest
from typesafe_sdk import Choice as TypesafeChoice
from typesafe_sdk import Score as TypesafeScore
from typesafe_sdk import SystemOneResponse

from pipelex.cogt.judgment.judgment_models import (
    ChoiceQuestion,
    RatingAnswer,
    RatingLevel,
    RatingQuestion,
    YesNoQuestion,
)
from pipelex.providers.typesafe.typesafe_exceptions import TypesafeJudgmentResponseError, TypesafeQuestionUnsupportedError
from pipelex.providers.typesafe.typesafe_translation import (
    TYPESAFE_MAX_RATING_LEVELS,
    from_typesafe_response,
    to_typesafe_question,
)
from tests.unit.pipelex.cogt.judgment.cases import described_levels
from tests.unit.pipelex.providers.typesafe.cases import TypesafeCases, load_recorded_response

SEVERITY_DESCRIPTIONS = [
    "Cosmetic; no impact on functionality",
    "A feature is degraded, but a workaround exists",
    "Blocking issue; no workaround exists",
]
SEVERITY_LEVELS = described_levels(*SEVERITY_DESCRIPTIONS)


class TestTypesafeTranslation:
    def test_choice_keeps_an_undescribed_option_as_null(self) -> None:
        question = ChoiceQuestion(instructions="What is the tone?", options={"calm": None, "angry": "Raised voice, blame"})
        rendered = to_typesafe_question(question_key="tone", question=question)

        assert isinstance(rendered, TypesafeChoice)
        assert rendered.model_dump()["criteria"] == {"calm": None, "angry": "Raised voice, blame"}

    def test_a_level_goes_out_as_its_label_and_description_or_whichever_it_declares(self) -> None:
        """The vendor takes one string per level, so a labelled level is joined as `label: description`."""
        question = RatingQuestion(
            instructions="How severe?",
            levels=[
                RatingLevel(label="Cosmetic", description="Appearance only"),
                RatingLevel(label="Workaround available"),
                RatingLevel(label="Fully blocked", description="A task fails with no workaround"),
            ],
        )
        unlabelled = RatingQuestion(instructions="How severe?", levels=described_levels("Appearance only", "A task fails"))

        rendered = to_typesafe_question(question_key="severity", question=question)
        rendered_unlabelled = to_typesafe_question(question_key="severity", question=unlabelled)

        assert isinstance(rendered, TypesafeScore)
        assert rendered.model_dump()["criteria"] == [
            "Cosmetic: Appearance only",
            "Workaround available",
            "Fully blocked: A task fails with no workaround",
        ]
        assert isinstance(rendered_unlabelled, TypesafeScore)
        assert rendered_unlabelled.model_dump()["criteria"] == ["Appearance only", "A task fails"]

    @pytest.mark.parametrize(
        ("nb_levels", "is_accepted"),
        [
            pytest.param(TYPESAFE_MAX_RATING_LEVELS, True, id="at_the_cap"),
            pytest.param(TYPESAFE_MAX_RATING_LEVELS + 1, False, id="one_past_the_cap"),
        ],
    )
    def test_the_vendor_rating_cap_is_enforced_at_its_boundary(self, nb_levels: int, is_accepted: bool) -> None:
        """Ten levels go out and eleven are refused before any request is built, as the live API refuses them."""
        question = RatingQuestion(instructions="How severe?", levels=described_levels(*(f"Level {index_level}" for index_level in range(nb_levels))))
        if is_accepted:
            assert isinstance(to_typesafe_question(question_key="q", question=question), TypesafeScore)
            return
        with pytest.raises(TypesafeQuestionUnsupportedError) as exc_info:
            to_typesafe_question(question_key="q", question=question)
        assert "'q'" in str(exc_info.value)
        assert f"{nb_levels}-level" in str(exc_info.value)

    @pytest.mark.parametrize(
        ("wire_probabilities", "score", "expected_level"),
        [
            pytest.param('{"0": 0.2, "1": 0.5, "2": 0.3}', 1.1, 1, id="peak_in_the_middle"),
            pytest.param('{"0": 0.6, "1": 0.1, "2": 0.3}', 0.7, 0, id="peak_at_the_floor_above_the_position"),
            pytest.param('{"0": 0.4, "1": 0.4, "2": 0.2}', 0.8, 0, id="a_tie_goes_to_the_lower_level"),
        ],
    )
    def test_the_rating_verdict_is_the_most_probable_level(self, wire_probabilities: str, score: float, expected_level: int) -> None:
        """Not the top level and not the rounded position: the peak of the distribution, ties going low."""
        wire_body = (
            '{"model": "jev-1.13.0", "usage": {"input_tokens": 1, "output_tokens": 1}, "answers": {"q": '
            f'{{"type": "score", "score": {score}, "confidence": 0.5, "legend": {{"0": "a", "1": "b", "2": "c"}}, '
            f'"probabilities": {wire_probabilities}}}}}}}'
        )
        answers = from_typesafe_response(
            questions={"q": RatingQuestion(instructions="How severe?", levels=described_levels("a", "b", "c"))},
            response=SystemOneResponse.model_validate_json(wire_body),
        )
        answer = answers["q"]
        assert isinstance(answer, RatingAnswer)
        assert answer.level == expected_level
        assert answer.position == score

    def test_an_answer_of_the_wrong_kind_is_refused(self) -> None:
        """A choice answer read back for a question asked as a rating cannot be translated at all."""
        with pytest.raises(TypesafeJudgmentResponseError) as exc_info:
            from_typesafe_response(
                questions={"q": RatingQuestion(instructions="How severe?", levels=SEVERITY_LEVELS)},
                response=load_recorded_response(TypesafeCases.CHOICE_NULL_DESCRIPTIONS),
            )
        assert "'q'" in str(exc_info.value)
        assert "'choice'" in str(exc_info.value)
        assert "'rating'" in str(exc_info.value)

    def test_a_missing_answer_is_refused(self) -> None:
        with pytest.raises(TypesafeJudgmentResponseError) as exc_info:
            from_typesafe_response(
                questions={"never_answered": YesNoQuestion(instructions="Is it urgent?")},
                response=load_recorded_response(TypesafeCases.USAGE_ONE_QUESTION),
            )
        assert "'never_answered'" in str(exc_info.value)
        assert "without an answer" in str(exc_info.value)
