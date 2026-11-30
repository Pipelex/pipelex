"""The two-way translation between the judgment family's vocabulary and TypeSafe's.

The family speaks yes/no, choice and rating; this vendor speaks *noul*, *choice* and *score*. The
mapping is one-to-one, and it lives here alone — nothing outside this module knows a vendor word.
The evidence is the rendered prompt, which the worker sends as the vendor's state, a string.

**An image is an asset, referenced from the state.** The vendor takes images in a top-level map of
assets, each under a key that some string of the request must contain, and puts the image wherever its
key is written. The prompt's text names its n-th image by the token `[Image n]`, so the images are laid
out after the text, one line each, the token beside its asset's key: every key is written exactly once,
whatever the text does with its tokens, and the model reads each image under the name the text uses.
Images are a feature TypeSafe calls its danger zone, still changing between releases, which a request
opts into with a header; only a request carrying an image sends it.

**A level is one string on this wire.** A labelled level goes out as `label: description`, or as
whichever of the two it declares, and the vendor answers with the level's index, so the label never
needs reading back: the operator looks it up on the declared scale.

**The vendor's bounds are enforced here, not in the blueprint.** A rating scale longer than this
API answers is legal MTHDS that this one backend refuses, exactly as the design's Part 5 says: the
language's own minimums belong to the question models, and a vendor's maximum belongs to the
vendor's worker, so a second judgment backend is free to accept what this one will not.
"""

import io
import warnings
from collections.abc import Sequence
from typing import Any, assert_never

from mthds.protocol.problem.registry import CoreCode
from PIL import Image as PILImage
from PIL import UnidentifiedImageError
from pydantic import BaseModel, ConfigDict
from typesafe_sdk import (
    Choice as TypesafeChoice,
)
from typesafe_sdk import (
    ChoiceAnswer as TypesafeChoiceAnswer,
)
from typesafe_sdk import (
    Image as TypesafeImage,
)
from typesafe_sdk import (
    Noul as TypesafeNoul,
)
from typesafe_sdk import (
    NoulAnswer as TypesafeNoulAnswer,
)
from typesafe_sdk import (
    NoulCriteria as TypesafeNoulCriteria,
)
from typesafe_sdk import (
    Question as TypesafeQuestion,
)
from typesafe_sdk import (
    Score as TypesafeScore,
)
from typesafe_sdk import (
    ScoreAnswer as TypesafeScoreAnswer,
)
from typesafe_sdk import (
    SystemOneResponse,
)

from pipelex.cogt.exceptions import InferenceErrorCategory
from pipelex.cogt.inference.error_classification import UserAction, UserActionKind
from pipelex.cogt.judgment.judgment_models import (
    ChoiceAnswer,
    ChoiceQuestion,
    JudgmentAnswer,
    JudgmentQuestion,
    RatingAnswer,
    RatingLevel,
    RatingQuestion,
    YesNoAnswer,
    YesNoQuestion,
)
from pipelex.providers.typesafe.typesafe_exceptions import (
    TypesafeImageUnsupportedError,
    TypesafeJudgmentResponseError,
    TypesafeQuestionUnsupportedError,
)

# The longest rating scale this API answers, probed at the boundary in the campaign's spike: ten
# levels are accepted and eleven are refused with a 400. The vendor's own advice explains why the
# cap is not a nuisance — at ten thin levels the model's confidence collapsed to 0.54 and spread
# across four of them, against 1.0 on a single level for a three-level scale over the same material.
TYPESAFE_MAX_RATING_LEVELS = 10

# The header a request carrying an image must send, opting into a feature TypeSafe does not yet call
# production-ready; without it the API refuses the request with a 400.
TYPESAFE_DANGER_ZONE_IMAGES_HEADER = "TypeSafe-Danger-Zone-Images"

# What Jev reads, from TypeSafe's images page. Each side lies between the two bounds, which also bounds
# the total, 78,400 to 2,458,624 pixels, the squares of the two. The vendor refuses an image outside
# them rather than resizing it, and so does this module.
TYPESAFE_IMAGE_MIN_SIDE_PX = 280
TYPESAFE_IMAGE_MAX_SIDE_PX = 1568
TYPESAFE_IMAGE_MAX_BYTES = 16 * 1024 * 1024
TYPESAFE_REQUEST_MAX_BYTES = 32 * 1024 * 1024

# The formats Jev reads, by the name Pillow gives them. A phone's multi-picture JPEG opens as MPO, and
# is a JPEG file the vendor reads by its first picture.
_TYPESAFE_IMAGE_FORMATS = frozenset({"PNG", "JPEG", "MPO"})

_MIB = 1024 * 1024


