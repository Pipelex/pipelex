import hashlib
import json
from email import policy as email_policy
from email.parser import BytesParser
from pathlib import Path
from typing import Any, cast

import httpx2
import pytest
from mthds.protocol.problem.registry import CoreCode
from pytest_mock import MockerFixture
from typesafe_sdk import AsyncTypeSafeClient, RetryPolicy, SystemOneResponse
from typesafe_sdk import Noul as TypesafeNoul
from typing_extensions import override

from pipelex.cogt.document.prompt_document import PromptDocument, PromptDocumentUri
from pipelex.cogt.exceptions import JudgmentCapabilityError, JudgmentModelNotFoundError
from pipelex.cogt.image.prompt_image import PromptImage, PromptImageBase64, PromptImageBinary, PromptImageUri
from pipelex.cogt.inference.error_classification import UserActionKind
from pipelex.cogt.inference.inference_job_abstract import InferenceJobAbstract
from pipelex.cogt.judgment.judgment_job import JudgmentJob
from pipelex.cogt.judgment.judgment_job_factory import JudgmentJobFactory
from pipelex.cogt.judgment.judgment_models import ChoiceQuestion, JudgmentPrompt, JudgmentQuestion, RatingQuestion, YesNoAnswer, YesNoQuestion
from pipelex.cogt.judgment.judgment_setting import JudgmentSetting
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.cogt.usage.cost_category import CostCategory
from pipelex.cogt.usage.token_category import TokenCategory
from pipelex.errors.problem import ProblemView
from pipelex.providers.typesafe.typesafe_exceptions import TypesafeImageUnsupportedError
from pipelex.providers.typesafe.typesafe_judgment_worker import TypesafeJudgmentWorker
from pipelex.providers.typesafe.typesafe_translation import (
    TYPESAFE_DANGER_ZONE_IMAGES_HEADER,
    TYPESAFE_IMAGE_MAX_BYTES,
    TYPESAFE_REQUEST_MAX_BYTES,
)
from pipelex.reporting.reporting_protocol import ReportingNoOp
from pipelex.system.job_metadata import JobMetadata, RunMetadata
from pipelex.tools.misc.exceptions import RemoteFileSizeBound, RemoteFileTooLargeError
from pipelex.tools.uri.exceptions import UriContentTooLargeError
from tests.unit.pipelex.cogt.judgment.cases import described_levels
from tests.unit.pipelex.providers.typesafe.cases import (
    TypesafeCases,
    encode_test_image,
    load_recorded,
    load_recorded_response,
    rebuild_recorded_exception,
)

THREE_SHAPES_QUESTIONS: dict[str, JudgmentQuestion] = {
    "is_urgent": YesNoQuestion(instructions=TypesafeCases.THREE_SHAPES_INSTRUCTIONS["is_urgent"]),
    "team": ChoiceQuestion(
        instructions=TypesafeCases.THREE_SHAPES_INSTRUCTIONS["team"],
        options={"payments": None, "shipping": None, "accounts": None, "other": None},
    ),
    "severity": RatingQuestion(
        instructions=TypesafeCases.THREE_SHAPES_INSTRUCTIONS["severity"],
        levels=described_levels("Cosmetic", "Degraded with a workaround", "Blocking"),
    ),
}


class _RecordingDelegate(ReportingNoOp):
    def __init__(self) -> None:
        self.reported: list[InferenceJobAbstract] = []

    @override
    def report_inference_job(self, inference_job: InferenceJobAbstract) -> None:
        self.reported.append(inference_job)


def _model(*, inputs: list[str] | None = None) -> InferenceModelSpec:
    return InferenceModelSpec(
        backend_name="typesafe",
        name="jev-1.13.0",
        sdk="typesafe",
        model_type=ModelType.JUDGMENT,
        model_id="jev-1.13.0",
        inputs=inputs or ["text"],
        outputs=["judgments"],
        costs={CostCategory.INPUT: 0.042, CostCategory.OUTPUT: 0},
        thinking_mode=ThinkingMode.NONE,
        max_tokens=None,
        max_prompt_images=None,
    )


def _job_with_files(*, text: str, images: list[PromptImage] | None = None, documents: list[PromptDocument] | None = None) -> JudgmentJob:
    return JudgmentJobFactory.make_judgment_job(
        prompt=JudgmentPrompt(text=text, images=images or [], documents=documents or []),
        questions={"is_urgent": YesNoQuestion(instructions=TypesafeCases.THREE_SHAPES_INSTRUCTIONS["is_urgent"])},
        judgment_setting=JudgmentSetting(model="jev-1.13.0"),
        job_metadata=JobMetadata(run_metadata=RunMetadata(storage_scope="test/scope", read_scope=None, user_id="u", pipeline_run_id="run_typesafe")),
    )


