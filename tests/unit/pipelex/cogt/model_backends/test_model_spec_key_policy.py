"""An unknown per-model key is a request header only if it is shaped like one.

`InferenceBackendLibrary.load` used to move every per-model key the blueprint did not know into
`extra_headers`, and every provider factory forwards that dict to the wire. A typo (`max_tokns`) or
a field deleted from the blueprint therefore became an outbound header, silently, while the real
setting went unset. The classifier below is the pure half of the fix: it splits a raw model table
into blueprint fields, headers, and rejected keys, and leaves the policy — fatal or pruned — to the
loader, which is the only party that knows where the table came from.
"""

from typing import Any

import pytest

from pipelex.cogt.model_backends.model_spec_keys import ModelSpecKeyRejection, describe_rejected_keys, split_model_spec_keys


class TestSplitModelSpecKeys:
    def test_a_known_blueprint_field_is_never_diverted(self) -> None:
        split = split_model_spec_keys(model_spec_dict={"model_id": "gpt-4o", "max_tokens": 4096, "sdk": "openai"})

        assert split.fields == {"model_id": "gpt-4o", "max_tokens": 4096, "sdk": "openai"}
        assert split.headers == {}
        assert split.rejected == []

    @pytest.mark.parametrize("header_key", ["x-gateway-provider", "x-gateway-config", "anthropic-beta", "api-version"])
    def test_a_header_shaped_key_is_accepted_as_a_header(self, header_key: str) -> None:
        split = split_model_spec_keys(model_spec_dict={"model_id": "gpt-4o", header_key: "value"})

        assert split.fields == {"model_id": "gpt-4o"}
        assert split.headers == {header_key: "value"}
        assert split.rejected == []

    @pytest.mark.parametrize("unknown_key", ["max_tokns", "a_field_we_removed", "endpoint", "foobar"])
    def test_an_unknown_key_without_a_hyphen_is_rejected(self, unknown_key: str) -> None:
        """A blueprint field name is a Python identifier — it never carries a hyphen — so an unknown
        hyphen-less key is a typo or a dead field, never a header the author meant to send.
        """
        split = split_model_spec_keys(model_spec_dict={"model_id": "gpt-4o", unknown_key: "value"})

        assert split.fields == {"model_id": "gpt-4o"}
        assert split.headers == {}
        assert [rejected.key for rejected in split.rejected] == [unknown_key]
        assert split.rejected[0].reason == ModelSpecKeyRejection.NOT_HEADER_SHAPED

    @pytest.mark.parametrize(
        ("near_miss", "known_field"), [("max-tokens", "max_tokens"), ("model-id", "model_id"), ("thinking-mode", "thinking_mode")]
    )
    def test_a_hyphenated_spelling_of_a_known_field_is_rejected_despite_its_shape(self, near_miss: str, known_field: str) -> None:
        """The one hole the shape rule leaves: `max-tokens = 4096` is header-shaped and would go out
        on the wire while the real cap stays unset.
        """
        split = split_model_spec_keys(model_spec_dict={"model_id": "gpt-4o", near_miss: 4096})

        assert split.headers == {}
        assert [rejected.key for rejected in split.rejected] == [near_miss]
        assert split.rejected[0].reason == ModelSpecKeyRejection.HYPHENATED_KNOWN_FIELD
        assert split.rejected[0].near_miss_of == known_field

    @pytest.mark.parametrize("value", [3, True, 1.5, ["a"], {"k": "v"}], ids=["int", "bool", "float", "list", "dict"])
    def test_a_header_shaped_key_with_a_non_string_value_is_rejected(self, value: object) -> None:
        """A request header value is a string. `x-foo = 3` is an unquoted-value mistake, not a header
        to stringify: `str(True)` or `str(["a"])` on the wire is exactly the rogue header this guards against.
        """
        split = split_model_spec_keys(model_spec_dict={"model_id": "gpt-4o", "x-foo": value})

        assert split.fields == {"model_id": "gpt-4o"}
        assert split.headers == {}
        assert [rejected.key for rejected in split.rejected] == ["x-foo"]
        assert split.rejected[0].reason == ModelSpecKeyRejection.NON_STRING_VALUE

    @pytest.mark.parametrize(
        ("illegal_key", "illegal_character"),
        [
            ("x-foo bar", " "),
            ("x-foo@bar", "@"),
            ("x-foo/bar", "/"),
            ("x-foo(bar)", "("),
            ("x-foo:bar", ":"),
            ("x-foo\u00e9", "\u00e9"),
            ("x-foo\u00a0bar", "\u00a0"),
        ],
        ids=["space", "at", "slash", "paren", "colon", "non_ascii", "non_breaking_space"],
    )
    def test_a_header_shaped_key_the_wire_cannot_carry_is_rejected(self, illegal_key: str, illegal_character: str) -> None:
        """Shaped like a header is not the same as usable as one: a quoted TOML key can hold a character
        no header name may carry, and the HTTP stack only says so on the first inference call.
        """
        split = split_model_spec_keys(model_spec_dict={"model_id": "gpt-4o", illegal_key: "value"})

        assert split.headers == {}
        assert [rejected.key for rejected in split.rejected] == [illegal_key]
        assert split.rejected[0].reason == ModelSpecKeyRejection.ILLEGAL_HEADER_NAME
        assert split.rejected[0].illegal_character == illegal_character

    @pytest.mark.parametrize("header_key", ["x-foo_bar", "x-foo.bar", "x-foo|bar", "x-foo~bar", "x-foo!bar", "x-foo'bar"])
    def test_an_unusual_token_character_is_still_a_legal_header_name(self, header_key: str) -> None:
        """The guard against over-tightening: underscore, dot, pipe, tilde, bang and apostrophe are all
        RFC 7230 token characters, so a header carrying one must keep working.
        """
        split = split_model_spec_keys(model_spec_dict={header_key: "value"})

        assert split.headers == {header_key: "value"}
        assert split.rejected == []

    @pytest.mark.parametrize(
        "illegal_value",
        ["a\r\nb", "a\nb", "a\rb", "a\x00b", " lead", "trail ", "  ", "\ttab-led", "\u00e9acute", "a\x1bb", "a\x7fb"],
        ids=["crlf", "lf", "cr", "nul", "leading_space", "trailing_space", "only_spaces", "leading_tab", "non_ascii", "escape", "del"],
    )
    def test_a_header_value_the_wire_cannot_carry_is_rejected(self, illegal_value: str) -> None:
        """A line break, a control character, a non-ASCII character or an edge space is refused by the
        HTTP stack at send time; the author should hear about it while reading the file, not mid-run.
        """
        split = split_model_spec_keys(model_spec_dict={"model_id": "gpt-4o", "x-foo": illegal_value})

        assert split.headers == {}
        assert [rejected.key for rejected in split.rejected] == ["x-foo"]
        assert split.rejected[0].reason == ModelSpecKeyRejection.ILLEGAL_HEADER_VALUE

    @pytest.mark.parametrize(
        "legal_value",
        ["pc-openai-6e7576", "@openai", "a b", "a\tb", "", "a-very/odd_value:with,punctuation"],
        ids=["config_id", "provider", "inner_space", "inner_tab", "empty", "punctuation"],
    )
    def test_a_header_value_the_wire_accepts_is_kept(self, legal_value: str) -> None:
        """The other half of the guard against over-tightening: everything the wire carries must still pass."""
        split = split_model_spec_keys(model_spec_dict={"x-foo": legal_value})

        assert split.headers == {"x-foo": legal_value}
        assert split.rejected == []

    def test_an_illegal_name_is_reported_before_an_illegal_value(self) -> None:
        """One reason per key: the name is what the author reads first, so it is what the error names first."""
        split = split_model_spec_keys(model_spec_dict={"x-foo bar": 3})

        assert [rejected.reason for rejected in split.rejected] == [ModelSpecKeyRejection.ILLEGAL_HEADER_NAME]

    # The hyphen rule is stated exactly once whenever a key is not header-shaped, and never otherwise:
    # `max-tokens` already contains a hyphen and its own message already names the field to use, a
    # non-string value sits under a key that does contain a hyphen, and an illegal header name lacks a
    # legal character rather than a hyphen, so telling the author the key "must contain a hyphen" would
    # be wrong advice for each of them.
    @pytest.mark.parametrize(
        ("model_spec_dict", "expected_fragments", "expected_hyphen_rule_count"),
        [
            pytest.param(
                {"max_tokns": 4096, "max-tokens": 4096},
                ["'max_tokns' is not a known model-spec field", "'max-tokens' looks like the model-spec field 'max_tokens'"],
                1,
                id="shape_rejection_beside_a_near_miss",
            ),
            pytest.param(
                {"max_tokns": 4096, "x-foo": 3},
                ["'max_tokns' is not a known model-spec field", "'x-foo' is header-shaped, but its value is not a string"],
                1,
                id="shape_rejection_beside_a_value_rejection",
            ),
            pytest.param(
                {"max-tokens": 4096},
                ["'max-tokens' looks like the model-spec field 'max_tokens'"],
                0,
                id="near_miss_alone",
            ),
            pytest.param(
                {"x-foo": 3},
                ["'x-foo' is header-shaped, but its value is not a string", "must be a quoted string"],
                0,
                id="non_string_value",
            ),
            pytest.param(
                {"x-foo bar": "value"},
                ["'x-foo bar' cannot be a header name", "' '"],
                0,
                id="illegal_header_name",
            ),
            pytest.param(
                {"x-foo": "trailing "},
                ["'x-foo' is header-shaped, but its value cannot be sent as a header value", "no leading or trailing whitespace"],
                0,
                id="illegal_header_value",
            ),
        ],
    )
    def test_rejected_keys_explain_themselves_and_state_the_hyphen_rule_only_when_it_applies(
        self, model_spec_dict: dict[str, Any], expected_fragments: list[str], expected_hyphen_rule_count: int
    ) -> None:
        split = split_model_spec_keys(model_spec_dict=model_spec_dict)

        description = describe_rejected_keys(rejected=split.rejected)

        for fragment in expected_fragments:
            assert fragment in description
        assert description.count("must contain a hyphen") == expected_hyphen_rule_count

    def test_the_input_table_is_left_untouched(self) -> None:
        model_spec_dict = {"model_id": "gpt-4o", "x-gateway-provider": "openai", "max_tokns": 4096}
        before = dict(model_spec_dict)

        split_model_spec_keys(model_spec_dict=model_spec_dict)

        assert model_spec_dict == before

    def test_the_rejected_list_keeps_table_order(self) -> None:
        split = split_model_spec_keys(model_spec_dict={"zzz_first": 1, "model_id": "gpt-4o", "aaa_second": 2})

        assert [rejected.key for rejected in split.rejected] == ["zzz_first", "aaa_second"]