class TypesafeEvidence(BaseModel):
    """What a judgment's prompt becomes on this wire: the state, the assets it references and the headers they need."""

    model_config = ConfigDict(frozen=True)

    state: str
    assets: dict[str, TypesafeImage]
    headers: dict[str, str]


def typesafe_asset_key(*, image_number: int) -> str:
    """The asset key the n-th image of a prompt goes out under, counted from 1 as the text's `[Image n]` tokens count."""
    return f"<pipelex-image-{image_number}>"


def to_typesafe_evidence(*, text: str, images: Sequence[bytes]) -> TypesafeEvidence:
    """Lay a prompt's text and its images out as the vendor's state and assets, refusing an image Jev does not read.

    ``images`` holds each image's file bytes, in the prompt's order, so that the n-th is the one its text
    calls `[Image n]`. With no image the state is the text alone and no header is sent, so a text judgment's
    request is unchanged by this backend learning images.
    """
    if not images:
        return TypesafeEvidence(state=text, assets={}, headers={})
    assets: dict[str, TypesafeImage] = {}
    reference_lines: list[str] = []
    for image_number, image_bytes in enumerate(images, start=1):
        _check_image_is_read(image_number=image_number, image_bytes=image_bytes)
        asset_key = typesafe_asset_key(image_number=image_number)
        assets[asset_key] = TypesafeImage(image_bytes)
        reference_lines.append(f"{_image_token(image_number=image_number)}: {asset_key}")
    state = text + "\n\n" + "\n".join(reference_lines)
    request_bytes = len(state.encode("utf-8")) + sum(len(image_bytes) for image_bytes in images)
    if request_bytes > TYPESAFE_REQUEST_MAX_BYTES:
        msg = (
            f"This judgment's {len(images)} images and text weigh {request_bytes:,} bytes together, past the "
            f"{_describe_bytes(nb_bytes=TYPESAFE_REQUEST_MAX_BYTES)} per request that TypeSafe Jev reads"
        )
        raise _image_refusal(
            msg=msg,
            error_code=CoreCode.INPUT_TOO_LARGE,
            remedy=f"Send fewer or lighter images, under {_describe_bytes(nb_bytes=TYPESAFE_REQUEST_MAX_BYTES)} in all.",
        ).with_params(limit=TYPESAFE_REQUEST_MAX_BYTES, size=request_bytes)
    return TypesafeEvidence(state=state, assets=assets, headers={TYPESAFE_DANGER_ZONE_IMAGES_HEADER: "true"})


def _check_image_is_read(*, image_number: int, image_bytes: bytes) -> None:
    """Refuse an image Jev does not read, naming it by its token and naming the limit it breaks."""
    image_token = _image_token(image_number=image_number)
    if len(image_bytes) > TYPESAFE_IMAGE_MAX_BYTES:
        msg = (
            f"Judgment image {image_token} weighs {len(image_bytes):,} bytes, past the "
            f"{_describe_bytes(nb_bytes=TYPESAFE_IMAGE_MAX_BYTES)} per image that TypeSafe Jev reads"
        )
        raise _image_refusal(
            msg=msg,
            error_code=CoreCode.INPUT_TOO_LARGE,
            remedy=f"Send a lighter image, under {_describe_bytes(nb_bytes=TYPESAFE_IMAGE_MAX_BYTES)}.",
        ).with_params(limit=TYPESAFE_IMAGE_MAX_BYTES, size=len(image_bytes))
    try:
        # An image past Pillow's decompression-bomb threshold is far past Jev's limits too; it is refused
        # below as too large, so Pillow's warning about it would only be noise.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", PILImage.DecompressionBombWarning)
            with PILImage.open(io.BytesIO(image_bytes)) as pil_image:
                image_format = pil_image.format
                width, height = pil_image.size
                is_animated = bool(getattr(pil_image, "is_animated", False)) and image_format == "PNG"
    except PILImage.DecompressionBombError as exc:
        msg = f"Judgment image {image_token} is far larger than the {TYPESAFE_IMAGE_MAX_SIDE_PX} px per side that TypeSafe Jev reads"
        raise _image_refusal(msg=msg, error_code=CoreCode.INPUT_TOO_LARGE, remedy=_resize_remedy()).with_params(
            limit=TYPESAFE_IMAGE_MAX_SIDE_PX
        ) from exc
    except (UnidentifiedImageError, OSError) as exc:
        msg = f"Judgment image {image_token} cannot be read as an image: TypeSafe Jev reads PNG or JPEG files"
        raise _image_refusal(
            msg=msg,
            error_code=CoreCode.INPUT_FILE_UNREADABLE,
            remedy="Send the image as an undamaged PNG or JPEG file.",
        ) from exc
    if image_format not in _TYPESAFE_IMAGE_FORMATS or is_animated:
        described_format = f"an animated {image_format}" if is_animated else (image_format or "of an unknown format")
        msg = f"Judgment image {image_token} is {described_format}, and TypeSafe Jev reads still PNG or JPEG images only"
        raise _image_refusal(
            msg=msg,
            error_code=CoreCode.INPUT_FILE_TYPE_UNSUPPORTED,
            remedy="Convert the image to a still PNG or JPEG.",
        ).with_params(format=(image_format or "unknown").lower())
    if min(width, height) < TYPESAFE_IMAGE_MIN_SIDE_PX:
        msg = (
            f"Judgment image {image_token} is {width}×{height} px, smaller than the {TYPESAFE_IMAGE_MIN_SIDE_PX} px per side "
            "that TypeSafe Jev reads at the least"
        )
        raise _image_refusal(msg=msg, error_code=CoreCode.INPUT_INVALID, remedy=_resize_remedy())
    if max(width, height) > TYPESAFE_IMAGE_MAX_SIDE_PX:
        msg = (
            f"Judgment image {image_token} is {width}×{height} px, larger than the {TYPESAFE_IMAGE_MAX_SIDE_PX} px per side "
            "that TypeSafe Jev reads at the most"
        )
        raise _image_refusal(msg=msg, error_code=CoreCode.INPUT_TOO_LARGE, remedy=_resize_remedy()).with_params(
            limit=TYPESAFE_IMAGE_MAX_SIDE_PX, size=max(width, height)
        )


