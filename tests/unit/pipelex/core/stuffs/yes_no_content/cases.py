class YesNoContentCases:
    # Input content
    SAMPLE_TRUE = True
    SAMPLE_FALSE = False

    # Expected outputs for render methods
    EXPECTED_RENDERED_PLAIN_TRUE = "yes"
    EXPECTED_RENDERED_PLAIN_FALSE = "no"
    EXPECTED_RENDERED_MARKDOWN_TRUE = "yes"
    EXPECTED_RENDERED_MARKDOWN_FALSE = "no"
    EXPECTED_RENDERED_HTML_TRUE = "yes"
    EXPECTED_RENDERED_HTML_FALSE = "no"
    EXPECTED_RENDERED_JSON_TRUE = '{"yes_no": true}'
    EXPECTED_RENDERED_JSON_FALSE = '{"yes_no": false}'

    # Expected short_desc
    EXPECTED_SHORT_DESC_TRUE = "a yes/no answer (yes)"
    EXPECTED_SHORT_DESC_FALSE = "a yes/no answer (no)"

    # The field description is the LLM-facing generation contract.
    EXPECTED_FIELD_DESCRIPTION = "Whether the answer is yes (true) or no (false)."
