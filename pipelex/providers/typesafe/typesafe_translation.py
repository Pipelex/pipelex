"""The two-way translation between the judgment family's vocabulary and TypeSafe's.

The family speaks yes/no, choice and rating; this vendor speaks *noul*, *choice* and *score*. The
mapping is one-to-one, and it lives here alone — nothing outside this module knows a vendor word.
The evidence is the rendered prompt, which the worker sends as the vendor's state, a string.

**An image is an asset, referenced from the state.** The vendor takes images in a top-level map of
assets, each under a reference that some string of the request must contain, and puts the image wherever
its reference is written. The layout is the hosted gateway's, so one wire case can hold both: the n-th
image's reference is `image-<n>-<the first sixteen hex digits of the SHA-256 of its bytes>`, a string no
prompt writes by accident; a request that writes it all the same, in its text or its questions, gets a
random reference of the same shape instead, drawn until it is one the request does not write. It is
written right after the first occurrence of the `[Image n]` token the text
names it by, so the model reads the token and then the picture; an image the text never names goes at
the end, since the vendor refuses an asset no string references. The questions are left alone, so each
image is sent once and every question reads it. Images are a feature TypeSafe calls its danger zone,
still changing between releases, which a request opts into with a header; only a request carrying an
image sends it.

**A level is one string on this wire.** A labelled level goes out as `label: description`, or as
whichever of the two it declares, and the vendor answers with the level's index, so the label never
needs reading back: the operator looks it up on the declared scale.

**The vendor's bounds are enforced here, not in the blueprint.** A rating scale longer than this
API answers is legal MTHDS that this one backend refuses, exactly as the design's Part 5 says: the
language's own minimums belong to the question models, and a vendor's maximum belongs to the
vendor's worker, so a second judgment backend is free to accept what this one will not.
"""

import hashlib
import io
import re
import secrets
from collections.abc import Sequence
from collections.abc import Set as AbstractSet
from enum import StrEnum
from operator import itemgetter
from typing import Any, assert_never

from mthds.protocol.problem.registry import CoreCode, InputTooLargeUnit
from PIL import Image as PILImage
from PIL import UnidentifiedImageError
from pydantic import BaseModel, ConfigDict
from pydantic_core import to_json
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
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.providers.typesafe.typesafe_exceptions import (
    TypesafeImageUnsupportedError,
    TypesafeJudgmentResponseError,
    TypesafeQuestionUnsupportedError,
)
from pipelex.tools.misc.image_utils import OPENED_IMAGE_FORMATS, without_repeated_exif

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

# The hex digits of an image's SHA-256 its reference carries, as the hosted gateway writes it.
_REFERENCE_DIGEST_DIGITS = 16

# Every string of a request shaped like a reference, which an image's reference must not be. The vendor
# matches a reference as plain text, so one the caller wrote would put the image where the caller chose.
_REFERENCE_SHAPE = re.compile(rf"image-\d+-[0-9a-f]{{{_REFERENCE_DIGEST_DIGITS}}}")
_NO_REFERENCES: frozenset[str] = frozenset()

# What a request carries besides the state, the questions and the image files, which are counted: the
# model, the request's own framing and the SDK's encoding of it, whose exact size is not known here.
_TYPESAFE_REQUEST_ALLOWANCE_BYTES = _MIB

# What each image adds besides its file: its entry in the map of assets and the headers of its part.
_TYPESAFE_ASSET_ALLOWANCE_BYTES = 512

# The most the state, the questions and the images may weigh together, which leaves the allowance to the rest.
TYPESAFE_PAYLOAD_MAX_BYTES = TYPESAFE_REQUEST_MAX_BYTES - _TYPESAFE_REQUEST_ALLOWANCE_BYTES

# The kind of file every image is read as, the `file_type` of `input.file_unreadable`, as run setup names it.
_IMAGE_FILE_TYPE = "image"


class TypesafeImageUnreadableReason(StrEnum):
    """Why Jev cannot read an image of a format it reads, the `reason` of `input.file_unreadable`."""

    # The file does not decode: truncated, damaged, or not the format its signature claims.
    UNDECODABLE = "undecodable"