class _CapturingTransport:
    """An HTTP transport for a real SDK client that keeps every request it is sent and answers each with one recorded body."""

    def __init__(self, *, response_body: dict[str, Any]) -> None:
        self.response_body = response_body
        self.requests: list[httpx2.Request] = []

    def client(self) -> AsyncTypeSafeClient:
        # Not a credential: the transport never leaves the process, and the SDK refuses to build a client without some key.
        return AsyncTypeSafeClient(
            api_key="capture-sends-nothing",
            transport=httpx2.MockTransport(self._handle),
            retry=RetryPolicy(max_retries=0),
            compression=False,
        )

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return httpx2.Response(status_code=200, json=self.response_body)


def _read_multipart(*, request: httpx2.Request) -> tuple[dict[str, Any], dict[str, bytes]]:
    """The JSON part of a multipart request, and its other parts' bytes by part name."""
    content_type = request.headers["content-type"]
    assert content_type.startswith("multipart/form-data")
    message = BytesParser(policy=email_policy.HTTP).parsebytes(f"Content-Type: {content_type}\r\n\r\n".encode() + request.content)
    body: dict[str, Any] | None = None
    image_parts: dict[str, bytes] = {}
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        payload = part.get_payload(decode=True)
        assert isinstance(name, str)
        assert isinstance(payload, bytes)
        if name == "request":
            body = json.loads(payload)
        else:
            image_parts[name] = payload
    assert body is not None, "The JSON body is the multipart request's part named 'request'"
    return body, image_parts


def _job(questions: dict[str, JudgmentQuestion]) -> JudgmentJob:
    return JudgmentJobFactory.make_judgment_job(
        prompt=JudgmentPrompt(
            text="A message from a customer: Our production checkout has been returning 500s for every card payment since 09:14 UTC."
        ),
        questions=questions,
        judgment_setting=JudgmentSetting(model="jev-1.13.0"),
        job_metadata=JobMetadata(run_metadata=RunMetadata(storage_scope="test/scope", read_scope=None, user_id="u", pipeline_run_id="run_typesafe")),
    )


