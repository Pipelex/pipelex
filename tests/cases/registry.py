"""Registry and model constants for testing."""

from pydantic import BaseModel
from typing_extensions import override


class FileHelperTestCases:
    """File helper test constants."""

    TEST_IMAGE = "tests/data/tools_data/images/white_square.png"


class Fruit(BaseModel):
    """Test model for fruit data."""

    name: str
    color: str

    @override
    def __str__(self) -> str:
        return self.name