class TypesafeImageFile(BaseModel):
    """One image of a judgment's prompt, as its file bytes and the input it came from, when it came from one."""

    # An image file is not UTF-8, so its JSON form is base64, which its schema names.
    model_config = ConfigDict(frozen=True, ser_json_bytes="base64", val_json_bytes="base64")

    data: bytes
    input_name: str | None = None


class TypesafeEvidence(BaseModel):
    """What a judgment's prompt becomes on this wire: the state, the assets it references and the headers they need.

    Each asset is held as its image file's bytes, under the reference the state writes, and becomes the SDK's
    `Image` only for the call, through `to_typesafe_assets`. The SDK's asset type validates as an instance check
    and has no JSON Schema, so a field of that type would leave this model with none either: holding the bytes
    keeps it a model with a real shape, and keeps the vendor's object out of it. An image file is not UTF-8, so the
    bytes go to JSON as base64, which the schema names.
    """

    model_config = ConfigDict(frozen=True, ser_json_bytes="base64", val_json_bytes="base64")

    state: str
    assets: dict[str, bytes]
    headers: dict[str, str]

    def to_typesafe_assets(self) -> dict[str, TypesafeImage]:
        """The assets as the SDK takes them, each image file under the reference the state writes."""
        return {reference: TypesafeImage(data) for reference, data in self.assets.items()}


def references_written_in(*, request_text: str) -> frozenset[str]:
    """Every string of the request's text shaped like an image's reference, which none of its images may go out under."""
    return frozenset(_REFERENCE_SHAPE.findall(request_text))


def typesafe_image_reference(*, image_number: int, image_bytes: bytes, written: AbstractSet[str] = _NO_REFERENCES) -> str:
    """The reference the n-th image of a prompt goes out under, counted from 1 as the text's `[Image n]` tokens count.

    The vendor matches a reference as plain text anywhere in the request, so it must be a string no prompt
    writes by accident. A digest of the file is that, and unlike a random one it makes the request a function
    of the judgment, so a test, a recorded exchange and a retry send the same body; the position keeps two
    copies of one file apart, each written where its own token stands. A request can still write it on
    purpose, so when ``written``, the references its own strings hold, has it, a random one of the same shape
    is drawn until it is one the request does not write: the image is never placed where the caller wrote.
    """
    reference = f"image-{image_number}-{hashlib.sha256(image_bytes).hexdigest()[:_REFERENCE_DIGEST_DIGITS]}"
    while reference in written:
        reference = f"image-{image_number}-{secrets.token_hex(_REFERENCE_DIGEST_DIGITS // 2)}"
    return reference


def place_image_references(*, text: str, references: Sequence[str]) -> str:
    """The text with the n-th reference written right after the first occurrence of `[Image n]`, the others at the end.

    `[Image 1]` is never found inside `[Image 10]`, since a token ends with its bracket. References whose token
    the text never writes are appended in the prompt's order.
    """
    named: list[tuple[int, str]] = []
    unnamed: list[str] = []
    for image_number, reference in enumerate(references, start=1):
        token = _image_token(image_number=image_number)
        position = text.find(token)
        if position < 0:
            unnamed.append(reference)
        else:
            named.append((position + len(token), reference))
    state = ""
    cursor = 0
    for end, reference in sorted(named, key=itemgetter(0)):
        state += text[cursor:end] + reference
        cursor = end
    return state + text[cursor:] + "".join(unnamed)


