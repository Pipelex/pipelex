from collections.abc import Iterator

from pipelex.cogt.content_generation.mock_draws import scoped_mock_draws


def separate_mock_scopes(*, count: int) -> Iterator[int]:
    """Run each turn of a loop as if it built its mocks at a place of its own.

    A mock built twice at one place holds the same values, so a test checking many draws builds each at another place.
    """
    for index_place in range(count):
        with scoped_mock_draws(slot=f"place {index_place}", type_name="Test"):
            yield index_place
