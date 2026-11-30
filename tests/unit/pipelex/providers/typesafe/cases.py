"""Replay material for the TypeSafe backend, recorded against the live API.

Two sets live here. The shared judge wire fixtures under ``tests/data/judgment/wire/typesafe/`` are a
byte-identical copy of the hosted gateway's, laid out as its ``docs/judge-wire-fixtures.md`` says: per
case, the neutral request, the vendor request a translation must send, the vendor response and the
neutral outcome a translation must return. Both implementations of this vendor replay them, so a case
this worker disagrees with is a disagreement between the two, settled by the fixture and the design.

The older recordings under ``tests/data/typesafe/responses/`` were captured by the campaign's spike and
are kept verbatim. A success is the **wire body**, taken from the raw HTTP response rather than from
the SDK's own dump, so a replay test checks our reading of the API and not the SDK's reading of
itself — which matters here, because a rating answer's keys are strings on the wire and integers
only after the SDK has parsed them. A refusal is saved as an envelope describing the exception,
with the wire body nested under ``body``, and is rebuilt into a real SDK exception below.
"""

import io
import json
import re
import struct
import zlib
from pathlib import Path
from typing import Any, ClassVar, NamedTuple, cast

import typesafe_sdk
from httpx2 import Headers
from PIL import Image as PILImage
from PIL import PngImagePlugin
from pydantic import BaseModel, ConfigDict
from typesafe_sdk import SystemOneResponse, TypeSafeAPIError, TypeSafeAPITimeoutError, TypeSafeError

from pipelex.cogt.exceptions import CogtError, InferenceErrorCategory, JudgmentJobFailureError, JudgmentModelNotFoundError
from pipelex.cogt.inference.error_classification import UserActionKind
from pipelex.cogt.judgment.judgment_models import JudgmentOutcome, JudgmentPrompt, JudgmentQuestion
from pipelex.providers.typesafe.typesafe_exceptions import TypesafeQuestionUnsupportedError

RESPONSES_DIR = Path(__file__).parents[4] / "data" / "typesafe" / "responses"
WIRE_DIR = Path(__file__).parents[4] / "data" / "judgment" / "wire" / "typesafe"


class WireJudgeRequest(BaseModel):
    """A case's ``request.json``: the neutral request as a client posts it to the gateway's judge route."""

    model_config = ConfigDict(extra="forbid")

    model: str
    prompt: JudgmentPrompt
    questions: dict[str, JudgmentQuestion]


class WireUsage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input_tokens: int | None = None
    output_tokens: int | None = None