def to_typesafe_evidence(
    *,
    text: str,
    questions: dict[str, TypesafeQuestion],
    images: Sequence[TypesafeImageFile],
    model_name: str,
) -> TypesafeEvidence:
    """Lay a prompt's text and its images out as the vendor's state and assets, refusing an image Jev does not read.

    ``images`` holds the prompt's images in its order, so that the n-th is the one its text calls `[Image n]`, and
    ``questions`` are the request's questions as the vendor takes them, which the request's size counts and whose
    strings no reference may be. With no image the state is the text alone and no header is sent, so a text
    judgment's request is unchanged by this backend learning images. A refusal names the image by its token for the
    operator, and gives the caller the input it came from and the limit it breaks, which its code renders from.
    Decoding the images is work for a thread rather than the event loop.
    """
    if not images:
        return TypesafeEvidence(state=text, assets={}, headers={})
    # Encoded as the SDK encodes them, raw UTF-8 with JSON's escapes, which is what the request weighs.
    questions_json = to_json(questions)
    written = references_written_in(request_text=text) | references_written_in(request_text=questions_json.decode("utf-8"))
    references = [
        typesafe_image_reference(image_number=image_number, image_bytes=image.data, written=written)
        for image_number, image in enumerate(images, start=1)
    ]
    state = place_image_references(text=text, references=references)
    payload_bytes = len(to_json(state)) + len(questions_json)
    assets: dict[str, bytes] = {}
    for image_number, image in enumerate(images, start=1):
        _check_image_is_read(image_number=image_number, image=image, model_name=model_name)
        payload_bytes += len(image.data) + _TYPESAFE_ASSET_ALLOWANCE_BYTES
        if payload_bytes > TYPESAFE_PAYLOAD_MAX_BYTES:
            msg = (
                f"This judgment's images, text and questions reach {payload_bytes:,} bytes at {_image_token(image_number=image_number)}, "
                f"past the {TYPESAFE_PAYLOAD_MAX_BYTES:,} bytes they may weigh within the "
                f"{_describe_bytes(nb_bytes=TYPESAFE_REQUEST_MAX_BYTES)} per request that TypeSafe Jev reads"
            )
            # The whole prompt is too large, not the image at which it crossed the limit, which may be its smallest:
            # the caller's problem names no input, and the operator's message names the image for the record.
            raise _image_refusal(
                msg=msg,
                error_code=PipelexErrorCode.INPUT_PROMPT_TOO_LARGE,
                remedy=f"Send fewer or lighter images, under {TYPESAFE_PAYLOAD_MAX_BYTES:,} bytes in all with the text and the questions.",
            ).with_params(model=model_name, limit=TYPESAFE_PAYLOAD_MAX_BYTES, size=payload_bytes)
        assets[references[image_number - 1]] = image.data
    return TypesafeEvidence(state=state, assets=assets, headers={TYPESAFE_DANGER_ZONE_IMAGES_HEADER: "true"})


def _check_image_is_read(*, image_number: int, image: TypesafeImageFile, model_name: str) -> None:
    """Refuse an image Jev does not read, naming it by its token and naming the limit it breaks.

    The header is read first, which is cheap in the formats opened here, and the pixels are decoded only
    once the size is known to be within Jev's limits, which bounds what decoding can cost. A file in any
    other format is refused as one that cannot be read.
    """
    image_token = _image_token(image_number=image_number)
    input_param = _input_param(image=image)
    nb_bytes = len(image.data)
    if nb_bytes > TYPESAFE_IMAGE_MAX_BYTES:
        raise typesafe_image_too_heavy(image_number=image_number, input_name=image.input_name, size=nb_bytes)
    try:
        # Pillow warns about an image past its decompression-bomb threshold, which is far past Jev's limits too and
        # is refused below as too large. The warning is left to the process's filters: silencing it here would change
        # them for every thread, and this runs on one.
        with PILImage.open(io.BytesIO(without_repeated_exif(data=image.data)), formats=OPENED_IMAGE_FORMATS) as pil_image:
            image_format = pil_image.format
            width, height = pil_image.size
            is_animated = bool(getattr(pil_image, "is_animated", False)) and image_format == "PNG"
            _check_image_format_and_size(
                image_token=image_token,
                input_param=input_param,
                model_name=model_name,
                image_format=image_format,
                is_animated=is_animated,
                width=width,
                height=height,
            )
            # Only the header has been read so far: a file cut short or damaged past it fails here.
            pil_image.load()
    # The warning is raised instead when the process turns warnings into errors.
    except (PILImage.DecompressionBombError, PILImage.DecompressionBombWarning) as exc:
        msg = f"Judgment image {image_token} is far larger than the {TYPESAFE_IMAGE_MAX_SIDE_PX} px per side that TypeSafe Jev reads"
        raise _image_refusal(msg=msg, error_code=CoreCode.INPUT_TOO_LARGE, remedy=_resize_remedy()).with_params(**input_param) from exc
    # Pillow reports a file it cannot identify, a truncated one and a malformed chunk as these: a damaged
    # compressed chunk of a PNG, its text or its colour profile, raises SyntaxError.
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
        raise typesafe_image_undecodable(image_number=image_number, input_name=image.input_name) from exc


