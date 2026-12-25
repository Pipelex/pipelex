import pytest

from pipelex.tools.misc.placeholder import PLACEHOLDER_PREFIX, make_placeholder_value, value_is_placeholder


class TestPlaceholder:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            pytest.param(make_placeholder_value("TEST_VAR"), True, id="valid-placeholder"),
            pytest.param(PLACEHOLDER_PREFIX, True, id="exact-prefix"),
            pytest.param("regular_value", False, id="regular-value"),
            pytest.param(f"prefix-{PLACEHOLDER_PREFIX}-suffix", False, id="prefix-in-the-middle"),
            pytest.param(None, False, id="none"),
            pytest.param("", False, id="empty-string"),
            pytest.param(f"{PLACEHOLDER_PREFIX[:-3]}-for-TEST", False, id="partial-prefix"),
        ],
    )
    def test_value_is_placeholder(self, value: str | None, expected: bool):
        assert value_is_placeholder(value) is expected

    @pytest.mark.parametrize(
        ("key", "expected"),
        [
            pytest.param("TEST_VAR", "placeholder-for-TEST_VAR", id="basic"),
            pytest.param("OPENAI_API_KEY", "placeholder-for-OPENAI_API_KEY", id="api-key"),
            pytest.param("simple_key", "placeholder-for-simple_key", id="lowercase"),
            pytest.param("Key123", "placeholder-for-Key123", id="mixed-case-and-digits"),
            pytest.param("", "placeholder-for-", id="empty-key"),
            pytest.param("KEY_WITH_UNDERSCORES", "placeholder-for-KEY_WITH_UNDERSCORES", id="underscores"),
            pytest.param("key-with-dashes", "placeholder-for-key-with-dashes", id="dashes"),
            pytest.param("key.with.dots", "placeholder-for-key.with.dots", id="dots"),
        ],
    )
    def test_make_placeholder_value(self, key: str, expected: str):
        assert make_placeholder_value(key) == expected
