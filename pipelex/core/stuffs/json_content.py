import json
from typing import TYPE_CHECKING, Any, ClassVar, NoReturn, cast

from json2html import Json2Html
from pydantic import Field, field_validator
from typing_extensions import override

from pipelex.core.stuffs.exceptions import StoredValueUnreadableError
from pipelex.core.stuffs.stored_value_content import StoredValue, StoredValueContent
from pipelex.tools.misc.filetype_utils import base_mime_type
from pipelex.tools.misc.markdown_utils import convert_to_markdown
from pipelex.tools.misc.pretty import require_rich_for_rendering
from pipelex.tools.misc.structured_text import indented_json
from pipelex.tools.typing.validation_exceptions import InputFreeValueError
from pipelex.tools.uri.exceptions import StoredTextUnreadableReason

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from pipelex.tools.misc.pretty import PrettyPrintable

JSON_MIME_TYPE = "application/json"
# The kind of file a stored JSON value is read as, the `file_type` of `input.file_unreadable`.
JSON_FILE_TYPE = "json"


def is_json_mime_type(*, mime_type: str) -> bool:
    """Whether a MIME type names JSON: `application/json`, or a structured syntax suffix such as `application/ld+json`."""
    bare_mime_type = base_mime_type(mime_type=mime_type)
    return bare_mime_type == JSON_MIME_TYPE or bare_mime_type.endswith("+json")


def json_obj_invalidity(*, json_obj: object) -> str | None:
    """Why a value is not a JSON object's content that JSON can hold, `None` when it is.

    NaN and the infinities are refused, since JSON cannot hold them and serialization would turn them into null. The
    encoder's complaint names a type, a circular reference or an out-of-range float, never the value.
    """
    try:
        json.dumps(json_obj, allow_nan=False)
    except (TypeError, ValueError) as exc:
        return str(exc)
    return None


class _JsonHtmlWriter(Json2Html):  # pyright: ignore[reportUntypedBaseClass]
    """`json2html` writing a key the same way wherever it stands, as the field of an object or as the column of a table of objects."""

    @override
    def convert_list(self, list_input: Any) -> str:  # kw-only: ignore — `json2html` calls it positionally
        # The library is untyped: its two conversions are given their types here.
        convert_node = cast("Callable[[Any], str]", self.convert_json_node)  # pyright: ignore[reportUnknownMemberType]
        read_column_headers = cast("Callable[[Any], Iterable[str] | None]", self.column_headers_from_list_of_dicts)  # pyright: ignore[reportUnknownMemberType]
        column_headers = read_column_headers(list_input)
        if column_headers is None:
            return cast("str", super().convert_list(list_input))  # pyright: ignore[reportUnknownMemberType]
        header_cells = "".join(f"<th>{convert_node(column_header)}</th>" for column_header in column_headers)
        rows = "".join(
            f"<tr>{''.join(f'<td>{convert_node(entry[column_header])}</td>' for column_header in column_headers)}</tr>" for entry in list_input
        )
        return f"{self.table_init_markup}<thead><tr>{header_cells}</tr></thead><tbody>{rows}</tbody></table>"


def _refuse_non_standard_constant(constant: str) -> NoReturn:  # kw-only: ignore — `json.loads` calls `parse_constant` positionally
    msg = f"A stored JSON value is not valid JSON: it holds {constant}, which JSON cannot hold."
    raise StoredValueUnreadableError(msg, file_type=JSON_FILE_TYPE, reason=StoredTextUnreadableReason.INVALID_JSON)