def typesafe_image_too_heavy(*, image_number: int, input_name: str | None, size: int) -> TypesafeImageUnsupportedError:
    """The refusal of an image whose file weighs more than the most Jev reads per image, whether it was read or only sized."""
    msg = (
        f"Judgment image {_image_token(image_number=image_number)} weighs {size:,} bytes, past the "
        f"{_describe_bytes(nb_bytes=TYPESAFE_IMAGE_MAX_BYTES)} per image that TypeSafe Jev reads"
    )
    return _image_refusal(
        msg=msg,
        error_code=CoreCode.INPUT_TOO_LARGE,
        remedy=f"Send a lighter image, under {_describe_bytes(nb_bytes=TYPESAFE_IMAGE_MAX_BYTES)}.",
    ).with_params(**_input_name_param(input_name=input_name), limit=TYPESAFE_IMAGE_MAX_BYTES, size=size, unit=InputTooLargeUnit.BYTES)


def typesafe_image_undecodable(*, image_number: int, input_name: str | None) -> TypesafeImageUnsupportedError:
    """The refusal of an image whose file does not decode, whether as an image or, held as base64, as base64."""
    msg = f"Judgment image {_image_token(image_number=image_number)} cannot be read as an image: TypeSafe Jev reads undamaged PNG or JPEG files"
    return _image_refusal(
        msg=msg,
        error_code=CoreCode.INPUT_FILE_UNREADABLE,
        remedy="Send the image as an undamaged PNG or JPEG file.",
    ).with_params(**_input_name_param(input_name=input_name), file_type=_IMAGE_FILE_TYPE, reason=TypesafeImageUnreadableReason.UNDECODABLE)


def _check_image_format_and_size(
    *,
    image_token: str,
    input_param: dict[str, str],
    model_name: str,
    image_format: str | None,
    is_animated: bool,
    width: int,
    height: int,
) -> None:
    """Refuse an image whose header says Jev does not read it: another format, an animation, a size outside its limits."""
    if image_format not in _TYPESAFE_IMAGE_FORMATS or is_animated:
        described_format = f"an animated {image_format}" if is_animated else (image_format or "of an unknown format")
        msg = f"Judgment image {image_token} is {described_format}, and TypeSafe Jev reads still PNG or JPEG images only"
        raise _image_refusal(
            msg=msg,
            error_code=CoreCode.INPUT_FILE_TYPE_UNSUPPORTED,
            remedy="Convert the image to a still PNG or JPEG.",
        ).with_params(**input_param, format="apng" if is_animated else (image_format or "unknown").lower(), model=model_name)
    if min(width, height) < TYPESAFE_IMAGE_MIN_SIDE_PX or max(width, height) > TYPESAFE_IMAGE_MAX_SIDE_PX:
        bound = (
            f"smaller than the {TYPESAFE_IMAGE_MIN_SIDE_PX} px per side that TypeSafe Jev reads at the least"
            if min(width, height) < TYPESAFE_IMAGE_MIN_SIDE_PX
            else f"larger than the {TYPESAFE_IMAGE_MAX_SIDE_PX} px per side that TypeSafe Jev reads at the most"
        )
        msg = f"Judgment image {image_token} is {width}×{height} px, {bound}"
        raise _image_refusal(msg=msg, error_code=PipelexErrorCode.INPUT_IMAGE_DIMENSIONS_UNSUPPORTED, remedy=_resize_remedy()).with_params(
            **input_param,
            model=model_name,
            width=width,
            height=height,
            min_side=TYPESAFE_IMAGE_MIN_SIDE_PX,
            max_side=TYPESAFE_IMAGE_MAX_SIDE_PX,
        )


def _input_param(*, image: TypesafeImageFile) -> dict[str, str]:
    """The `input` parameter of a refusal, when the image came from an input: an image a filter registered names none."""
    return _input_name_param(input_name=image.input_name)


def _input_name_param(*, input_name: str | None) -> dict[str, str]:
    return {"input": input_name} if input_name is not None else {}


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


def _image_refusal(*, msg: str, error_code: CoreCode | PipelexErrorCode, remedy: str) -> TypesafeImageUnsupportedError:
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