def _image_token(*, image_number: int) -> str:
    return f"[Image {image_number}]"


def _describe_bytes(*, nb_bytes: int) -> str:
    """A limit in mebibytes, as the vendor states it: every limit here is a whole number of them."""
    return f"{nb_bytes // _MIB} MiB"


def _resize_remedy() -> str:
    return (
        f"Resize the image so each side is between {TYPESAFE_IMAGE_MIN_SIDE_PX} and {TYPESAFE_IMAGE_MAX_SIDE_PX} px, "
        "or judge it with a model that reads images of any size."
    )


def _image_refusal(*, msg: str, error_code: CoreCode, remedy: str) -> TypesafeImageUnsupportedError:
    return TypesafeImageUnsupportedError(
        msg,
        error_category=InferenceErrorCategory.CONTENT,
        user_action=UserAction(kind=UserActionKind.CHANGE_INPUT, detail=remedy),
        provider_metadata=None,
    ).with_error_code(error_code)


def to_typesafe_questions(*, questions: dict[str, JudgmentQuestion]) -> dict[str, TypesafeQuestion]:
    """Render every question of a job into the vendor's own question objects."""
    return {question_key: to_typesafe_question(question_key=question_key, question=question) for question_key, question in questions.items()}


def to_typesafe_question(*, question_key: str, question: JudgmentQuestion) -> TypesafeQuestion:
    """Render one question into the vendor's vocabulary, refusing what the vendor will not take."""
    match question:
        case YesNoQuestion():
            return TypesafeNoul(instructions=question.instructions, criteria=_noul_criteria(question=question))
        case ChoiceQuestion():
            return TypesafeChoice(instructions=question.instructions, criteria=dict(question.options))
        case RatingQuestion():
            nb_levels = len(question.levels)
            if nb_levels > TYPESAFE_MAX_RATING_LEVELS:
                msg = (
                    f"Judgment question '{question_key}' asks for a {nb_levels}-level rating, and this backend "
                    f"answers at most {TYPESAFE_MAX_RATING_LEVELS} levels"
                )
                raise TypesafeQuestionUnsupportedError(
                    msg,
                    error_category=InferenceErrorCategory.CONTENT,
                    user_action=UserAction(
                        kind=UserActionKind.CHANGE_INPUT,
                        detail=(
                            f"Shorten the rating scale to {TYPESAFE_MAX_RATING_LEVELS} levels or fewer — levels that "
                            "describe distinct situations read better than a long formulaic scale anyway."
                        ),
                    ),
                    provider_metadata=None,
                )
            return TypesafeScore(instructions=question.instructions, criteria=[_score_criterion(level=level) for level in question.levels])
        case _:
            assert_never(question)


def _noul_criteria(*, question: YesNoQuestion) -> TypesafeNoulCriteria | None:
    """The vendor's yes/no criteria, both sides, or nothing at all when the question declared none.

    The family's question carries both sides or none, so a lone side never reaches this vendor. A key
    the vendor does not know is accepted and silently ignored, so only the two names it does know are
    ever sent.
    """
    if question.criteria is None:
        return None
    return {"true": question.criteria.yes, "false": question.criteria.no}


