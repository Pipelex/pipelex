import mimetypes

import pytest
from pytest_mock import MockerFixture

from pipelex.tools.misc.filetype_utils import is_known_file_extension


class TestIsKnownFileExtension:
    @pytest.mark.parametrize("extension", [".pdf", ".XLSX", ".xlsm", ".parquet", ".json", ".md", ".mp3", ".html", ".tgz", ".py"])
    def test_the_extension_of_a_format_is_known(self, extension: str) -> None:
        assert is_known_file_extension(extension=extension)

    @pytest.mark.parametrize("extension", ["", ".v2", ".final", ".Q4", ".php", ".PHP", ".aspx", ".jsp"])
    def test_a_part_of_the_name_and_a_servers_script_are_not(self, extension: str) -> None:
        assert not is_known_file_extension(extension=extension)

    def test_a_type_python_gives_a_servers_script_does_not_make_it_a_format(self, mocker: MockerFixture) -> None:
        """Python 3.14's table types `.php` and earlier ones do not, so the entry is given to every Python here."""
        mocker.patch.object(mimetypes.MimeTypes, "guess_type", return_value=("application/x-httpd-php", None))

        assert not is_known_file_extension(extension=".php")

    @pytest.mark.parametrize("extension", [".rst", ".emf", ".wmf", ".jp2", ".fits", ".stl", ".glb", ".apk"])
    def test_a_format_only_a_later_python_types_is_known_on_every_python(self, extension: str) -> None:
        """Python 3.12's table was the first with `.rst`, and 3.14's the first with the others."""
        assert is_known_file_extension(extension=extension)
