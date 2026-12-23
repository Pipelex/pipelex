"""A Pipelex platform in memory, answering the requests of the real SDK and httpx clients below their transport."""

import hashlib
import json
from typing import TYPE_CHECKING, Any

import httpx
from pipelex_sdk.client import PipelexAPIClient

if TYPE_CHECKING:
    from collections.abc import Callable

API_KEY = "plx_sk_SecretKeyValue"
API_URL = "https://api.pipelex.test"
STORE_URL = "https://store.pipelex.test"
SIGNATURE = "SecretSignatureValue"
ORG_SCOPE = "org_a/ws_a"
_CHECKSUM_HEADER = "x-amz-checksum-sha256"
_MEDIA_TYPES = {"txt": "text/plain", "pdf": "application/pdf", "png": "image/png", "bin": "application/octet-stream"}


def make_api_client() -> PipelexAPIClient:
    return PipelexAPIClient(api_key=API_KEY, base_url=API_URL)


def problem_answer(
    *, status: int, code: str, retry: str = "no", retry_after: float | None = None, params: dict[str, Any] | None = None
) -> httpx.Response:
    body: dict[str, Any] = {
        "type": f"https://docs.pipelex.com/errors/{code}",
        "title": "Refused",
        "status": status,
        "detail": "Refused.",
        "code": code,
        "domain": "runtime",
        "retry": retry,
        "next_step": {"kind": "report", "detail": "Report it."},
    }
    if retry_after is not None:
        body["retry_after"] = retry_after
    if params is not None:
        body["params"] = params
    return httpx.Response(status, json=body, headers={"content-type": "application/problem+json", "x-request-id": "req_1"})


class FakePipelexPlatform:
    """Grants, records, links and stores files as the platform does, each answer replaceable by a queued one.

    A file sent is recorded only when the platform looks again, on a repeated grant or, with `settles_after_links`, after
    that many refused links. An address no record holds is linked all the same, as the platform links a file older than
    its records, and the store then answers that it holds nothing there.
    """

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.settled: set[str] = set()
        self.requests: list[httpx.Request] = []
        self.grants: list[dict[str, Any]] = []
        self.names_uploads_afresh = False
        self.settles_after_links = 0
        # Answers given instead of the next ones, by what they answer: `grant`, `put`, `links` or `get`.
        self.queued: dict[str, list[httpx.Response | Exception]] = {"grant": [], "put": [], "links": [], "get": []}
        # How many uploads are stored without their sender hearing of it.
        self.nb_lost_put_answers = 0
        # Has another writer store the bytes between the next grant and its upload.
        self.loses_race_with: bytes | None = None
        self.on_get: Callable[[httpx.Request], httpx.Response] | None = None

    def count(self, *, kind: str) -> int:
        return sum(1 for request in self.requests if _kind_of(request=request) == kind)

    def hold(self, *, name: str, data: bytes) -> str:
        """Hold a file already, and answer its address."""
        key = f"{ORG_SCOPE}/assets/{name}"
        self.objects[key] = data
        self.settled.add(key)
        return f"pipelex-storage://{key}"

    async def handle(self, request: httpx.Request) -> httpx.Response:
        await request.aread()
        self.requests.append(request)
        kind = _kind_of(request=request)
        if self.queued[kind]:
            answer = self.queued[kind].pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        match kind:
            case "grant":
                return self._grant(asked=json.loads(request.content))
            case "links":
                return self._link(uri=json.loads(request.content)["files"][0]["uri"])
            case "put":
                return self._put(request=request)
            case _:
                return self._get(request=request)

    def _grant(self, *, asked: dict[str, Any]) -> httpx.Response:
        self.grants.append(asked)
        extension = asked["filename"].rpartition(".")[2]
        stem = f"fresh-{len(self.grants)}" if self.names_uploads_afresh else asked["sha256"]
        key = f"{ORG_SCOPE}/assets/{stem}.{extension}"
        granted: dict[str, Any] = {"file_id": "file_1", "uri": f"pipelex-storage://{key}", "stored": key in self.objects, "max_bytes": 1000}
        if key in self.objects:
            self.settled.add(key)
        else:
            headers = {} if self.names_uploads_afresh else {_CHECKSUM_HEADER: "checksum"}
            granted.update(url=f"{STORE_URL}/{key}?X-Amz-Signature={SIGNATURE}", headers=headers, expires_at="2026-12-23T10:05:00Z")
        if self.loses_race_with is not None:
            self.objects[key], self.loses_race_with = self.loses_race_with, None
        return httpx.Response(200, json=granted)

    def _put(self, *, request: httpx.Request) -> httpx.Response:
        key = request.url.path.removeprefix("/")
        if key in self.objects:
            return httpx.Response(412)
        self.objects[key] = request.content
        if self.nb_lost_put_answers:
            self.nb_lost_put_answers -= 1
            msg = "no answer"
            raise httpx.ReadTimeout(msg)
        return httpx.Response(200)

    def _link(self, *, uri: str) -> httpx.Response:
        key = uri.removeprefix("pipelex-storage://")
        if key in self.objects and key not in self.settled and self.settles_after_links:
            self.settles_after_links -= 1
            if self.settles_after_links == 0:
                self.settled.add(key)
        if not key.startswith("org_a/"):
            return self.refused_link(uri=uri, code="pipelex.org.mismatch")
        if key in self.objects and key not in self.settled:
            return self.refused_link(uri=uri, code="request.invalid")
        linked = {
            "file_id": "file_1",
            "uri": uri,
            "name": "a name",
            "media_type": _MEDIA_TYPES[key.rpartition(".")[2]],
            "url": f"{STORE_URL}/{key}?X-Amz-Signature={SIGNATURE}",
            "expires_at": "2026-12-23T10:15:00Z",
            "error": None,
        }
        return httpx.Response(200, json={"items": [linked]})

    @staticmethod
    def refused_link(*, uri: str, code: str) -> httpx.Response:
        refused = {
            "file_id": None,
            "uri": uri,
            "name": None,
            "media_type": None,
            "url": None,
            "expires_at": None,
            "error": {"code": code, "detail": "No."},
        }
        return httpx.Response(200, json={"items": [refused]})

    def _get(self, *, request: httpx.Request) -> httpx.Response:
        if self.on_get is not None:
            return self.on_get(request)
        data = self.objects.get(request.url.path.removeprefix("/"))
        if data is None:
            return httpx.Response(404)
        asked_range = request.headers.get("Range")
        if asked_range is None:
            return httpx.Response(200, content=data)
        if not data:
            return httpx.Response(416)
        end = min(int(asked_range.rpartition("-")[2]), len(data) - 1)
        return httpx.Response(206, content=data[: end + 1], headers={"Content-Range": f"bytes 0-{end}/{len(data)}"})


def _kind_of(*, request: httpx.Request) -> str:
    if request.url.path == "/v1/upload/grant":
        return "grant"
    if request.url.path == "/v1/files/links":
        return "links"
    return "put" if request.method == "PUT" else "get"


def sha256_of(*, data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
