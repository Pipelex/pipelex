import pytest

from pipelex import pretty_print
from pipelex.cogt.templating.exceptions import TemplateSigilSyntaxError
from pipelex.cogt.templating.template_preprocessor import preprocess_template, rewrite_template_sigils


class TestTemplatePreprocessor:
    @pytest.mark.parametrize(
        ("template", "expected"),
        [
            pytest.param(
                "@expense\n@invoices",
                '{{ expense|tag("expense") }}\n{{ invoices|tag("invoices") }}',
                id="at_variable_pattern",
            ),
            pytest.param(
                "Your goal is to summarize everything related to $topic",
                "Your goal is to summarize everything related to {{ topic|format() }}",
                id="dollar_variable_pattern",
            ),
            pytest.param(
                "The value is $amount.",
                "The value is {{ amount|format() }}.",
                id="dollar_variable_with_trailing_dot",
            ),
            pytest.param(
                "Here is the data:\n@?optional_field\nEnd of data.",
                'Here is the data:\n{% if optional_field %}{{ optional_field|tag("optional_field") }}{% endif %}\nEnd of data.',
                id="optional_at_variable_pattern",
            ),
            pytest.param(
                "@?user.profile.bio",
                '{% if user.profile.bio %}{{ user.profile.bio|tag("user.profile.bio") }}{% endif %}',
                id="optional_at_variable_with_dots",
            ),
            pytest.param(
                """Summary for $name:

@?description

@details

Optional notes:
@?notes""",
                """Summary for {{ name|format() }}:

{% if description %}{{ description|tag("description") }}{% endif %}

{{ details|tag("details") }}

Optional notes:
{% if notes %}{{ notes|tag("notes") }}{% endif %}""",
                id="mixed_patterns",
            ),
            pytest.param(
                "@item_1\n$price_2\n@?metadata_3",
                '{{ item_1|tag("item_1") }}\n{{ price_2|format() }}\n{% if metadata_3 %}{{ metadata_3|tag("metadata_3") }}{% endif %}',
                id="complex_variable_names",
            ),
            # `@?` is matched before `@`, so `@?optional` is never read as `@` followed by `?`.
            pytest.param(
                "@?optional\n@required",
                '{% if optional %}{{ optional|tag("optional") }}{% endif %}\n{{ required|tag("required") }}',
                id="optional_pattern_priority",
            ),
            pytest.param(
                "The price is $10M and the budget is $budget_amount",
                "The price is $10M and the budget is {{ budget_amount|format() }}",
                id="mixed_dollar_amounts_and_variables",
            ),
            # `@1.0` and `@?2.3.4` are no candidate sigils (a digit follows `@`), so they pass through;
            # the real variables sit on their own lines, per the strict rule.
            pytest.param(
                "Version @1.0, build @?2.3.4\n@valid_var\n@?optional_var",
                'Version @1.0, build @?2.3.4\n{{ valid_var|tag("valid_var") }}\n'
                '{% if optional_var %}{{ optional_var|tag("optional_var") }}{% endif %}',
                id="mixed_at_patterns_with_numbers",
            ),
            # `$` keeps its inline contract: a trailing dot stays outside the variable.
            pytest.param(
                "Extract employee information from this invoice text: $invoice_text.",
                "Extract employee information from this invoice text: {{ invoice_text|format() }}.",
                id="dollar_variable_with_trailing_dot_in_sentence",
            ),
            pytest.param(
                """I am sharing an image of a Gantt chart: $gantt_chart_image.
Please analyse the image and for a given task name (and only this task), extract the information of the task, if relevant.

Be careful, the time unit is this:
@gantt_timescale

If the task is a milestone, then only output the start_date.

Here is the name of the task you have to extract the dates for:
@gantt_task_name""",
                """I am sharing an image of a Gantt chart: {{ gantt_chart_image|format() }}.
Please analyse the image and for a given task name (and only this task), extract the information of the task, if relevant.

Be careful, the time unit is this:
{{ gantt_timescale|tag("gantt_timescale") }}

If the task is a milestone, then only output the start_date.

Here is the name of the task you have to extract the dates for:
{{ gantt_task_name|tag("gantt_task_name") }}""",
                id="gantt_chart_analysis_template",
            ),
            # The block-shaped invoice body sits on its own line (`@invoice_text`); the inline company name uses `$company_name`.
            pytest.param(
                """Extract employee information from this invoice text:
@invoice_text

The company name is: $company_name

Please extract the following fields:
- Employee name
- Employee ID
- Department

@?additional_instructions""",
                """Extract employee information from this invoice text:
{{ invoice_text|tag("invoice_text") }}

The company name is: {{ company_name|format() }}

Please extract the following fields:
- Employee name
- Employee ID
- Department

{% if additional_instructions %}{{ additional_instructions|tag("additional_instructions") }}{% endif %}""",
                id="invoice_extraction_template",
            ),
            pytest.param(
                "Values: $first, $second, and $third",
                "Values: {{ first|format() }}, {{ second|format() }}, and {{ third|format() }}",
                id="dollar_variable_followed_by_comma",
            ),
            pytest.param(
                "$label: the value is $value",
                "{{ label|format() }}: the value is {{ value|format() }}",
                id="dollar_variable_followed_by_colon",
            ),
            pytest.param(
                "First: $first; Second: $second",
                "First: {{ first|format() }}; Second: {{ second|format() }}",
                id="dollar_variable_followed_by_semicolon",
            ),
            pytest.param(
                "Array element [$index] = $element",
                "Array element [{{ index|format() }}] = {{ element|format() }}",
                id="dollar_variable_in_brackets",
            ),
            pytest.param(
                "Is $value correct?",
                "Is {{ value|format() }} correct?",
                id="dollar_variable_followed_by_question_mark",
            ),
            pytest.param(
                "Hello $name!",
                "Hello {{ name|format() }}!",
                id="dollar_variable_followed_by_exclamation",
            ),
            pytest.param(
                "$start_var is at the beginning",
                "{{ start_var|format() }} is at the beginning",
                id="dollar_variable_at_start_of_line",
            ),
            pytest.param(
                "The value is $end_var",
                "The value is {{ end_var|format() }}",
                id="dollar_variable_at_end_of_line",
            ),
            pytest.param(
                """Line before
@alone_var
Line after""",
                """Line before
{{ alone_var|tag("alone_var") }}
Line after""",
                id="variable_alone_on_line",
            ),
            pytest.param(
                "@first\n@second\n@third",
                '{{ first|tag("first") }}\n{{ second|tag("second") }}\n{{ third|tag("third") }}',
                id="back_to_back_at_variables_alone_on_lines",
            ),
            pytest.param(
                "$first $second $third",
                "{{ first|format() }} {{ second|format() }} {{ third|format() }}",
                id="back_to_back_dollar_variables",
            ),
            pytest.param(
                "@user.profile.settings.preferences.theme",
                '{{ user.profile.settings.preferences.theme|tag("user.profile.settings.preferences.theme") }}',
                id="deeply_nested_at_variable",
            ),
            pytest.param(
                "$config.database.connection.pool.size",
                "{{ config.database.connection.pool.size|format() }}",
                id="deeply_nested_dollar_variable",
            ),
            pytest.param(
                "@?system.logs.archive.entries",
                '{% if system.logs.archive.entries %}{{ system.logs.archive.entries|tag("system.logs.archive.entries") }}{% endif %}',
                id="deeply_nested_optional_variable",
            ),
            pytest.param(
                "$_private_var and $_another_private",
                "{{ _private_var|format() }} and {{ _another_private|format() }}",
                id="dollar_variable_with_leading_underscore",
            ),
            pytest.param(
                "@snake__case__var",
                '{{ snake__case__var|tag("snake__case__var") }}',
                id="variable_with_multiple_underscores",
            ),
            pytest.param(
                "@trailing_",
                '{{ trailing_|tag("trailing_") }}',
                id="variable_ending_with_underscore",
            ),
            pytest.param(
                "$dollar_var\n@at_var\n@?optional_var",
                '{{ dollar_var|format() }}\n{{ at_var|tag("at_var") }}\n{% if optional_var %}{{ optional_var|tag("optional_var") }}{% endif %}',
                id="all_pattern_types_across_lines",
            ),
            pytest.param(
                "The user's preference is $user.settings.theme. Please apply it.",
                "The user's preference is {{ user.settings.theme|format() }}. Please apply it.",
                id="nested_dollar_with_trailing_dot_in_complex_sentence",
            ),
            pytest.param(
                "First: $first\nSecond: $second",
                "First: {{ first|format() }}\nSecond: {{ second|format() }}",
                id="dollar_variable_adjacent_to_newline",
            ),
            pytest.param(
                "Hello {{ existing_var }}, your topic is $topic",
                "Hello {{ existing_var }}, your topic is {{ topic|format() }}",
                id="template_with_existing_jinja2_syntax",
            ),
            pytest.param(
                "@?first\n@?second\n@?third",
                '{% if first %}{{ first|tag("first") }}{% endif %}\n'
                '{% if second %}{{ second|tag("second") }}{% endif %}\n'
                '{% if third %}{{ third|tag("third") }}{% endif %}',
                id="multiple_optional_variables_in_sequence",
            ),
            pytest.param(
                "Price @ store: $price",
                "Price @ store: {{ price|format() }}",
                id="at_sign_alone",
            ),
            pytest.param(
                "Cost is $ for $item",
                "Cost is $ for {{ item|format() }}",
                id="dollar_sign_alone",
            ),
            # Authors escape a CSS at-rule with `@@` to opt out of the strict `@` rule.
            pytest.param(
                '@@namespace svg "http://www.w3.org/2000/svg";',
                '@namespace svg "http://www.w3.org/2000/svg";',
                id="css_namespace_escaped_pass_through",
            ),
            pytest.param(
                '@@font-face { font-family: "X"; }',
                '@font-face { font-family: "X"; }',
                id="css_font_face_escaped_pass_through",
            ),
            pytest.param(
                "@@media (max-width: 820px) { color: red; }",
                "@media (max-width: 820px) { color: red; }",
                id="double_at_escapes_to_literal_at",
            ),
            pytest.param(
                "Use @@var here.",
                "Use @var here.",
                id="double_at_makes_at_var_literal",
            ),
            pytest.param(
                "Cost is $$10.",
                "Cost is $10.",
                id="double_dollar_escapes_to_literal_dollar",
            ),
            pytest.param(
                "Use $$var here.",
                "Use $var here.",
                id="double_dollar_makes_dollar_var_literal",
            ),
            pytest.param(
                "@@media is literal, but $width is a variable.",
                "@media is literal, but {{ width|format() }} is a variable.",
                id="escape_does_not_consume_legit_variable",
            ),
            # `@@@@var` is two non-overlapping escapes, `@@var`, with no interpolation.
            pytest.param(
                "@@@@var",
                "@@var",
                id="quadruple_at_is_two_escapes",
            ),
            # `$$$var` reads left to right as `$$` (a literal `$`) then `$var` (interpolated), as with `@@@var`:
            # `str.replace` takes the non-overlapping `$$` first, leaving one `$` before the identifier.
            pytest.param(
                "Line $$$var here",
                "Line ${{ var|format() }} here",
                id="triple_dollar_is_literal_dollar_plus_interpolated_var",
            ),
            # `$$` alone on its line collapses to a literal `$`, with no stray sigil or spurious rewrite.
            pytest.param(
                "Line 1\n$$\nLine 2",
                "Line 1\n$\nLine 2",
                id="double_dollar_alone_on_line_is_literal_dollar",
            ),
            pytest.param(
                '<style>@@font-face { font-family: "X"; }</style>',
                '<style>@font-face { font-family: "X"; }</style>',
                id="escape_inside_style_block",
            ),
            pytest.param(
                "@@property --my-color { syntax: '<color>'; inherits: false; }",
                "@property --my-color { syntax: '<color>'; inherits: false; }",
                id="css_dash_at_rule_escape_workaround",
            ),
            # The strict segmented identifier stops at `name`; both trailing dots stay literal punctuation, so no invalid Jinja is produced.
            pytest.param(
                "$name..",
                "{{ name|format() }}..",
                id="dollar_consecutive_dots_pass_through",
            ),
        ],
    )
    def test_rewrites_sigils(self, template: str, expected: str):
        """Each template rewrites its `@`, `@?` and `$` sigils, and its `@@` and `$$` escapes, into the expected Jinja2."""
        assert preprocess_template(template) == expected

    @pytest.mark.parametrize(
        "template",
        [
            pytest.param(
                "This is a plain template with no special syntax.",
                id="no_replacement_needed",
            ),
            pytest.param(
                "The price is $10M and the budget is $1000.50",
                id="dollar_amounts_not_processed",
            ),
            pytest.param(
                "The price is $ 10M and the budget is $ 1000.50",
                id="dollar_amounts_with_spaces",
            ),
            pytest.param(
                "The version is @1.0 and the build is @2.3.4",
                id="at_with_numbers_not_processed",
            ),
            pytest.param(
                "The version is @?1.0 and the build is @?2.3.4",
                id="optional_at_with_numbers_not_processed",
            ),
            pytest.param(
                "   \n\t\n   ",
                id="whitespace_only_template",
            ),
            pytest.param(
                '$("body").addClass("x")',
                id="jquery_call_pass_through",
            ),
            pytest.param(
                "result=$(date +%s)",
                id="bash_subshell_pass_through",
            ),
            pytest.param(
                "Use ${PATH} for the path.",
                id="dollar_brace_pass_through",
            ),
        ],
    )
    def test_passes_through_unchanged(self, template: str):
        """Plain text, dollar amounts, `@` before a digit, whitespace and shell or jQuery code shapes hold no sigil and pass through unchanged."""
        assert preprocess_template(template) == template

    def test_multiple_dollar_variables_with_trailing_dots(self):
        """Inline $variable patterns with trailing dots — $ keeps its inline contract."""
        template = "Extract all articles from this invoice text: $invoice_text. Process the items: $item_list."
        result = preprocess_template(template)
        expected = "Extract all articles from this invoice text: {{ invoice_text|format() }}. Process the items: {{ item_list|format() }}."

        pretty_print(result, title="result")
        pretty_print(expected, title="expected")
        assert result == expected

    # =========================================================================
    # Variable names with underscores
    # =========================================================================

    @pytest.mark.parametrize(
        ("template", "expected"),
        [
            ("value is $_ here", "value is {{ _|format() }} here"),
            ("@_", '{{ _|tag("_") }}'),
            ("@?_", '{% if _ %}{{ _|tag("_") }}{% endif %}'),
        ],
        ids=["inline_dollar_bare_underscore", "alone_at_bare_underscore", "alone_optional_at_bare_underscore"],
    )
    def test_bare_underscore_is_a_valid_identifier(self, template: str, expected: str):
        """The identifier shape `[a-zA-Z_][a-zA-Z0-9_]*` allows a single `_`, so `$_`, `@_`,
        and `@?_` are valid sigils and rewrite. The `*` quantifier on the trailing chars
        makes this a real code path — lock it in so a future tightening of the identifier
        regex catches it.
        """
        assert preprocess_template(template) == expected

    # =========================================================================
    # Mixed scenarios
    # =========================================================================

    @pytest.mark.parametrize(
        ("template", "expected"),
        [
            (
                "Summarize $user's data",
                "Summarize {{ user|format() }}'s data",
            ),
            (
                "It's $user's preference, not $admin's.",
                "It's {{ user|format() }}'s preference, not {{ admin|format() }}'s.",
            ),
            (
                "Apply $user.profile.theme's variant to the page.",
                "Apply {{ user.profile.theme|format() }}'s variant to the page.",
            ),
        ],
        ids=["single_possessive", "two_possessives", "dotted_path_possessive"],
    )
    def test_dollar_sigil_interpolates_through_possessive_apostrophe(self, template: str, expected: str):
        """`$var's` (possessive) must interpolate `$var` — the zero-space adjacency to `'`
        is natural prose, not a shell-style `$foo 'arg'` construct (which requires a space
        before the quote and stays blocked).
        """
        assert preprocess_template(template) == expected

    def test_empty_template(self):
        """Test empty template string."""
        template = ""
        result = preprocess_template(template)
        assert result == ""

    # =========================================================================
    # CSS at-rule strict-rule violations — each raises (escape with `@@` to opt out).
    # =========================================================================

    @pytest.mark.parametrize(
        ("template", "expected_sigil_and_identifier"),
        [
            ("@media (max-width: 820px) { color: red; }", "@media"),
            ("@supports (display: grid) { color: red; }", "@supports"),
            ('@import "reset.css";', "@import"),
            ('@charset "UTF-8";', "@charset"),
            ('@namespace svg "http://www.w3.org/2000/svg";', "@namespace"),
            ("@keyframes spin { from { opacity: 0; } to { opacity: 1; } }", "@keyframes"),
            ("@page { margin: 1in; }", "@page"),
            ("@layer reset { color: red; }", "@layer"),
            ("@container (width > 400px) { color: red; }", "@container"),
            # Hyphenated names and dash arguments: the validator captures only the leading
            # `@` + identifier, stopping at the hyphen as the rewriter does.
            ("@property --my-color { syntax: '<color>'; inherits: false; }", "@property"),
            ("@counter-style thumbs { system: cyclic; }", "@counter"),
            ("@color-profile --swop5c { src: url('x.icc'); }", "@color"),
            ("@view-transition { navigation: auto; }", "@view"),
        ],
        ids=[
            "media",
            "supports",
            "import_string",
            "charset",
            "namespace",
            "keyframes",
            "page",
            "layer_named",
            "container",
            "property",
            "counter-style",
            "color-profile",
            "view-transition",
        ],
    )
    def test_css_at_rule_raises_when_keyword_is_declared_input(self, template: str, expected_sigil_and_identifier: str):
        """CSS at-rules are inline `@` candidates — when the at-rule keyword (`media`,
        `keyframes`, ...) is a declared input of the surrounding pipe, the validator treats
        it as a real typo and raises. Authors escape with `@@` to opt out (see the
        `*_escaped_pass_through` rows of `test_rewrites_sigils`).
        """
        identifier = expected_sigil_and_identifier.lstrip("@")
        with pytest.raises(TemplateSigilSyntaxError) as exc_info:
            preprocess_template(template, declared_inputs={identifier})
        error_message = str(exc_info.value)
        assert "line 1" in error_message
        assert expected_sigil_and_identifier in error_message

    def test_full_style_block_raises_when_keyword_is_declared_input(self):
        """When `media` is a declared input of the pipe, an inline `@media` at-rule in a
        <style> block is treated as a real typo and raises.
        """
        template = """<style>
  .page { padding: 32px; }
  @media (max-width: 820px) {
    .page { padding: 24px; }
  }
  @supports (display: grid) {
    .grid { display: grid; }
  }
</style>"""
        with pytest.raises(TemplateSigilSyntaxError) as exc_info:
            preprocess_template(template, declared_inputs={"media"})
        error_message = str(exc_info.value)
        assert "line 3" in error_message
        assert "@media" in error_message
        assert "@@" in error_message  # escape hint must be present

    def test_full_style_block_escaped_pass_through(self):
        """Authors escape every CSS at-rule in a <style> block with `@@` to opt out of
        strict-rule enforcement; the doubled sigils restore to literal `@` and nothing
        is rewritten as a Pipelex sigil.
        """
        template = """<style>
  .page { padding: 32px; }
  @@media (max-width: 820px) {
    .page { padding: 24px; }
  }
  @@supports (display: grid) {
    .grid { display: grid; }
  }
</style>"""
        expected = """<style>
  .page { padding: 32px; }
  @media (max-width: 820px) {
    .page { padding: 24px; }
  }
  @supports (display: grid) {
    .grid { display: grid; }
  }
</style>"""
        assert preprocess_template(template) == expected

    # =========================================================================
    # Code-shape lookahead must not leak across newlines.
    # The trailing `(?![ \t]*[({\"'])` guard is same-line only: it blocks inline
    # constructs like `$foo(...)` but must NOT suppress `$var` when the *next*
    # line happens to start with `{`, `(`, `"`, or `'`.
    # =========================================================================

    @pytest.mark.parametrize(
        ("template", "expected"),
        [
            (
                "Value: $price\n{{ extra }}",
                "Value: {{ price|format() }}\n{{ extra }}",
            ),
            (
                "foo: $name\n'hello'",
                "foo: {{ name|format() }}\n'hello'",
            ),
            (
                "Hello $user\n  (parens)",
                "Hello {{ user|format() }}\n  (parens)",
            ),
            (
                'Hello $user\n  "quoted"',
                'Hello {{ user|format() }}\n  "quoted"',
            ),
            (
                "first $a\nsecond $b\n{ braces }",
                "first {{ a|format() }}\nsecond {{ b|format() }}\n{ braces }",
            ),
        ],
        ids=[
            "next_line_jinja_brace",
            "next_line_single_quote",
            "next_line_paren",
            "next_line_double_quote",
            "two_dollars_then_brace_line",
        ],
    )
    def test_dollar_at_eol_before_code_shape_opener_on_next_line(self, template: str, expected: str):
        """`$var` ending a line must still be rewritten when the following line
        starts with a code-shape opener. The same-line code-shape guard must not
        leak across the newline.
        """
        assert preprocess_template(template) == expected

    @pytest.mark.parametrize(
        ("template", "expected"),
        [
            ("result is $value)", "result is {{ value|format() }})"),
            ("items: $list]", "items: {{ list|format() }}]"),
            ("end of $section}", "end of {{ section|format() }}}"),
        ],
        ids=[
            "closing_paren",
            "closing_bracket",
            "closing_brace",
        ],
    )
    def test_dollar_followed_by_closing_delimiter_rewrites(self, template: str, expected: str):
        """Closing delimiters (`)`, `]`, `}`) are not code-shape openers. `$var`
        immediately before them must rewrite — they are natural punctuation
        closing a parenthetical phrase, not a function call or string.
        """
        assert preprocess_template(template) == expected

    # =========================================================================
    # Unicode whitespace contract — both sigil patterns recognize ASCII space/tab
    # only. NBSP (U+00A0), EM SPACE (U+2003) and friends are treated as opaque
    # text, not whitespace. These tests lock in that intentional contract.
    # =========================================================================

    @pytest.mark.parametrize(
        ("template", "expected"),
        [
            ('$foo\xa0"bar"', '{{ foo|format() }}\xa0"bar"'),
            ('$foo "bar"', '{{ foo|format() }} "bar"'),
            ("$foo\xa0'bar'", "{{ foo|format() }}\xa0'bar'"),
        ],
        ids=["nbsp_before_dquote", "em_space_before_dquote", "nbsp_before_squote"],
    )
    def test_dollar_code_shape_guard_is_ascii_whitespace_only(self, template: str, expected: str):
        r"""The `$` trailing code-shape guard `(?![ \t]+[({\"'])` matches ASCII space/tab only.
        Non-ASCII whitespace (NBSP, EM SPACE) is not treated as a separator, so
        `$foo<NBSP>"bar"` interpolates `$foo` — consistent with natural-prose interpretation
        of non-ASCII whitespace as opaque text.
        """
        assert preprocess_template(template) == expected

    @pytest.mark.parametrize(
        "template",
        [
            "\xa0@var\n",
            "@var\xa0\n",
            " @var\n",
        ],
        ids=["nbsp_leading", "nbsp_trailing", "em_space_leading"],
    )
    def test_at_sigil_line_bounded_pattern_is_ascii_whitespace_only(self, template: str):
        """`_AT_SIGIL_PATTERN` accepts ASCII space/tab only for leading/trailing whitespace.
        Lines padded with non-ASCII whitespace are NOT recognized as line-bounded `@var`
        and pass through unchanged (no rewrite, no error when `declared_inputs is None`).
        """
        assert preprocess_template(template) == template

    def test_at_validator_flags_non_ascii_whitespace_indentation(self):
        """When `@var` is alone on a line but padded with non-ASCII whitespace (e.g. NBSP
        from rich-text copy-paste) and `var` is a declared input, the validator must emit
        a clear error pointing at the whitespace problem — not the misleading "must appear
        alone on its own line" message (the line IS alone, just padded with non-ASCII
        whitespace).
        """
        template = "\xa0@var\xa0"
        with pytest.raises(TemplateSigilSyntaxError) as exc_info:
            preprocess_template(template, declared_inputs={"var"})
        error_message = str(exc_info.value)
        assert "non-ASCII whitespace" in error_message
        assert "@var" in error_message
        assert "line 1" in error_message

    # =========================================================================
    # Escape sequences: @@ → literal @, $$ → literal $
    # =========================================================================

    def test_rewrite_template_sigils_is_not_idempotent_for_escaped_literals(self):
        """`rewrite_template_sigils` must be applied exactly once per authored template — it is
        NOT idempotent for escaped literals. `$$var` collapses to a literal `$var` on the first
        pass, which a second pass would (wrongly) interpolate. This pins the contract that makes
        "preprocess once, store authored source" mandatory: callers must never re-feed
        already-preprocessed output back through the rewriter (see PipeCompose template mode).
        """
        once = rewrite_template_sigils("Use $$var here.")
        assert once == "Use $var here."
        twice = rewrite_template_sigils(once)
        assert twice == "Use {{ var|format() }} here."
        assert once != twice, "escaped-literal rewrite is not idempotent — preprocess exactly once"

    def test_triple_at_raises_when_var_is_declared_input(self):
        """`@@@var` post-sentinel becomes literal `@` + `@var`; the `@var` is no longer alone
        on its line (the sentinel-substituted `@` sits in front of it). When `var` is a
        declared input, the validator treats this as a real typo and raises. Authors who
        want literal `@` followed by an interpolated `@var` must move the variable onto its
        own line.
        """
        template = "@@@var"
        with pytest.raises(TemplateSigilSyntaxError) as exc_info:
            preprocess_template(template, declared_inputs={"var"})
        error_message = str(exc_info.value)
        assert "@var" in error_message
        assert "line 1" in error_message

    # =========================================================================
    # Strict line-bounded `@` sigil contract — alone-on-line success cases
    # (Phase 2 contract: `@var` and `@?var` are valid only when alone on their line.
    # Leading and trailing whitespace is preserved through the rewrite so templates
    # embedded in indented YAML/TOML blocks survive a round-trip.)
    # =========================================================================

    @pytest.mark.parametrize(
        ("template", "expected"),
        [
            ("@var", '{{ var|tag("var") }}'),
            ("@?var", '{% if var %}{{ var|tag("var") }}{% endif %}'),
            ("@user.profile.bio", '{{ user.profile.bio|tag("user.profile.bio") }}'),
            ("@_private_var", '{{ _private_var|tag("_private_var") }}'),
            ("    @indented_var", '    {{ indented_var|tag("indented_var") }}'),
            ("@var\t", '{{ var|tag("var") }}\t'),
            (
                "\t@?indented_optional",
                '\t{% if indented_optional %}{{ indented_optional|tag("indented_optional") }}{% endif %}',
            ),
            (
                "Line before\n    @middle\nLine after",
                'Line before\n    {{ middle|tag("middle") }}\nLine after',
            ),
        ],
        ids=[
            "bare_at_var",
            "bare_optional_at_var",
            "dotted_at_var",
            "underscore_prefixed_at_var",
            "indented_at_var",
            "trailing_tab_at_var",
            "tab_indented_optional_at_var",
            "indented_at_var_in_block",
        ],
    )
    def test_strict_line_at_sigil_success(self, template: str, expected: str):
        """Alone-on-line @ / @? sigils (with optional leading/trailing whitespace)
        rewrite correctly; whitespace is preserved.
        """
        assert preprocess_template(template) == expected

    @pytest.mark.parametrize(
        ("template", "expected"),
        [
            (
                "Header\r\n@payload\r\nFooter",
                'Header\n{{ payload|tag("payload") }}\nFooter',
            ),
            (
                "@only_var\r\n",
                '{{ only_var|tag("only_var") }}\n',
            ),
            (
                "Old Mac\r@payload\rEnd",
                'Old Mac\n{{ payload|tag("payload") }}\nEnd',
            ),
        ],
        ids=["crlf_surrounded", "crlf_terminated", "cr_only_old_mac"],
    )
    def test_strict_line_at_sigil_handles_crlf_and_cr_line_endings(self, template: str, expected: str):
        r"""Lines terminated with `\r\n` (Windows) or `\r` (classic Mac) must not be misread as
        inline candidates. Line endings are normalized to `\n` at the top of the preprocessor,
        so the alone-on-line sigil rewrites correctly and the validator does not raise. The
        normalized `\n`-only output is what downstream Jinja rendering sees.
        """
        assert preprocess_template(template) == expected

    # =========================================================================
    # Strict line-bounded `@` sigil contract — error cases (raises)
    # =========================================================================

    @pytest.mark.parametrize(
        ("template", "expected_line", "expected_sigil", "expected_identifier"),
        [
            # Inline mid-sentence
            ("Extract from @invoice_text. Done.", 1, "@", "invoice_text"),
            # Inline trailing punctuation
            ("@var.", 1, "@", "var"),
            ("@var,", 1, "@", "var"),
            ("@var!", 1, "@", "var"),
            ("@var?", 1, "@", "var"),
            ("@var;", 1, "@", "var"),
            ("@var:", 1, "@", "var"),
            # Inline parenthetical / bracketed
            ("(@var)", 1, "@", "var"),
            ("[@var]", 1, "@", "var"),
            # Multiple sigils per line
            ("@a @b", 1, "@", "a"),
            ("@a $b", 1, "@", "a"),
            ("$b @a", 1, "@", "a"),
            # Word-adjacent (space before — not email)
            ("Word @var", 1, "@", "var"),
            ("@var Word", 1, "@", "var"),
            # Optional sigil inline
            ("Hello @?notes", 1, "@?", "notes"),
            # CSS at-rules — no longer pass-through
            ("@media (max-width: 820px) {", 1, "@", "media"),
            ('@font-face { font-family: "X"; }', 1, "@", "font"),
            ('@import url("reset.css");', 1, "@", "import"),
            ("@keyframes spin { from { opacity: 0; } }", 1, "@", "keyframes"),
            # Code constructs (`@Override` alone on its line IS a valid sigil — authors who want
            # a literal Java/Python decorator must escape with `@@Override`. Only the inline
            # shape `@deprecated def foo():` raises.)
            ("@deprecated def foo():", 1, "@", "deprecated"),
            # Multi-line: first error reported, with correct 1-based line number
            ("OK line\nbroken @var line\nanother line", 2, "@", "var"),
        ],
    )
    def test_strict_line_at_sigil_raises(
        self,
        template: str,
        expected_line: int,
        expected_sigil: str,
        expected_identifier: str,
    ):
        """Inline / non-alone @ or @? sigils raise TemplateSigilSyntaxError with a
        message that names the line, the offending span, and a migration hint —
        but only when the candidate's root identifier is a declared input of the pipe.
        Each parametrized case passes the identifier as `declared_inputs` to lock in
        the strict-rule behavior.
        """
        with pytest.raises(TemplateSigilSyntaxError) as exc_info:
            preprocess_template(template, declared_inputs={expected_identifier})
        error_message = str(exc_info.value)
        offending_span = f"{expected_sigil}{expected_identifier}"
        # Line number must be present and correctly 1-based
        assert f"line {expected_line}" in error_message
        # Offending span (sigil + identifier) must be quoted somewhere in the message
        assert offending_span in error_message
        # Migration hints — both alternatives must be visible to the author
        assert f"${expected_identifier}" in error_message  # inline-value migration
        assert "@@" in error_message  # literal-escape hint

    # =========================================================================
    # Word-adjacent `@` is not a candidate sigil — silent pass-through
    # =========================================================================

    @pytest.mark.parametrize(
        "template",
        [
            "someone@example.com",
            "hello@pipelex.com",
            "Send to noreply@anthropic.com immediately.",
            "prefix@suffix",
            "Contact us at hello@pipelex.com for help.",
        ],
        ids=[
            "bare_email",
            "domain_email",
            "email_in_sentence",
            "letters_around_at",
            "email_in_help_sentence",
        ],
    )
    def test_word_adjacent_at_silent_pass_through(self, template: str):
        """`@` preceded by a word character (emails, prose hashtags) is not a candidate
        sigil and passes through silently — never raises, never rewrites.
        """
        assert preprocess_template(template) == template

    # =========================================================================
    # Word-adjacent `$` is not a candidate sigil — silent pass-through
    # =========================================================================

    @pytest.mark.parametrize(
        "template",
        [
            "micro$oft is a company",
            "user$host.com",
            "P@ssw$rd123",
            "a$b$c",
        ],
        ids=[
            "mid_word_letters",
            "mid_word_with_dot",
            "mid_word_after_at",
            "back_to_back_mid_word",
        ],
    )
    def test_word_adjacent_dollar_pass_through(self, template: str):
        """`$` preceded by a word character must not be rewritten — the word-boundary
        lookbehind on the `$` arm prevents mid-word substitution.
        """
        assert preprocess_template(template) == template

    # =========================================================================
    # Declared-inputs gating — inline `@<ident>` only raises when `<ident>` is a
    # declared input of the pipe; CSS at-rules and code decorators pass through
    # silently when they don't collide with a declared input.
    # =========================================================================

    @pytest.mark.parametrize(
        "template",
        [
            "@media (max-width: 820px) { color: red; }",
            '@import "reset.css";',
            "@keyframes spin { from { opacity: 0; } }",
            '@font-face { font-family: "X"; }',
            "@deprecated def foo():",
            "Use @Override in Java decorators.",
            "<style>@media (max-width: 820px) { color: red; }</style>",
        ],
        ids=[
            "css_media",
            "css_import",
            "css_keyframes",
            "css_font_face",
            "python_decorator",
            "java_decorator_inline",
            "css_inside_html",
        ],
    )
    def test_inline_at_passes_through_when_declared_inputs_omitted(self, template: str):
        """Without a `declared_inputs` kwarg, the validator is skipped — inline `@<ident>`
        candidates pass through silently. This is the default for callers that don't have
        an inputs context (base TemplateBlueprint, ConstructBlueprint discovery).
        """
        assert preprocess_template(template) == template

    @pytest.mark.parametrize(
        "template",
        [
            "@media (max-width: 820px) { color: red; }",
            '@import "reset.css";',
            "@keyframes spin { from { opacity: 0; } }",
            '@font-face { font-family: "X"; }',
            "@deprecated def foo():",
            "Use @Override in Java decorators.",
        ],
        ids=[
            "css_media",
            "css_import",
            "css_keyframes",
            "css_font_face",
            "python_decorator",
            "java_decorator_inline",
        ],
    )
    def test_inline_at_passes_through_when_declared_inputs_empty(self, template: str):
        """With `declared_inputs=set()`, no candidate can match — inline `@<ident>` passes
        through silently. Mirrors a pipe that declares no inputs at all.
        """
        assert preprocess_template(template, declared_inputs=set()) == template

    @pytest.mark.parametrize(
        "template",
        [
            "@media (max-width: 820px) { color: red; }",
            '@import "reset.css";',
            "@deprecated def foo():",
            "Use @Override in Java decorators.",
        ],
        ids=["css_media", "css_import", "python_decorator", "java_decorator_inline"],
    )
    def test_inline_at_passes_through_when_no_input_matches(self, template: str):
        """With `declared_inputs={"other_var"}`, no candidate's root matches — inline
        `@<ident>` passes through silently.
        """
        assert preprocess_template(template, declared_inputs={"other_var"}) == template

    def test_inline_at_with_dotted_path_raises_when_root_is_declared_input(self):
        """The gate matches on the root segment of a dotted identifier — `@user.profile.bio`
        with `declared_inputs={"user"}` raises (root `user` matches).
        """
        template = "Inline @user.profile.bio reference"
        with pytest.raises(TemplateSigilSyntaxError) as exc_info:
            preprocess_template(template, declared_inputs={"user"})
        error_message = str(exc_info.value)
        assert "@user.profile.bio" in error_message

    def test_inline_at_with_dotted_path_passes_when_only_inner_segment_declared(self):
        """The gate is on the root segment only — `@user.profile.bio` with
        `declared_inputs={"profile"}` passes through (root `user` is not declared).
        """
        template = "Inline @user.profile.bio reference"
        assert preprocess_template(template, declared_inputs={"profile"}) == template

    @pytest.mark.parametrize(
        ("template", "declared_inputs", "expected_match"),
        [
            (
                "<style>@media (max-width: 768px) { color: @user.color; }</style>",
                {"user"},
                "@user.color",
            ),
            (
                "@font-face { src: @logo.url; }",
                {"logo"},
                "@logo.url",
            ),
            (
                "@deprecated and also @invoice_text inline",
                {"invoice_text"},
                "@invoice_text",
            ),
        ],
        ids=["media_then_user", "fontface_then_logo", "decorator_then_input"],
    )
    def test_inline_at_raises_on_later_candidate_when_earlier_candidate_is_not_input(
        self,
        template: str,
        declared_inputs: set[str],
        expected_match: str,
    ):
        """A non-input `@xxx` (CSS at-rule or decorator) earlier on the line must not
        mask a later declared-input `@<ident>` collision. The validator must inspect
        every candidate on the line, not just the first one.
        """
        with pytest.raises(TemplateSigilSyntaxError) as exc_info:
            preprocess_template(template, declared_inputs=declared_inputs)
        error_message = str(exc_info.value)
        assert expected_match in error_message

    @pytest.mark.parametrize(
        ("template", "expected", "declared_inputs"),
        [
            ("@invoice_text", '{{ invoice_text|tag("invoice_text") }}', set[str]()),
            ("@invoice_text", '{{ invoice_text|tag("invoice_text") }}', {"invoice_text"}),
            ("@invoice_text", '{{ invoice_text|tag("invoice_text") }}', {"other_var"}),
            (
                "@?optional_field",
                '{% if optional_field %}{{ optional_field|tag("optional_field") }}{% endif %}',
                {"optional_field"},
            ),
        ],
        ids=[
            "empty_inputs",
            "input_matches",
            "input_does_not_match",
            "optional_with_match",
        ],
    )
    def test_alone_on_line_rewrites_regardless_of_declared_inputs(self, template: str, expected: str, declared_inputs: set[str]):
        """The line-bounded rewriter is inputs-agnostic: `@var` alone on its own line
        rewrites under any `declared_inputs` value. Only the inline-candidate validator
        is gated.
        """
        assert preprocess_template(template, declared_inputs=declared_inputs) == expected

    def test_validator_skips_non_declared_candidates_then_raises_on_declared_one(self):
        """When a line contains multiple inline `@` candidates, the validator must
        iterate past non-declared ones (e.g. CSS at-rules) and raise only when it
        reaches a candidate whose root identifier is a declared input.
        """
        template = "@media (max-width: 820px) { color: red; } @invoice_text inline here"
        with pytest.raises(TemplateSigilSyntaxError) as exc_info:
            preprocess_template(template, declared_inputs={"invoice_text"})
        error_message = str(exc_info.value)
        assert "@invoice_text" in error_message
        assert "@media" not in error_message
        assert "line 1" in error_message

    def test_at_var_with_trailing_dot_falls_through_to_inline_validator(self):
        r"""`@var.` on its own line is NOT matched by the line-bounded `@` pattern (the
        trailing dot breaks `^([ \t]*)(@\??)<ident>([ \t]*)$`), so it falls through to
        the inline-candidate validator. When `var` is in `declared_inputs`, the validator
        raises — locking in the "pattern misses → validator catches" fall-through. Without
        `declared_inputs`, the same input passes through unchanged.
        """
        template = "@var."
        # Without declared_inputs: validator skipped, line-bounded pattern misses, pass-through.
        assert preprocess_template(template) == template
        # With declared_inputs={"var"}: inline validator raises.
        with pytest.raises(TemplateSigilSyntaxError) as exc_info:
            preprocess_template(template, declared_inputs={"var"})
        error_message = str(exc_info.value)
        assert "@var" in error_message
        assert "line 1" in error_message

    # =========================================================================
    # Adjacent `@` and `$` sigils on the same line
    # =========================================================================

    @pytest.mark.parametrize(
        ("template", "expected"),
        [
            ("@$foo", "@{{ foo|format() }}"),
            ("@?$foo", "@?{{ foo|format() }}"),
            ("hello@$world", "hello@{{ world|format() }}"),
            ("prefix @$bar suffix", "prefix @{{ bar|format() }} suffix"),
        ],
        ids=[
            "at_then_dollar_bare",
            "optional_at_then_dollar_bare",
            "word_at_then_dollar",
            "at_then_dollar_in_sentence",
        ],
    )
    def test_at_then_dollar_adjacency_rewrites_inline_dollar(self, template: str, expected: str):
        """`@` (or `@?`) followed immediately by `$<ident>` is not a candidate (the next
        char isn't an identifier start), but the `$<ident>` rewrites because the preceding
        `@` / `?` is not a word character — the `$` lookbehind passes.
        """
        assert preprocess_template(template) == expected

    @pytest.mark.parametrize(
        ("template", "expected_sigil", "expected_identifier"),
        [
            ("$@foo", "@", "foo"),
            ("$@?foo", "@?", "foo"),
            ("$@invoice_text.", "@", "invoice_text"),
        ],
        ids=[
            "dollar_then_at_bare",
            "dollar_then_optional_at_bare",
            "dollar_then_at_with_trailing_dot",
        ],
    )
    def test_dollar_then_at_adjacency_raises_when_at_ident_is_declared(
        self,
        template: str,
        expected_sigil: str,
        expected_identifier: str,
    ):
        """`$@<ident>` / `$@?<ident>`: the leading `$` has no identifier so it doesn't
        substitute, but the `@`/`@?` candidate fires because `$` is non-word. The line
        isn't alone-on-line, so the validator raises when the identifier is declared.
        """
        with pytest.raises(TemplateSigilSyntaxError) as exc_info:
            preprocess_template(template, declared_inputs={expected_identifier})
        error_message = str(exc_info.value)
        assert f"{expected_sigil}{expected_identifier}" in error_message
        assert f"${expected_identifier}" in error_message
        assert "@@" in error_message
        assert "line 1" in error_message

    @pytest.mark.parametrize(
        "template",
        ["$@foo", "$@?foo", "$@invoice_text."],
        ids=[
            "dollar_then_at_bare",
            "dollar_then_optional_at_bare",
            "dollar_then_at_with_trailing_dot",
        ],
    )
    def test_dollar_then_at_adjacency_passes_through_when_not_declared(self, template: str):
        """Same `$@<ident>` shape with no `declared_inputs` → silent pass-through. The
        validator is skipped and the rewriter finds no match for either sigil.
        """
        assert preprocess_template(template) == template

    @pytest.mark.parametrize(
        ("template", "expected_identifier"),
        [
            ("@world$", "world"),
            ("@invoice_text$", "invoice_text"),
        ],
        ids=["at_ident_trailing_dollar", "at_long_ident_trailing_dollar"],
    )
    def test_at_ident_with_trailing_dollar_raises_when_declared(
        self,
        template: str,
        expected_identifier: str,
    ):
        """`@<ident>$` — `@<ident>` is an inline candidate; the trailing `$` keeps the
        line from matching the alone-on-line pattern. Raises when the identifier is a
        declared input.
        """
        with pytest.raises(TemplateSigilSyntaxError) as exc_info:
            preprocess_template(template, declared_inputs={expected_identifier})
        error_message = str(exc_info.value)
        assert f"@{expected_identifier}" in error_message
        assert f"${expected_identifier}" in error_message
        assert "@@" in error_message
        assert "line 1" in error_message

    @pytest.mark.parametrize(
        "template",
        ["@world$", "@invoice_text$"],
        ids=["at_ident_trailing_dollar", "at_long_ident_trailing_dollar"],
    )
    def test_at_ident_with_trailing_dollar_passes_through_when_not_declared(self, template: str):
        """Same `@<ident>$` shape with no `declared_inputs` → silent pass-through."""
        assert preprocess_template(template) == template

    def test_escaped_at_then_dollar_rewrites_inline_dollar(self):
        """`@@$foo` — `@@` becomes literal `@` (via sentinel), and `$foo` still rewrites
        because the sentinel boundary is non-word so the `$` lookbehind passes.
        """
        assert preprocess_template("@@$foo") == "@{{ foo|format() }}"

    def test_escaped_dollar_then_at_still_raises_when_declared(self):
        """`$$@foo` — `$$` becomes a sentinel, but `@foo` is still an inline candidate
        after the sentinel boundary, so the validator raises when `foo` is declared.
        """
        with pytest.raises(TemplateSigilSyntaxError) as exc_info:
            preprocess_template("$$@foo", declared_inputs={"foo"})
        error_message = str(exc_info.value)
        assert "@foo" in error_message
        assert "$foo" in error_message
        assert "@@" in error_message
        assert "line 1" in error_message

    def test_escaped_dollar_then_at_passes_through_when_not_declared(self):
        """`$$@foo` without `declared_inputs` → `$@foo` (sentinel restored, no validation)."""
        assert preprocess_template("$$@foo") == "$@foo"
