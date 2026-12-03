import pytest

from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.stuffs.file_content import FILE_CONTENT_CLASSES

_FILE_NATIVES = [native_code for native_code in NativeConceptCode if native_code.is_file]


class TestFileContentUnions:
    @pytest.mark.parametrize("native_code", _FILE_NATIVES)
    def test_every_file_native_is_a_file_content_class(self, native_code: NativeConceptCode):
        """A file native missing here would be skipped silently by the input normalizer and the file naming, never refused."""
        assert native_code.structure_class in FILE_CONTENT_CLASSES

    def test_the_file_natives(self):
        assert set(_FILE_NATIVES) == {NativeConceptCode.IMAGE, NativeConceptCode.DOCUMENT, NativeConceptCode.AUDIO}
