import pytest

from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.pipe_operators.produced_file_naming import _FILE_CONTENT_CLASSES as NAMED_FILE_CONTENT_CLASSES  # pyright: ignore[reportPrivateUsage]
from pipelex.pipeline.input_normalizer import _FILE_CONTENT_CLASSES as NORMALIZED_FILE_CONTENT_CLASSES  # pyright: ignore[reportPrivateUsage]

_FILE_NATIVES = [native_code for native_code in NativeConceptCode if native_code.is_file]


class TestFileContentUnions:
    @pytest.mark.parametrize("native_code", _FILE_NATIVES)
    def test_every_file_native_is_normalized_and_named(self, native_code: NativeConceptCode):
        """A file native the input normalizer or the produced-file naming left out would be skipped silently, never refused."""
        structure_class = native_code.structure_class

        assert structure_class in NORMALIZED_FILE_CONTENT_CLASSES
        assert structure_class in NAMED_FILE_CONTENT_CLASSES

    def test_the_file_natives(self):
        assert set(_FILE_NATIVES) == {NativeConceptCode.IMAGE, NativeConceptCode.DOCUMENT, NativeConceptCode.AUDIO}