# TODO: use pipelex.tools.misc.json_utils.JsonContent to support lists in addition to dicts
class JSONContent(StoredValueContent):
    value_field_name: ClassVar[str] = "json_obj"
    value_form_field_names: ClassVar[tuple[str, ...]] = ("json_obj",)
    value_kind_desc: ClassVar[str] = "JSON"
    stored_mime_type: ClassVar[str] = JSON_MIME_TYPE
    stored_file_extension: ClassVar[str] = "json"

    json_obj: dict[str, Any] | None = Field(default=None, description="The JSON object")
    url: str | None = Field(default=None, description="The URL of the stored JSON object: a storage URI, an HTTP(S) URL, or a base64 data URL")
    size: int | None = Field(default=None, description="The length of the stored JSON object's serialized form, in bytes as stored")
    mime_type: str | None = Field(default=None, description="The MIME type of the stored JSON object: application/json")
    preview: str | None = Field(
        default=None, description="The first few hundred characters of the stored JSON object's serialized form, always its true start"
    )

    @field_validator("json_obj", mode="before")
    @classmethod
    def check_valid_json(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        # A ValueError, never a TypeError: pydantic turns only the former into a ValidationError, so a
        # dict holding a value that is not JSON is reported like any other invalid content.
        invalidity = json_obj_invalidity(json_obj=value)
        if invalidity is not None:
            msg = f"json_obj is not valid JSON: {invalidity}"
            raise InputFreeValueError(msg)
        return value

    @override
    def stored_text(self) -> str:
        """The JSON object's serialized form, which a stored JSON value is written as and `size` measures."""
        return json.dumps(self.require_json_obj(), ensure_ascii=False)

    @override
    def _decode_loaded_text(self, *, text: str) -> StoredValue:
        """The stored JSON, decoded by its MIME type: a JSON type, or none declared, is parsed back into its object.

        Raises:
            StoredValueUnreadableError: The stored value declares a type that is not JSON, or is not a JSON object.
        """
        if self.mime_type is not None and not is_json_mime_type(mime_type=self.mime_type):
            msg = f"A stored JSON value declares the MIME type '{self.mime_type}', which is not JSON."
            raise StoredValueUnreadableError(msg, file_type=JSON_FILE_TYPE, reason=StoredTextUnreadableReason.MIME_TYPE_MISMATCH)
        try:
            # JSON has no NaN nor infinities, which Python's decoder accepts by default: refused, as an inline value is.
            decoded: Any = json.loads(text, parse_constant=_refuse_non_standard_constant)
        except json.JSONDecodeError as exc:
            msg = f"A stored JSON value is not valid JSON: {exc.msg} at line {exc.lineno}, column {exc.colno}."
            raise StoredValueUnreadableError(msg, file_type=JSON_FILE_TYPE, reason=StoredTextUnreadableReason.INVALID_JSON) from exc
        if not isinstance(decoded, dict):
            msg = f"A stored JSON value is a JSON {type(decoded).__name__}, and a JSON content holds an object."
            raise StoredValueUnreadableError(msg, file_type=JSON_FILE_TYPE, reason=StoredTextUnreadableReason.NOT_A_JSON_OBJECT)
        json_obj = cast("dict[str, Any]", decoded)
        invalidity = json_obj_invalidity(json_obj=json_obj)
        if invalidity is not None:
            msg = f"A stored JSON value is not valid JSON: {invalidity}"
            raise StoredValueUnreadableError(msg, file_type=JSON_FILE_TYPE, reason=StoredTextUnreadableReason.INVALID_JSON)
        return json_obj

    def require_json_obj(self) -> dict[str, Any]:
        """The JSON object, held inline or loaded from storage.

        Raises:
            StoredValueNotLoadedError: The content holds a reference to its JSON that was never loaded.
        """
        # A JSON content's value is its `json_obj` field, or the object its stored text decodes into, so it is always a dict.
        return cast("dict[str, Any]", self.require_value())

    @property
    @override
    def short_desc(self) -> str:
        if self.json_obj is None:
            return self._stored_short_desc()
        return super().short_desc

    @override
    def rendered_html(self) -> str:
        html: str = _JsonHtmlWriter().convert(  # pyright: ignore[reportAssignmentType, reportUnknownVariableType]
            json=self.require_json_obj(),  # pyright: ignore[reportArgumentType]
            clubbing=True,
            table_attributes="",
        )
        return html

    @override
    def rendered_markdown(self, *, level: int = 1, is_pretty: bool = False) -> str:
        return convert_to_markdown(data=self.require_json_obj(), level=level, is_pretty=is_pretty)

    @override
    def rendered_plain(self) -> str:
        return indented_json(self.require_json_obj(), indent=4)

    @override
    def rendered_json(self) -> str:
        return indented_json(self.require_json_obj(), indent=4)

    @override
    def rendered_pretty(self, *, title: str | None = None, depth: int = 0) -> "PrettyPrintable":
        if not self.is_loaded:
            return self.rendered_reference_pretty()
        require_rich_for_rendering()
        from rich.json import JSON

        return JSON.from_data(self.require_json_obj(), indent=4)