@pytest.mark.asyncio
class TestTypesafeJudgmentWorker:
    async def test_a_job_carrying_documents_is_refused_whatever_the_spec_claims(self, mocker: MockerFixture) -> None:
        """TypeSafe takes no document, so a spec claiming it reads PDFs would have its documents dropped from the request."""
        client = mocker.Mock(spec=AsyncTypeSafeClient)
        client.system_one = mocker.AsyncMock(return_value=load_recorded_response(TypesafeCases.THREE_SHAPES))
        worker = TypesafeJudgmentWorker(sdk_instance=cast("AsyncTypeSafeClient", client), inference_model=_model(inputs=["text", "pdf"]))
        documents: list[PromptDocument] = [PromptDocumentUri(uri="pipelex-storage://s/claim.pdf", mime_type="application/pdf")]
        job = _job_with_files(text="See the attached file: [Document 1]", documents=documents)

        with pytest.raises(JudgmentCapabilityError, match="TypeSafe"):
            await worker.judge(job)

        client.system_one.assert_not_called()

    async def test_an_image_goes_out_as_a_multipart_asset_with_the_danger_zone_header(self) -> None:
        """Through the real SDK: the image is a part of its own, keyed in the JSON part's assets and referenced from its state."""
        replay = _CapturingTransport(response_body=load_recorded(TypesafeCases.USAGE_ONE_QUESTION))
        worker = TypesafeJudgmentWorker(sdk_instance=replay.client(), inference_model=_model(inputs=["text", "images"]))
        image = encode_test_image(width=400, height=300)
        job = _job_with_files(text="A photo of the delivery: [Image 1]", images=[PromptImageBinary(raw_bytes=image)])

        await worker.judge(job)

        assert len(replay.requests) == 1
        request = replay.requests[0]
        assert request.headers[TYPESAFE_DANGER_ZONE_IMAGES_HEADER] == "true"
        body, image_parts = _read_multipart(request=request)
        (key,) = body["assets"]
        part_name = body["assets"][key]["part"]
        assert body["assets"][key]["type"] == "image"
        assert image_parts == {part_name: image}
        assert body["state"] == f"A photo of the delivery: [Image 1]{key}"
        assert key == f"image-1-{hashlib.sha256(image).hexdigest()[:16]}"

    async def test_a_text_job_sends_plain_json_without_the_danger_zone_header(self) -> None:
        replay = _CapturingTransport(response_body=load_recorded(TypesafeCases.USAGE_ONE_QUESTION))
        worker = TypesafeJudgmentWorker(sdk_instance=replay.client(), inference_model=_model(inputs=["text", "images"]))

        job = _job({"is_urgent": YesNoQuestion(instructions="Is the message urgent?")})
        await worker.judge(job)

        request = replay.requests[0]
        assert TYPESAFE_DANGER_ZONE_IMAGES_HEADER not in request.headers
        assert request.headers["content-type"] == "application/json"
        body = json.loads(request.content)
        assert "assets" not in body
        assert body["state"] == job.prompt.text

    async def test_an_image_past_the_limits_is_refused_before_any_request(self, mocker: MockerFixture) -> None:
        """The refusal is pipelex's, naming the limit, and the vendor is never called."""
        client = mocker.Mock(spec=AsyncTypeSafeClient)
        client.system_one = mocker.AsyncMock(return_value=load_recorded_response(TypesafeCases.USAGE_ONE_QUESTION))
        delegate = _RecordingDelegate()
        worker = TypesafeJudgmentWorker(
            sdk_instance=cast("AsyncTypeSafeClient", client), inference_model=_model(inputs=["text", "images"]), reporting_delegate=delegate
        )
        job = _job_with_files(text="[Image 1]", images=[PromptImageBinary(raw_bytes=encode_test_image(width=100, height=100))])

        with pytest.raises(TypesafeImageUnsupportedError, match="280") as exc_info:
            await worker.judge(job)

        assert exc_info.value.backend_name == "typesafe"
        client.system_one.assert_not_called()
        assert delegate.reported == [job]

    async def test_a_file_past_the_per_image_limit_is_refused_as_this_backend_refuses_it(self, mocker: MockerFixture, tmp_path: Path) -> None:
        """A stored or local image past 16 MiB, sized and never read, is refused by its token and its input, with Jev's limit."""
        heavy_path = tmp_path / "heavy.png"
        heavy_path.write_bytes(encode_test_image(width=400, height=300, padding=TYPESAFE_IMAGE_MAX_BYTES))
        client = mocker.Mock(spec=AsyncTypeSafeClient)
        worker = TypesafeJudgmentWorker(sdk_instance=cast("AsyncTypeSafeClient", client), inference_model=_model(inputs=["text", "images"]))
        images: list[PromptImage] = [
            PromptImageBinary(raw_bytes=encode_test_image(width=400, height=300)),
            PromptImageUri(uri=str(heavy_path), input_name="photo"),
        ]

        with pytest.raises(TypesafeImageUnsupportedError) as exc_info:
            await worker.judge(_job_with_files(text="[Image 1] [Image 2]", images=images))

        refusal = exc_info.value
        assert refusal.resolve_error_code() == CoreCode.INPUT_TOO_LARGE
        assert "[Image 2]" in str(refusal)
        assert "16 MiB" in str(refusal)
        assert isinstance(refusal.__cause__, UriContentTooLargeError)
        assert refusal.user_action is not None
        assert refusal.user_action.kind == UserActionKind.CHANGE_INPUT
        size = heavy_path.stat().st_size
        assert refusal.to_problem(view=ProblemView.CALLER).detail == (
            f"The input 'photo' reaches {size} bytes, past the limit of {TYPESAFE_IMAGE_MAX_BYTES} bytes."
        )
        client.system_one.assert_not_called()

    @pytest.mark.parametrize(
        ("limit", "is_translated"),
        [
            pytest.param(TYPESAFE_IMAGE_MAX_BYTES, True, id="typesafe_cap"),
            pytest.param(TYPESAFE_IMAGE_MAX_BYTES // 2, False, id="runtime_fetch_cap"),
        ],
    )
    async def test_a_fetch_past_a_cap_is_refused_by_whichever_cap_stopped_it(self, mocker: MockerFixture, limit: int, is_translated: bool) -> None:
        """A fetch stopped at Jev's limit is refused in Jev's terms; one the runtime's own, lower cap stopped keeps its advice."""
        fetch_refusal = RemoteFileTooLargeError("too large", limit=limit, size=limit + 1, bound=RemoteFileSizeBound.DECODED)
        mocker.patch("pipelex.providers.typesafe.typesafe_judgment_worker.load_prompt_image_bytes", side_effect=fetch_refusal)
        client = mocker.Mock(spec=AsyncTypeSafeClient)
        worker = TypesafeJudgmentWorker(sdk_instance=cast("AsyncTypeSafeClient", client), inference_model=_model(inputs=["text", "images"]))
        images: list[PromptImage] = [PromptImageUri(uri="https://example.com/photo.png", input_name="photo")]

        with pytest.raises((TypesafeImageUnsupportedError, RemoteFileTooLargeError)) as exc_info:
            await worker.judge(_job_with_files(text="[Image 1]", images=images))

        if is_translated:
            assert isinstance(exc_info.value, TypesafeImageUnsupportedError)
            assert "[Image 1]" in str(exc_info.value)
            assert exc_info.value.__cause__ is fetch_refusal
        else:
            assert exc_info.value is fetch_refusal
        client.system_one.assert_not_called()

    @pytest.mark.parametrize(
        "base64_data",
        [
            pytest.param("abcde", id="badly_padded"),
            # Python's decoder refuses a character outside ASCII with a ValueError, not a binascii.Error.
            pytest.param("aGVsbG8é", id="outside_ascii"),
        ],
    )
    async def test_an_image_whose_base64_does_not_decode_is_refused_as_unreadable(self, mocker: MockerFixture, base64_data: str) -> None:
        client = mocker.Mock(spec=AsyncTypeSafeClient)
        worker = TypesafeJudgmentWorker(sdk_instance=cast("AsyncTypeSafeClient", client), inference_model=_model(inputs=["text", "images"]))

        with pytest.raises(TypesafeImageUnsupportedError) as exc_info:
            await worker.judge(_job_with_files(text="[Image 1]", images=[PromptImageBase64(base64_data=base64_data, input_name="photo")]))

        assert exc_info.value.resolve_error_code() == CoreCode.INPUT_FILE_UNREADABLE
        assert "'photo'" in str(exc_info.value.to_problem(view=ProblemView.CALLER).detail), "An image held as base64 names its input too"
        assert "[Image 1]" in str(exc_info.value)
        assert isinstance(exc_info.value.__cause__, ValueError), "binascii.Error is a ValueError too"
        client.system_one.assert_not_called()

    async def test_images_stop_being_read_once_they_pass_the_request_limit(self, mocker: MockerFixture) -> None:
        """A prompt holding far more than one request's worth of images has only what passes the limit read, and is refused.

        Each image weighs a third of a request, so the third one read passes the limit, and the reads are sized by the
        budget left, so no more than one image past a request's worth is ever held.
        """
        heavy_image = encode_test_image(width=400, height=300, padding=TYPESAFE_REQUEST_MAX_BYTES // 3)

        def _read_heavy_image(*, prompt_image: PromptImage, max_bytes: int | None) -> bytes:
            assert isinstance(prompt_image, PromptImageUri)
            assert max_bytes == TYPESAFE_IMAGE_MAX_BYTES, "Each file is read under the per-image limit"
            return heavy_image

        loader = mocker.patch("pipelex.providers.typesafe.typesafe_judgment_worker.load_prompt_image_bytes", side_effect=_read_heavy_image)
        client = mocker.Mock(spec=AsyncTypeSafeClient)
        client.system_one = mocker.AsyncMock(return_value=load_recorded_response(TypesafeCases.USAGE_ONE_QUESTION))
        worker = TypesafeJudgmentWorker(sdk_instance=cast("AsyncTypeSafeClient", client), inference_model=_model(inputs=["text", "images"]))
        images: list[PromptImage] = [
            PromptImageUri(uri=f"pipelex-storage://s/photo-{index}.png", input_name=f"photos[{index}]") for index in range(20)
        ]

        with pytest.raises(TypesafeImageUnsupportedError, match="32 MiB"):
            await worker.judge(_job_with_files(text="Many photos", images=images))

        assert loader.await_count == 3
        assert loader.await_count * len(heavy_image) <= TYPESAFE_REQUEST_MAX_BYTES + TYPESAFE_IMAGE_MAX_BYTES
        client.system_one.assert_not_called()

    async def test_one_request_carries_the_whole_job_and_its_usage_is_recorded(self, mocker: MockerFixture) -> None:
        """The job goes out as a single request under the pinned model id, and the billed tokens land on the report."""
        client = mocker.Mock(spec=AsyncTypeSafeClient)
        client.system_one = mocker.AsyncMock(return_value=load_recorded_response(TypesafeCases.THREE_SHAPES))
        delegate = _RecordingDelegate()
        worker = TypesafeJudgmentWorker(sdk_instance=cast("AsyncTypeSafeClient", client), inference_model=_model(), reporting_delegate=delegate)
        job = _job(THREE_SHAPES_QUESTIONS)

        answers = await worker.judge(job)

        client.system_one.assert_awaited_once()
        call = client.system_one.await_args
        assert call is not None
        sent_state, sent_questions = call.args
        # The rendered prompt goes out as the vendor's state, a string.
        assert sent_state == job.prompt.text
        assert set(sent_questions) == set(THREE_SHAPES_QUESTIONS)
        assert isinstance(sent_questions["is_urgent"], TypesafeNoul)
        assert call.kwargs == {"model": "jev-1.13.0"}

        assert answers["is_urgent"] == YesNoAnswer(probability=0.98)
        usage = job.job_report.judgment_tokens_usage
        assert usage is not None
        assert usage.nb_tokens_by_category == {TokenCategory.INPUT: 506, TokenCategory.OUTPUT: 78}
        assert delegate.reported == [job]

    async def test_absent_usage_records_no_tokens_rather_than_a_guess(self, mocker: MockerFixture) -> None:
        response = load_recorded_response(TypesafeCases.USAGE_ONE_QUESTION)
        response_without_usage = SystemOneResponse.model_validate_json(
            response.model_dump_json().replace('"input_tokens":354', '"input_tokens":null').replace('"output_tokens":23', '"output_tokens":null')
        )
        client = mocker.Mock(spec=AsyncTypeSafeClient)
        client.system_one = mocker.AsyncMock(return_value=response_without_usage)
        worker = TypesafeJudgmentWorker(sdk_instance=cast("AsyncTypeSafeClient", client), inference_model=_model())
        job = _job({"is_urgent": YesNoQuestion(instructions="Is the message urgent?")})

        await worker.judge(job)

        usage = job.job_report.judgment_tokens_usage
        assert usage is not None
        assert usage.nb_tokens_by_category == {}

    async def test_a_refusal_is_classified_rendered_and_still_reported(self, mocker: MockerFixture) -> None:
        """An unknown model surfaces as the family's model-not-found error, carrying this backend, and the attempt is reported."""
        client = mocker.Mock(spec=AsyncTypeSafeClient)
        client.system_one = mocker.AsyncMock(side_effect=rebuild_recorded_exception(TypesafeCases.UNKNOWN_MODEL))
        delegate = _RecordingDelegate()
        worker = TypesafeJudgmentWorker(sdk_instance=cast("AsyncTypeSafeClient", client), inference_model=_model(), reporting_delegate=delegate)
        job = _job({"is_urgent": YesNoQuestion(instructions="Is the message urgent?")})

        with pytest.raises(JudgmentModelNotFoundError) as exc_info:
            await worker.judge(job)

        assert exc_info.value.backend_name == "typesafe"
        assert exc_info.value.provider_metadata is not None
        assert exc_info.value.provider_metadata.request_id == "req_01a0b97aa532770083aece1331cb7c76"
        assert delegate.reported == [job]
        usage = job.job_report.judgment_tokens_usage
        assert usage is not None
        assert usage.nb_tokens_by_category == {}

    @pytest.mark.parametrize(
        ("requested_model_id", "expects_warning"),
        [
            pytest.param("jev-1.13.0", False, id="pin_honoured"),
            pytest.param("jev-latest", True, id="another_model_answered"),
        ],
    )
    async def test_it_warns_when_another_model_answered(self, mocker: MockerFixture, requested_model_id: str, expects_warning: bool) -> None:
        """The recorded response names ``jev-1.13.0``; asking for anything else is a pin the API did not honour."""
        warning = mocker.patch("pipelex.providers.typesafe.typesafe_judgment_worker.log.warning")
        client = mocker.Mock(spec=AsyncTypeSafeClient)
        client.system_one = mocker.AsyncMock(return_value=load_recorded_response(TypesafeCases.USAGE_ONE_QUESTION))
        worker = TypesafeJudgmentWorker(
            sdk_instance=cast("AsyncTypeSafeClient", client),
            inference_model=_model().model_copy(update={"model_id": requested_model_id}),
        )

        await worker.judge(_job({"is_urgent": YesNoQuestion(instructions="Is the message urgent?")}))

        if expects_warning:
            warning.assert_called_once()
            # The pinned id rides gen_ai.request.model and gen_ai.response.model, as on the generation span, and the id that
            # answered beside it
            fields = warning.call_args.kwargs["fields"]
            assert fields["gen_ai.request.model"] == "jev-latest"
            assert fields["gen_ai.response.model"] == "jev-latest"
            assert fields["answered_model_id"] == "jev-1.13.0"
        else:
            warning.assert_not_called()