class WireJudgeAnswers(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answers: dict[str, JudgmentOutcome]
    usage: WireUsage


class WireJudgeError(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str
    code: str


class WireJudgeResponse(BaseModel):
    """A case's ``response.json``: ``{status, body}`` for an answer, ``{status, error}`` for a failure."""

    model_config = ConfigDict(extra="forbid")

    status: int
    body: WireJudgeAnswers | None = None
    error: WireJudgeError | None = None


class WireVendorResponse(BaseModel):
    """A case's ``vendor_response.json``: what TypeSafe answered, its body untouched."""

    model_config = ConfigDict(extra="forbid")

    status: int
    body: Any
    headers: dict[str, str] | None = None


class WireCase(NamedTuple):
    name: str
    request: WireJudgeRequest
    response: WireJudgeResponse
    vendor_request: dict[str, Any] | None
    vendor_response: WireVendorResponse | None


def _read_wire_json(*, case_dir: Path, file_name: str) -> Any:
    return json.loads((case_dir / file_name).read_text(encoding="utf-8"))


def load_wire_case(name: str) -> WireCase:
    case_dir = WIRE_DIR / name
    has_vendor_exchange = (case_dir / "vendor_request.json").exists()
    return WireCase(
        name=name,
        request=WireJudgeRequest.model_validate(_read_wire_json(case_dir=case_dir, file_name="request.json")),
        response=WireJudgeResponse.model_validate(_read_wire_json(case_dir=case_dir, file_name="response.json")),
        vendor_request=_read_wire_json(case_dir=case_dir, file_name="vendor_request.json") if has_vendor_exchange else None,
        vendor_response=(
            WireVendorResponse.model_validate(_read_wire_json(case_dir=case_dir, file_name="vendor_response.json")) if has_vendor_exchange else None
        ),
    )


def wire_case_names() -> list[str]:
    return sorted(entry.name for entry in WIRE_DIR.iterdir() if entry.is_dir())


class WireErrorMapping(NamedTuple):
    """What this worker raises for a gateway error code: the gateway answers HTTP, the worker raises its own error."""

    status: int
    error_class: type[CogtError]
    category: InferenceErrorCategory
    user_action_kind: UserActionKind


# The mapping is pipelex's to keep, as the fixtures' documentation says. The status is the gateway's,
# held here so a case whose status moves is noticed rather than silently re-read.
WIRE_ERROR_MAPPINGS: dict[str, WireErrorMapping] = {
    "typesafe_context_too_long": WireErrorMapping(400, JudgmentJobFailureError, InferenceErrorCategory.CONTENT, UserActionKind.CHANGE_INPUT),
    "typesafe_too_many_levels": WireErrorMapping(400, TypesafeQuestionUnsupportedError, InferenceErrorCategory.CONTENT, UserActionKind.CHANGE_INPUT),
    "typesafe_authentication_error": WireErrorMapping(
        401, JudgmentJobFailureError, InferenceErrorCategory.CONFIGURATION, UserActionKind.CHECK_CREDENTIALS
    ),
    "typesafe_unknown_model": WireErrorMapping(400, JudgmentModelNotFoundError, InferenceErrorCategory.CONFIGURATION, UserActionKind.CHANGE_MODEL),
    "typesafe_invalid_question": WireErrorMapping(400, JudgmentJobFailureError, InferenceErrorCategory.CONFIGURATION, UserActionKind.CONTACT_SUPPORT),
}


def load_recorded(name: str) -> dict[str, Any]:
    """The recorded JSON document, whether it holds a wire body or an exception envelope."""
    return cast("dict[str, Any]", json.loads((RESPONSES_DIR / f"{name}.json").read_text(encoding="utf-8")))


def load_recorded_response(name: str) -> SystemOneResponse:
    """A recorded success, parsed by the SDK exactly as a live call would parse it.

    From the JSON *text*, not from a decoded dict, and the difference is not cosmetic: a rating's
    ``probabilities`` and ``legend`` are keyed by strings on the wire, and the SDK's models only
    coerce those keys to integers in JSON mode. Validating the decoded dict refuses every rating.
    """
    return SystemOneResponse.model_validate_json((RESPONSES_DIR / f"{name}.json").read_text(encoding="utf-8"))


def rebuild_recorded_exception(name: str) -> BaseException:
    """The SDK exception a recorded refusal produced, rebuilt from its envelope.

    Rebuilt as the real class rather than as a stand-in because the class name is itself part of
    what the classification reads: a bare ``TypeSafeError`` is a different verdict from any of its
    API subclasses, and a stand-in would let that distinction pass untested.
    """
    envelope = load_recorded(name)
    class_name: str = envelope["class"]
    if "status" in envelope:
        api_error_class = cast("type[TypeSafeAPIError]", getattr(typesafe_sdk, class_name))
        return api_error_class(
            status=envelope["status"],
            body=envelope.get("body"),
            headers=Headers(envelope.get("response_headers", {})),
            message=envelope["str"],
            endpoint=envelope.get("endpoint"),
        )
    if class_name == TypeSafeAPITimeoutError.__name__:
        timeout_match = re.search(r"timeout=([0-9.]+)\)", envelope["str"])
        assert timeout_match is not None, f"recorded timeout carries no duration: {envelope['str']!r}"
        return TypeSafeAPITimeoutError(timeout=float(timeout_match.group(1)))
    assert class_name == TypeSafeError.__name__, f"no rebuild rule for recorded class {class_name!r}"
    return TypeSafeError(envelope["str"])


class TypesafeCases:
    """The recorded cases each test reads, named by what they demonstrate."""

    # Successes — wire bodies.
    THREE_SHAPES = "01_three_shapes"
    USAGE_ONE_QUESTION = "02_usage_one_question"
    CHOICE_NULL_DESCRIPTIONS = "04_choice_null_descriptions"
    SCORE_TEN_LEVELS = "04_score_ten_levels"

    # Refusals — exception envelopes. The first four are the four verdicts a `400` can mean.
    STATE_TOO_LARGE = "04b_state_200k_chars_error"
    UNKNOWN_MODEL = "05_model_jev_does_not_exist_error"
    MALFORMED_QUESTION = "06_malformed_question"
    TOO_MANY_LEVELS = "04_score_eleven_levels_error"
    WRONG_KEY = "06_wrong_key"
    EMPTY_QUESTIONS = "06_empty_questions"
    TIMEOUT = "06_timeout"

    # The questions `01_three_shapes` was recorded from, spelled exactly as they were sent.
    THREE_SHAPES_INSTRUCTIONS: ClassVar[dict[str, str]] = {
        "is_urgent": "Is the message urgent?",
        "team": "Which team should handle this message?",
        "severity": "How severe is the reported issue?",
    }


def encode_test_image(*, width: int, height: int, image_format: str = "PNG", padding: int = 0) -> bytes:
    """An image file of the given size and format, drawn in memory, with ``padding`` bytes appended after it.

    The padding grows the file past a byte limit without growing the picture: a reader of the header still
    sees the same size and format, which is what the limits on bytes are checked against.
    """
    buffer = io.BytesIO()
    PILImage.new("RGB", (width, height), color=(200, 30, 30)).save(buffer, format=image_format)
    return buffer.getvalue() + b"\0" * padding


def encode_animated_png(*, width: int, height: int) -> bytes:
    """A two-frame animated PNG: a PNG file by its signature, and not a still image."""
    buffer = io.BytesIO()
    first_frame = PILImage.new("RGB", (width, height), color=(200, 30, 30))
    second_frame = PILImage.new("RGB", (width, height), color=(30, 30, 200))
    first_frame.save(buffer, format="PNG", save_all=True, append_images=[second_frame])
    return buffer.getvalue()


def encode_png_with_oversized_text_chunk(*, width: int, height: int) -> bytes:
    """A PNG whose compressed text chunk expands past what Pillow reads, which makes Pillow refuse the file with a ValueError."""
    text_info = PngImagePlugin.PngInfo()
    text_info.add_text("comment", "a" * (PngImagePlugin.MAX_TEXT_CHUNK * 2), zip=True)
    buffer = io.BytesIO()
    PILImage.new("RGB", (width, height), color=(200, 30, 30)).save(buffer, format="PNG", pnginfo=text_info)
    return buffer.getvalue()


def encode_png_with_unknown_compression_chunk(*, width: int, height: int) -> bytes:
    """A PNG holding a compressed text chunk that names a compression method PNG does not define, which Pillow refuses with a SyntaxError."""
    buffer = io.BytesIO()
    PILImage.new("RGB", (width, height), color=(200, 30, 30)).save(buffer, format="PNG")
    png = buffer.getvalue()
    chunk_type = b"zTXt"
    chunk_data = b"comment\0\x01not deflate"
    chunk = struct.pack(">I", len(chunk_data)) + chunk_type + chunk_data + struct.pack(">I", zlib.crc32(chunk_type + chunk_data))
    # The last chunk is IEND, twelve bytes long: the text chunk goes just before it.
    return png[:-12] + chunk + png[-12:]
