import pytest

from pipelex.cogt.models.model_reference import (
    ModelReference,
    ModelReferenceKind,
    ModelReferenceParseError,
    parse_model_reference,
    write_model_handle,
)


class TestModelReferenceParse:
    """Tests for ModelReference.parse() method."""

    @pytest.mark.parametrize(
        ("value", "expected_kind", "expected_name", "expected_raw"),
        [
            pytest.param("$llm_for_creativity", ModelReferenceKind.PRESET, "llm_for_creativity", "$llm_for_creativity", id="preset_sigil"),
            pytest.param("@best-claude", ModelReferenceKind.ALIAS, "best-claude", "@best-claude", id="alias_sigil"),
            pytest.param("~small-llm", ModelReferenceKind.WATERFALL, "small-llm", "~small-llm", id="waterfall_sigil"),
            pytest.param(
                "preset:llm_for_creativity", ModelReferenceKind.PRESET, "llm_for_creativity", "preset:llm_for_creativity", id="preset_namespace"
            ),
            pytest.param("alias:best-claude", ModelReferenceKind.ALIAS, "best-claude", "alias:best-claude", id="alias_namespace"),
            pytest.param("waterfall:small-llm", ModelReferenceKind.WATERFALL, "small-llm", "waterfall:small-llm", id="waterfall_namespace"),
            pytest.param("handle:gpt-4o-mini", ModelReferenceKind.HANDLE, "gpt-4o-mini", "handle:gpt-4o-mini", id="handle_namespace"),
            pytest.param("gpt-4o-mini", ModelReferenceKind.HANDLE, "gpt-4o-mini", "gpt-4o-mini", id="bare_handle"),
            pytest.param("claude_3_haiku", ModelReferenceKind.HANDLE, "claude_3_haiku", "claude_3_haiku", id="bare_handle_with_underscores"),
            pytest.param("gpt-4.5-turbo", ModelReferenceKind.HANDLE, "gpt-4.5-turbo", "gpt-4.5-turbo", id="bare_handle_with_dots"),
            pytest.param("  $llm_preset  ", ModelReferenceKind.PRESET, "llm_preset", "$llm_preset", id="surrounding_whitespace"),
        ],
    )
    def test_parse(self, value: str, expected_kind: ModelReferenceKind, expected_name: str, expected_raw: str):
        """A sigil or a namespace names the kind, a bare string is a handle, and surrounding whitespace is stripped."""
        ref = ModelReference.parse(value)
        assert ref.kind == expected_kind
        assert ref.name == expected_name
        assert ref.raw == expected_raw

    @pytest.mark.parametrize(
        ("value", "message_fragment"),
        [
            pytest.param("", "cannot be empty", id="empty"),
            pytest.param("   ", "cannot be empty", id="whitespace_only"),
            pytest.param("$", "no name after", id="preset_sigil"),
            pytest.param("@", "no name after", id="alias_sigil"),
            pytest.param("~", "no name after", id="waterfall_sigil"),
            pytest.param("preset:", "no name after", id="preset_namespace"),
        ],
    )
    def test_parse_refuses_a_reference_without_a_name(self, value: str, message_fragment: str):
        """An empty reference, or a prefix with no name after it, is refused, and the error carries the value as given."""
        with pytest.raises(ModelReferenceParseError) as exc_info:
            ModelReference.parse(value)
        assert message_fragment in str(exc_info.value)
        assert exc_info.value.raw_value == value

    def test_error_includes_syntax_help(self):
        """Test that parse errors include syntax help."""
        with pytest.raises(ModelReferenceParseError) as exc_info:
            ModelReference.parse("")
        error_message = str(exc_info.value)
        assert "Model reference syntax" in error_message
        assert "$preset_name" in error_message
        assert "@alias_name" in error_message
        assert "~waterfall_name" in error_message


class TestModelReferenceHelpers:
    """Tests for ModelReference helper methods."""

    def test_is_preset(self):
        """Test is_preset() method."""
        preset_ref = ModelReference.parse("$my_preset")
        handle_ref = ModelReference.parse("gpt-4o-mini")

        assert preset_ref.is_preset() is True
        assert handle_ref.is_preset() is False

    def test_is_alias(self):
        """Test is_alias() method."""
        alias_ref = ModelReference.parse("@my_alias")
        handle_ref = ModelReference.parse("gpt-4o-mini")

        assert alias_ref.is_alias() is True
        assert handle_ref.is_alias() is False

    def test_is_waterfall(self):
        """Test is_waterfall() method."""
        waterfall_ref = ModelReference.parse("~my_waterfall")
        handle_ref = ModelReference.parse("gpt-4o-mini")

        assert waterfall_ref.is_waterfall() is True
        assert handle_ref.is_waterfall() is False

    def test_is_handle(self):
        """Test is_handle() method."""
        handle_ref = ModelReference.parse("gpt-4o-mini")
        preset_ref = ModelReference.parse("$my_preset")

        assert handle_ref.is_handle() is True
        assert preset_ref.is_handle() is False

    @pytest.mark.parametrize(
        ("name", "expected_written"),
        [
            ("gpt-4o-mini", "gpt-4o-mini"),
            ("claude-4.5-sonnet", "claude-4.5-sonnet"),
            ("@named", "handle:@named"),
            ("~named", "handle:~named"),
            ("$named", "handle:$named"),
            ("alias:named", "handle:alias:named"),
            ("handle:named", "handle:handle:named"),
        ],
    )
    def test_write_model_handle_parses_back_to_the_same_handle(self, name: str, expected_written: str):
        """A handle is written bare unless its bare name would read as another reference, then with the `handle:` namespace."""
        written = write_model_handle(name=name)

        assert written == expected_written
        parsed = ModelReference.parse(written)
        assert parsed.kind == ModelReferenceKind.HANDLE
        assert parsed.name == name


class TestParseModelReference:
    """Tests for parse_model_reference() BeforeValidator function."""

    def test_parse_string(self):
        """Test parsing a string value."""
        ref = parse_model_reference("$my_preset")
        assert ref.kind == ModelReferenceKind.PRESET
        assert ref.name == "my_preset"

    def test_parse_model_reference_passthrough(self):
        """Test that existing ModelReference is passed through."""
        original = ModelReference(
            kind=ModelReferenceKind.PRESET,
            name="my_preset",
            raw="$my_preset",
        )
        result = parse_model_reference(original)
        assert result is original

    def test_parse_non_string_passthrough(self):
        """Test that non-string/non-ModelReference types pass through unchanged.

        This allows dicts to be handled by other union members (e.g., LLMSetting).
        """
        dict_value = {"model": "gpt-4o-mini", "temperature": 0.5}
        result = parse_model_reference(dict_value)
        assert result is dict_value  # Should be the exact same object

        int_value = 123
        result = parse_model_reference(int_value)
        assert result is int_value


class TestModelReferenceHashability:
    """Tests for ModelReference hashability (frozen=True)."""

    def test_model_reference_is_hashable(self):
        """Test that ModelReference can be used in sets and as dict keys."""
        ref1 = ModelReference.parse("$my_preset")
        ref2 = ModelReference.parse("@my_alias")

        # Should not raise
        model_set = {ref1, ref2}
        assert len(model_set) == 2

        model_dict = {ref1: "value1", ref2: "value2"}
        assert model_dict[ref1] == "value1"

    def test_same_references_have_same_hash(self):
        """Test that equivalent references have the same hash."""
        ref1 = ModelReference.parse("$my_preset")
        ref2 = ModelReference.parse("$my_preset")

        assert hash(ref1) == hash(ref2)
        assert ref1 == ref2
