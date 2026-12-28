import pytest

from pipelex.pipe_operators.shared.template_printed_paths import find_printed_dotted_paths
from pipelex.tools.jinja2.template_category import TemplateCategory


class TestTemplatePrintedPaths:
    @pytest.mark.parametrize(
        ("template_source", "expected"),
        [
            pytest.param("{{ report.cover }}", {"report.cover"}, id="printed-directly"),
            pytest.param("{% if report.cover %}yes{% endif %}", set[str](), id="only-asked-about"),
            pytest.param("{% set first = report.cover %}{% set second = first %}{{ second }}", {"report.cover"}, id="through-two-names"),
            pytest.param(
                "{% macro show(third) %}{{ third }}{% endmacro %}{% with second = report.cover %}{{ show(second) }}{% endwith %}",
                {"report.cover"},
                id="through-a-macro-called-with-a-name",
            ),
            pytest.param("{% set a = b %}{% set b = a %}{% set b = report.cover %}{{ a }}", {"report.cover"}, id="names-given-to-each-other"),
            pytest.param("{% set first = report.cover %}{% set second = report.back %}{{ second }}", {"report.back"}, id="a-name-never-printed"),
        ],
    )
    def test_a_path_is_printed_directly_or_through_the_names_the_template_gives_it(self, template_source: str, expected: set[str]) -> None:
        printed = find_printed_dotted_paths(template_source=template_source, input_names={"report"}, template_category=TemplateCategory.LLM_PROMPT)

        assert printed == expected

    def test_a_long_chain_of_names_is_followed_to_its_end_in_either_order(self) -> None:
        links = [f"{{% set name_{index} = name_{index + 1} %}}" for index in range(300)]
        start = "{% set name_300 = report.cover %}"
        for template_source in (start + "".join(reversed(links)), "".join(links) + start):
            printed = find_printed_dotted_paths(
                template_source=template_source + "{{ name_0 }}", input_names={"report"}, template_category=TemplateCategory.LLM_PROMPT
            )
            assert printed == {"report.cover"}
