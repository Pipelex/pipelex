"""Which reads of a field of an item that may be missing a template leaves unguarded."""

import pytest

from pipelex.tools.jinja2.jinja2_item_guards import detect_unguarded_item_reads
from pipelex.tools.jinja2.template_category import TemplateCategory


def _unguarded_paths(*, template_source: str) -> list[str]:
    findings = detect_unguarded_item_reads(template_category=TemplateCategory.LLM_PROMPT, template_source=template_source, list_variable_names={"vs"})
    return [finding.path for finding in findings]


class TestJinja2ItemGuards:
    @pytest.mark.parametrize(
        "template_source",
        [
            "{% for v in vs %}{% if x or v %}{{ v.a }}{% endif %}{% endfor %}",
            "{% for v in vs %}{% if x or v %}{{ (x or v).a }}{% endif %}{% endfor %}",
            "{% for v in vs %}{% if not v %}{{ v.a }}{% endif %}{% endfor %}",
            "{% for v in vs %}{{ v.a }}{% endfor %}",
            "{{ vs[0].a }}",
            "{{ vs|map(attribute='a')|join }}",
            "{% if v0 %}{% endif %}{{ (vs|first).a }}",
            "{% for v in vs %}{% if v %}x{% else %}{{ v.a }}{% endif %}{% endfor %}",
            "{% set f = vs[0] %}{% if vs[0] %}{% endif %}{{ f.a }}",
            "{% for r in vs|batch(2) %}{% for v in r %}{{ v['a'] }}{% endfor %}{% endfor %}",
            "{% for v in vs %}{% if v or 1 %}{{ v.a }}{% endif %}{% endfor %}",
            "{% for v in vs %}{% if v.a %}{% endif %}{% endfor %}",
            "{% for v in vs if v %}{{ v.a }}{% endfor %}{% for v in vs %}{{ v.a }}{% endfor %}",
            "{% for v in vs %}{% if v %}{% set v = vs[1] %}{{ v.a }}{% endif %}{% endfor %}",
            "{% if x %}{% set f = vs[0] %}{% else %}{% set f = 'a' %}{% endif %}{{ f.a }}",
            "{% for v in vs %}{% if loop.previtem %}{{ loop.nextitem.a }}{% endif %}{% endfor %}",
            "{{ vs|selectattr('a')|list }}",
            "{{ vs|sort(attribute='a')|first }}",
            "{% for g in vs|groupby('a') %}{% endfor %}",
            "{% for v in vs.items %}{{ v.a }}{% endfor %}",
            "{{ (vs|list)[0].a }}",
            "{{ vs[1:][0].a }}",
            "{% for v in vs %}{{ v.a if v is defined else '' }}{% endfor %}",
            "{% macro m(q) %}{{ vs[0].a }}{% endmacro %}{{ m(1) }}",
            "{% with f = vs[0] %}{{ f.a }}{% endwith %}",
            "{% for v in vs %}{{ (v and x).a }}{% endfor %}",
        ],
    )
    def test_a_read_no_guard_covers_is_found(self, template_source: str):
        assert _unguarded_paths(template_source=template_source)

    @pytest.mark.parametrize(
        "template_source",
        [
            "{% for v in vs %}{% if v %}{{ v.a }}{% else %}{{ v }}{% endif %}{% endfor %}",
            "{% for v in vs if v %}{{ v.a }}{% endfor %}",
            "{% for v in vs|select %}{{ v.a }}{% endfor %}",
            "{{ vs|select|map(attribute='a')|join }}",
            "{{ vs|length }}{{ vs|select|list|length }}",
            "{% if vs[0] %}{{ vs[0].a }}{% endif %}",
            "{{ vs[0].a if vs[0] else '' }}",
            "{% for v in vs %}{% if v and v.a %}{{ v.a.b }}{% endif %}{% endfor %}",
            "{% for vs in xs %}{{ vs.a }}{% endfor %}",
            "{% set f = vs|select|first %}{{ f.a }}",
            "{% for v in vs %}{% if loop.previtem %}{{ loop.previtem.a }}{% endif %}{{ loop.index }}{% endfor %}",
            "{{ (vs[0] or other).a }}",
            "{% for v in vs %}{% if v %}{% for w in v.ws %}{{ w.b }}{% endfor %}{% endif %}{% endfor %}",
            "{{ vs|tag('vs') }}",
            "{{ (vs|first|default(o, true)).a }}",
            "{% set f = vs[0] %}{% if f %}{{ f.a }}{% endif %}",
            "{% for v in vs %}{% if v %}{% set c = v %}{{ c.a }}{% endif %}{% endfor %}",
        ],
    )
    def test_a_guarded_read_is_accepted(self, template_source: str):
        assert _unguarded_paths(template_source=template_source) == []

    def test_a_finding_names_the_read_and_the_item_to_guard(self):
        source = "{% for v in vs %}{{ v.caption }}{% endfor %}{{ vs | map(attribute='caption') | join }}"

        findings = detect_unguarded_item_reads(template_category=TemplateCategory.LLM_PROMPT, template_source=source, list_variable_names={"vs"})

        loop_read, filter_read = findings
        assert (loop_read.variable_name, loop_read.path, loop_read.item) == ("vs", "v.caption", "v")
        assert (filter_read.variable_name, filter_read.item) == ("vs", None)
