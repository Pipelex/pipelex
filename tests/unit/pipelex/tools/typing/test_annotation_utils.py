from typing import Annotated, Any, Literal, Optional, Union

import pytest
from pydantic import BaseModel

from pipelex.tools.typing.annotation_utils import display_annotation, unwrap_optional_and_annotated


class Wheel(BaseModel):
    size: int


class Tyre(BaseModel):
    width: int


class TestAnnotationUtils:
    @pytest.mark.parametrize(
        ("annotation", "expected"),
        [
            (Wheel, Wheel),
            (Wheel | None, Wheel),
            (Optional[Wheel], Wheel),  # ruff: ignore[non-pep604-annotation-optional]
            (Annotated[Wheel, "front"], Wheel),
            (Optional[Annotated[Wheel, "front"]], Wheel),  # ruff: ignore[non-pep604-annotation-optional]
            (Annotated[Wheel | None, "front"], Wheel),
            (Optional[Annotated[Optional[Annotated[Wheel, "front"]], "spare"]], Wheel),  # ruff: ignore[non-pep604-annotation-optional]
            (list[Wheel] | None, list[Wheel]),
            (Wheel | Tyre | None, Wheel | Tyre | None),
            (Any, Any),
        ],
    )
    def test_unwrap_optional_and_annotated(self, annotation: Any, expected: Any):
        assert unwrap_optional_and_annotated(annotation=annotation) == expected

    @pytest.mark.parametrize(
        ("annotation", "expected"),
        [
            (str, "str"),
            (Any, "Any"),
            (None, "None"),
            (type(None), "None"),
            (Wheel, "Wheel"),
            (list, "list"),
            (list[Wheel], "list[Wheel]"),
            (dict[str, Any], "dict[str, Any]"),
            (dict[str, list[Wheel] | None], "dict[str, list[Wheel] | None]"),
            (Annotated[Wheel, "front"], "Wheel"),
            (Union[Wheel, Tyre], "Wheel | Tyre"),
            (Wheel | Tyre | None, "Wheel | Tyre | None"),
            (Literal["front", "rear"], "Literal['front', 'rear']"),
        ],
    )
    def test_display_annotation(self, annotation: Any, expected: str):
        assert display_annotation(annotation=annotation) == expected