def _score_criterion(*, level: RatingLevel) -> str:
    """One level as the vendor's one string: `label: description` when both are declared, else the one that is."""
    if level.label is not None and level.description is not None:
        return f"{level.label}: {level.description}"
    if level.label is not None:
        return level.label
    if level.description is not None:
        return level.description
    # `RatingLevel`'s own validator refuses a level carrying neither, so a validated level never reaches
    # this; it is stated for the type checker, which cannot see a validator.
    msg = "A rating level carries neither a label nor a description"
    raise TypesafeQuestionUnsupportedError(msg, error_category=InferenceErrorCategory.CONTENT, provider_metadata=None).with_error_code(
        CoreCode.RUNTIME_UNEXPECTED
    )


def from_typesafe_response(*, questions: dict[str, JudgmentQuestion], response: SystemOneResponse) -> dict[str, JudgmentAnswer]:
    """Read every answer back into the family's vocabulary, keyed as the questions were."""
    answers: dict[str, JudgmentAnswer] = {}
    for question_key, question in questions.items():
        typesafe_answer = response.answers.get(question_key)
        if typesafe_answer is None:
            msg = f"TypeSafe answered a judgment without an answer for question '{question_key}'"
            raise _response_error(msg=msg)
        answers[question_key] = _from_typesafe_answer(question_key=question_key, question=question, typesafe_answer=typesafe_answer)
    return answers


def _from_typesafe_answer(*, question_key: str, question: JudgmentQuestion, typesafe_answer: Any) -> JudgmentAnswer:
    """Read one answer back, refusing one that does not match the kind its question asked for."""
    match question:
        case YesNoQuestion():
            if not isinstance(typesafe_answer, TypesafeNoulAnswer):
                raise _wrong_kind_error(question_key=question_key, question=question, typesafe_answer=typesafe_answer)
            # The probability *is* the confidence for this kind, and the verdict is deliberately
            # left absent: whoever holds the threshold decides which side of it this falls on.
            return YesNoAnswer(probability=typesafe_answer.noul)
        case ChoiceQuestion():
            if not isinstance(typesafe_answer, TypesafeChoiceAnswer):
                raise _wrong_kind_error(question_key=question_key, question=question, typesafe_answer=typesafe_answer)
            return ChoiceAnswer(
                choice=typesafe_answer.choice,
                confidence=typesafe_answer.confidence,
                probabilities=dict(typesafe_answer.probabilities),
            )
        case RatingQuestion():
            if not isinstance(typesafe_answer, TypesafeScoreAnswer):
                raise _wrong_kind_error(question_key=question_key, question=question, typesafe_answer=typesafe_answer)
            probabilities = dict(typesafe_answer.probabilities)
            return RatingAnswer(
                level=_most_probable_level(probabilities=probabilities, score=typesafe_answer.score, nb_levels=len(question.levels)),
                position=typesafe_answer.score,
                confidence=typesafe_answer.confidence,
                probabilities=probabilities or None,
            )
        case _:
            assert_never(question)


def _most_probable_level(*, probabilities: dict[int, float], score: float, nb_levels: int) -> int:
    """The level a rating verdict names, derived from what the backend actually measured.

    This vendor reports a distribution and a ``score`` that is its probability-weighted position, so
    the score usually falls *between* levels and is not itself a verdict. The verdict is the most
    probable level, and deriving it is the worker's job because only the worker knows what its
    backend measured. Ties go to the lower level, so the same distribution always names the same
    verdict. With no distribution at all — which this API has never been seen to do — the weighted
    position rounded to the nearest level is the best remaining reading.
    """
    highest_level = max(nb_levels - 1, 0)
    if probabilities:
        return min(max(probabilities, key=lambda level: (probabilities[level], -level)), highest_level)
    return min(max(round(score), 0), highest_level)


def _wrong_kind_error(*, question_key: str, question: JudgmentQuestion, typesafe_answer: Any) -> TypesafeJudgmentResponseError:
    msg = (
        f"TypeSafe answered question '{question_key}' with a '{getattr(typesafe_answer, 'type', type(typesafe_answer).__name__)}' "
        f"answer, but it asked for a '{question.kind}'"
    )
    return _response_error(msg=msg)


def _response_error(*, msg: str) -> TypesafeJudgmentResponseError:
    return TypesafeJudgmentResponseError(
        msg,
        error_category=InferenceErrorCategory.UNKNOWN,
        user_action=UserAction(
            kind=UserActionKind.CHANGE_MODEL,
            detail="TypeSafe returned a malformed judgment response — try a different judgment model.",
        ),
        provider_metadata=None,
    )
