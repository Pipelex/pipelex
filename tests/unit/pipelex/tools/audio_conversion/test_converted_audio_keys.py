import hashlib
import re

import pytest

from pipelex.tools.audio_conversion.audio_converter_protocol import AudioTarget, AudioTargetFormat
from pipelex.tools.audio_conversion.readable_audio import converted_audio_key_beside, scoped_converted_audio_key

# The storage-URI grammar of the hosted plane's readers, copied from the inference gateway's
# `manifold/src/pig/storage/uri.ts` in pipelex-server (`SEGMENT_PATTERN` and `EXTENSION_PATTERN`), itself a copy of
# `parse_storage_uri` in `shared/src/pipelex_shared/domain/storage/storage_uri.py`: every path segment and the
# filename's stem match the first, and the filename's one extension, after its last dot, matches the second.
SEGMENT_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
EXTENSION_PATTERN = re.compile(r"^[A-Za-z0-9]+$")

ORG_ASSET_KEY = "org_1e6748ca-ef42-4698-933f-5269ff95957b/assets/fe7217214b51ae7ad9c8a99cc79fd6a2281a6017bd8219666fc0a154dc458734.m4a"
RUN_SCOPE = "org_1e6748ca-ef42-4698-933f-5269ff95957b/mt_abc123/run_b6b4bdcf-0473-4a3b-82a6-64e761b13a56"
TARGETS = [
    AudioTarget.for_transcription(target_format=AudioTargetFormat.OGG),
    AudioTarget.for_transcription(target_format=AudioTargetFormat.WAV),
    AudioTarget.for_transcription(target_format=AudioTargetFormat.MP3),
]
SOURCE_KEYS = [
    ORG_ASSET_KEY,
    f"{RUN_SCOPE}/assets/0b9f6c1e-5a3d-4c2b-9e8f-7a6d5c4b3a21.webm",
    f"{RUN_SCOPE}/generated/b20a8d7528cc7bff.MP3",
    f"{RUN_SCOPE}/assets/memo",
    f"{RUN_SCOPE}/assets/my memo.v2.m4a",
    f"{RUN_SCOPE}/assets/.m4a",
    "memo.m4a",
]


def _assert_storage_uri_grammar(key: str) -> None:
    *directories, filename = key.split("/")
    for segment in directories:
        assert SEGMENT_PATTERN.match(segment), f"segment '{segment}' of '{key}' is not path-safe"
    stem, dot, extension = filename.rpartition(".")
    assert dot, f"filename '{filename}' of '{key}' has no extension"
    assert SEGMENT_PATTERN.match(stem), f"filename '{filename}' of '{key}' is not path-safe"
    assert EXTENSION_PATTERN.match(extension), f"extension '{extension}' of '{key}' is not alphanumeric"


class TestConvertedAudioKeys:
    @pytest.mark.parametrize("source_key", SOURCE_KEYS)
    @pytest.mark.parametrize("target", TARGETS, ids=lambda target: target.label)
    def test_a_conversion_beside_its_source_obeys_the_storage_uri_grammar(self, source_key: str, target: AudioTarget):
        key = converted_audio_key_beside(source_key=source_key, target_label=target.label, extension=target.target_format)

        _assert_storage_uri_grammar(key)
        assert key.rpartition("/")[0] == source_key.rpartition("/")[0]

    @pytest.mark.parametrize("source_format", ["m4a", "webm", None, "x-weird.format"])
    @pytest.mark.parametrize("target", TARGETS, ids=lambda target: target.label)
    def test_a_conversion_under_the_run_scope_obeys_the_storage_uri_grammar(self, source_format: str | None, target: AudioTarget):
        key = scoped_converted_audio_key(
            storage_scope=RUN_SCOPE,
            source_sha256=hashlib.sha256(b"recording").hexdigest(),
            source_format=source_format,
            target_label=target.label,
            extension=target.target_format,
        )

        _assert_storage_uri_grammar(key)
        assert key.startswith(f"{RUN_SCOPE}/")

    def test_the_conversion_of_the_acceptance_s_recording_has_a_readable_name(self):
        key = converted_audio_key_beside(source_key=ORG_ASSET_KEY, target_label="ogg-1ch-16000hz-16k", extension="ogg")

        assert key == (
            "org_1e6748ca-ef42-4698-933f-5269ff95957b/assets/"
            "fe7217214b51ae7ad9c8a99cc79fd6a2281a6017bd8219666fc0a154dc458734--m4a--ogg-1ch-16000hz-16k.ogg"
        )

    def test_the_same_source_gives_the_same_key_and_another_extension_another(self):
        first = converted_audio_key_beside(source_key="org/assets/memo.m4a", target_label="ogg-1ch-16000hz-16k", extension="ogg")
        again = converted_audio_key_beside(source_key="org/assets/memo.m4a", target_label="ogg-1ch-16000hz-16k", extension="ogg")
        other_extension = converted_audio_key_beside(source_key="org/assets/memo.wav", target_label="ogg-1ch-16000hz-16k", extension="ogg")
        other_target = converted_audio_key_beside(source_key="org/assets/memo.m4a", target_label="wav-1ch-16000hz", extension="wav")

        assert first == again
        assert len({first, other_extension, other_target}) == 3

    def test_an_unsafe_filename_is_named_by_its_hash_beside_it(self):
        key = converted_audio_key_beside(source_key="org/assets/my memo.v2.m4a", target_label="ogg-1ch-16000hz-16k", extension="ogg")

        assert key == f"org/assets/{hashlib.sha256(b'my memo.v2.m4a').hexdigest()}--ogg-1ch-16000hz-16k.ogg"
