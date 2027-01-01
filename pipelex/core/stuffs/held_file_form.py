"""What a file, an image, a document or a recording, is written as inside the text of the value that holds it."""

from typing import Any, Final

from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.tools.uri.data_url import is_data_url
from pipelex.tools.uri.uri_resolver import describe_uri

_URL_FIELD: Final = "url"
_PUBLIC_URL_FIELD: Final = "public_url"


def make_held_file_form(*, content: StuffContent) -> dict[str, Any]:
    """The fields a file has, without its public link and without those that are empty.

    The public link is left out because it may be signed: it is then a credential, it expires, and it is longer than most
    of the text around it. The file's own address stays, since a model that returns a value holding the file has to copy
    it. An address that is a data URL holds the file's bytes, so its description stands in its place.
    """
    form: dict[str, Any] = {}
    for field_name in type(content).model_fields:
        value = getattr(content, field_name)
        if value is None or field_name == _PUBLIC_URL_FIELD:
            continue
        if field_name == _URL_FIELD and is_data_url(uri=value):
            value = describe_uri(value)
        form[field_name] = value
    return form
