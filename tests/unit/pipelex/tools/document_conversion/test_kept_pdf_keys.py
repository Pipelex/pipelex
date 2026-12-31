import hashlib
import re

import pytest

from pipelex.tools.document_conversion.document_converter_protocol import CONVERTIBLE_FORMAT_KEYS
from pipelex.tools.document_conversion.readable_pdf import pdf_key_of, scoped_pdf_key

# The storage-URI grammar of the hosted plane's readers, copied from the inference gateway's
# `manifold/src/pig/storage/uri.ts` in pipelex-server (`SEGMENT_PATTERN` and `EXTENSION_PATTERN`): every path segment and
# the filename's stem match the first, and the filename's one extension, after its last dot, matches the second.
SEGMENT_PATTERN = re.compile(r"[A-Za-z0-9_-]+")
EXTENSION_PATTERN = re.compile(r"[A-Za-z0-9]+")

SHA256 = hashlib.sha256(b"an office file").hexdigest()
WORKSPACE_ASSETS = "org_1e6748ca-ef42-4698-933f-5269ff95957b/ws_962970ab-14bd-4c6d-9540-226c1f6dd1e3/assets"
RUN_SCOPE = "org_1e6748ca-ef42-4698-933f-5269ff95957b/mt_abc123/run_b6b4bdcf-0473-4a3b-82a6-64e761b13a56"


def _assert_storage_uri_grammar(key: str) -> None:
    *directories, filename = key.split("/")
    stem, _dot, extension = filename.rpartition(".")
    for segment in (*directories, stem):
        assert SEGMENT_PATTERN.fullmatch(segment), f"'{segment}' of '{key}' is not path-safe"
    assert EXTENSION_PATTERN.fullmatch(extension), f"extension '{extension}' of '{key}' is not alphanumeric"


class TestKeptPdfKeys:
    @pytest.mark.parametrize(
        ("source_filename", "expected_filename"),
        [
            pytest.param(f"{SHA256}.docx", f"{SHA256}--docx--printed-pages.pdf", id="an upload named by its bytes"),
            pytest.param("b20a8d7528cc7bff.XLSX", "b20a8d7528cc7bff--xlsx--printed-pages.pdf", id="an extension in capitals"),
            pytest.param("report", f"{hashlib.sha256(b'report').hexdigest()}--printed-pages.pdf", id="no extension"),
            pytest.param(".docx", f"{hashlib.sha256(b'.docx').hexdigest()}--printed-pages.pdf", id="no stem"),
            pytest.param("q3.final.pptx", f"{hashlib.sha256(b'q3.final.pptx').hexdigest()}--printed-pages.pdf", id="a stem with a dot"),
            pytest.param("my memo.docx", f"{hashlib.sha256(b'my memo.docx').hexdigest()}--printed-pages.pdf", id="a stem with a space"),
        ],
    )
    def test_the_pdf_beside_its_source_has_a_name_the_gateway_reads(self, source_filename: str, expected_filename: str):
        key = pdf_key_of(source_key=f"{WORKSPACE_ASSETS}/{source_filename}")

        assert key == f"{WORKSPACE_ASSETS}/{expected_filename}"
        _assert_storage_uri_grammar(key)

    def test_a_source_at_the_root_of_the_storage_has_its_pdf_there(self):
        assert pdf_key_of(source_key="memo.docx") == "memo--docx--printed-pages.pdf"

    @pytest.mark.parametrize("format_key", sorted(CONVERTIBLE_FORMAT_KEYS))
    def test_the_pdf_under_the_run_scope_has_a_name_the_gateway_reads(self, format_key: str):
        key = scoped_pdf_key(storage_scope=RUN_SCOPE, source_sha256=SHA256, format_key=format_key.upper())

        assert key == f"{RUN_SCOPE}/{SHA256}--{format_key}--printed-pages.pdf"
        _assert_storage_uri_grammar(key)
