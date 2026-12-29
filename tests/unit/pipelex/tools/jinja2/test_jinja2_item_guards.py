"""Which reads of a field of an item that may be missing a template leaves unguarded."""

import cProfile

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
            "{{ vs|sum('a') }}",
            "{% for v in vs %}{{ loop['previtem'].a }}{% endfor %}",
            "{% for v in vs.items + xs %}{{ v.a }}{% endfor %}",
            "{% for v in vs %}{% if not v %}{% set w = v %}{% else %}{% set w = v %}{% endif %}{{ w.a }}{% endfor %}",
            "{{ (vs[0]|default(boolean=true, default_value=vs[1])).a }}",
            "{% if x %}{% if vs[0] %}{% set f = vs[0] %}{% endif %}{% endif %}{% if y %}{% set f = vs[0] %}{% endif %}{{ f.a }}",
            "{{ vs|join(', ', 'a') }}",
            "{{ vs|sort(false, false, 'a')|first }}",
            "{{ (vs|max(false, 'a')) }}",
            "{{ vs|map('attr', 'a')|join }}",
            "{% for v in vs %}{{ v|attr('a') }}{% endfor %}",
            "{% for v in vs['items'] %}{{ v.a }}{% endfor %}",
            "{% if vs|random %}{{ (vs|random).a }}{% endif %}",
            "{% if vs[ns|random] %}{{ vs[ns|random].a }}{% endif %}",
            "{% if vs|reject('string')|first %}{{ (vs|reject('mapping')|first).a }}{% endif %}",
            "{% for v in vs %}{% if loop.previtem %}{% for w in vs %}{{ loop.previtem.a }}{% endfor %}{% endif %}{% endfor %}",
            "{{ (vs[0]|default(o, false)).a }}",
            "{{ (vs[0]|default(o, boolean=x)).a }}",
            "{{ (o|default(vs[0], true)).a }}",
            "{% for v in vs %}{% if not (v and x) %}{% else %}{% endif %}{{ v.a }}{% endfor %}",
            "{% for v in vs %}{% if not v or x %}{{ v.a }}{% endif %}{% endfor %}",
            "{% set lead, backup = vs %}{{ lead.a }}",
            "{% for v, w in vs|batch(2) %}{% if v %}{{ w.a }}{% endif %}{% endfor %}",
            "{% set ns = namespace(i=0) %}{% if vs[ns.i] %}{% set ns.i = 1 %}{{ vs[ns.i].a }}{% endif %}",
            "{% set f = vs[0] %}{% if x %}{% set f = other %}{% endif %}{{ f.a }}",
            "{% for v in vs %}{% if not v %}{% else %}{% set v = other %}{% endif %}{{ v.a }}{% endfor %}",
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
            "{% for v in vs %}{% if not v %}{{ v }}{% else %}{{ v.a }}{% endif %}{% endfor %}",
            "{% for v in vs %}{% if not v %}{{ v }}{% elif v.a %}{{ v.a }}{% endif %}{% endfor %}",
            "{% for v in vs %}{% if not v or x %}{% else %}{{ v.a }}{% endif %}{% endfor %}",
            "{% set lead, backup = vs %}{% if lead %}{{ lead.a }}{% endif %}{{ backup }}",
            "{% for v in vs %}{% if v %}{% else %}{% set v = other %}{% endif %}{{ v.a }}{% endfor %}",
            "{% for v in vs %}{% if not v or v.a %}{% endif %}{% endfor %}",
            "{{ '' if not vs[0] else vs[0].a }}",
            "{% if vs['items'][0] %}{{ vs['items'][0].a }}{% endif %}",
            "{% set r = vs|random %}{% if r %}{{ r.a }}{% endif %}",
            "{% set f = vs[0] %}{% if f %}{{ vs[0].a }}{% endif %}",
            "{{ vs|map('upper')|join(', ') }}",
            "{% for v in vs if v %}{{ (v and v.b).c }}{% endfor %}",
            "{% for v in vs %}{% if v %}{% if x %}{% set v = y %}{% endif %}{{ v.a }}{% endif %}{% endfor %}",
            "{% for v in vs %}{{ v if loop['first'] else '' }}{% endfor %}",
            "{% for v in vs %}{% if not v %}{% set v = other %}{% endif %}{{ v.a }}{% endfor %}",
            "{% for v in vs %}{% if (v and v.a) or (v and v.b) %}{{ v.c }}{% endif %}{% endfor %}",
            "{% for v in xs + vs.items %}{% if v %}{{ v.a }}{% endif %}{% endfor %}",
            "{{ vs|join(', ', attribute=none) }}{{ vs|join(', ', none) }}",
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

    def test_an_if_costs_the_total_of_its_branches(self) -> None:
        """Each branch shows an item to exist and sets a name of its own: four times the branches take about four times the work."""

        def nb_calls(*, nb_branches: int) -> int:
            branches = "".join(f"{{% elif not vs[{index}] %}}{{% set a{index} = vs[{index}] %}}" for index in range(nb_branches))
            profiler = cProfile.Profile()
            profiler.runcall(_unguarded_paths, template_source=f"{{% if x %}}{branches}{{% endif %}}")
            return sum(entry.callcount for entry in profiler.getstats())

        nb_calls(nb_branches=1)
        assert nb_calls(nb_branches=200) < 6 * nb_calls(nb_branches=50)
