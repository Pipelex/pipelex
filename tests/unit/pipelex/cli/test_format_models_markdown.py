"""Unit tests for the models command markdown formatter."""

from __future__ import annotations

from typing import Any, ClassVar

import pytest

from pipelex.cogt.models.model_listing import format_models_markdown


class TestFormatModelsMarkdown:
    """Tests for format_models_markdown output."""

    _FULL_RESULT: ClassVar[dict[str, Any]] = {
        "success": True,
        "presets": {
            "llm": [
                {"name": "writing-creative", "description": "Creative writing"},
                {"name": "engineering-code"},
            ],
            "img_gen": [{"name": "gen-image", "description": "Image generation"}],
            "extract": [],
            "search": [],
        },
        "aliases": {
            "llm": {"fast": "gpt4o-mini", "smart": "claude-sonnet"},
            "img_gen": {},
            "extract": {},
            "search": {},
        },
        "waterfalls": {
            "llm": {"robust": ["gpt4o", "claude-sonnet", "gemini"]},
            "img_gen": {},
            "extract": {},
            "search": {},
        },
    }

    def test_output_starts_with_heading(self) -> None:
        """Output should start with the main heading."""
        output = format_models_markdown(self._FULL_RESULT)
        assert output.startswith("# Available Models")

    @pytest.mark.parametrize(
        "expected_line",
        [
            pytest.param("## LLM", id="llm_category_present"),
            pytest.param("- $writing-creative: Creative writing", id="preset_with_description_uses_sigil"),
            pytest.param("- $engineering-code", id="preset_without_description_uses_sigil"),
            pytest.param("- @fast \u2192 gpt4o-mini", id="aliases_use_sigil_and_arrow"),
            pytest.param("- ~robust: gpt4o \u2192 claude-sonnet \u2192 gemini", id="waterfalls_use_sigil_and_chain"),
            pytest.param("## Image Generation", id="img_gen_category_present"),
            pytest.param("- $gen-image: Image generation", id="img_gen_preset_uses_sigil"),
            pytest.param("Presets are the preferred way to specify models", id="presets_description_line"),
            pytest.param("Aliases provide stable names", id="aliases_description_line"),
        ],
    )
    def test_full_result_contains_line(self, expected_line: str) -> None:
        """Every category with data renders as a section, each entry with its sigil, and each subsection with its one-liner."""
        output = format_models_markdown(self._FULL_RESULT)
        assert expected_line in output

    def test_no_bold_markers(self) -> None:
        """Output should not contain bold markdown markers."""
        output = format_models_markdown(self._FULL_RESULT)
        assert "**" not in output

    def test_empty_categories_omitted(self) -> None:
        """Categories with no data should not appear in output."""
        output = format_models_markdown(self._FULL_RESULT)
        assert "## Extract" not in output
        assert "## Search" not in output

    def test_all_empty_produces_heading_only(self) -> None:
        """Result with all empty sections should produce only the heading."""
        empty_result: dict[str, Any] = {
            "presets": {"llm": [], "img_gen": [], "extract": [], "search": []},
            "aliases": {"llm": {}, "img_gen": {}, "extract": {}, "search": {}},
            "waterfalls": {"llm": {}, "img_gen": {}, "extract": {}, "search": {}},
        }
        output = format_models_markdown(empty_result)
        assert "# Available Models" in output
        assert "## LLM" not in output

    def test_empty_subsections_omitted_within_category(self) -> None:
        """Within a category, subsections with no data should be omitted."""
        result: dict[str, Any] = {
            "presets": {"llm": [{"name": "only-preset"}]},
            "aliases": {"llm": {}},
            "waterfalls": {"llm": {}},
        }
        output = format_models_markdown(result)
        assert "### Presets" in output
        assert "### Aliases" not in output
        assert "### Waterfalls" not in output
