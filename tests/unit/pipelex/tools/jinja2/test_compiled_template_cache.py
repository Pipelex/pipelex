import asyncio

import pytest
from pytest_mock import MockerFixture

from pipelex.cogt.templating import template_preprocessor
from pipelex.cogt.templating.template_preprocessor import rewrite_template_sigils
from pipelex.tools.jinja2 import jinja2_rendering
from pipelex.tools.jinja2.exceptions import Jinja2TemplateInvalidError
from pipelex.tools.jinja2.jinja2_template_registry import TemplateRegistry
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.tools.jinja2.template_limits import MAX_TEMPLATE_NODES
from pipelex.tools.jinja2.template_owner import TemplateOwner

_COMPILED_TEMPLATES = jinja2_rendering._COMPILED_TEMPLATES  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]


class TestCompiledTemplateCache:
    def test_a_second_render_reuses_the_compiled_template(self, mocker: MockerFixture) -> None:
        """The same source with the same settings compiles once, and each render still reads its own data."""
        _COMPILED_TEMPLATES.clear()
        compile_spy = mocker.spy(jinja2_rendering, "_compile_with_env")
        first = jinja2_rendering.render_jinja2_sync(
            template_source="Hello {{ name }}", template_category=TemplateCategory.BASIC, templating_context={"name": "Ada"}
        )
        second = jinja2_rendering.render_jinja2_sync(
            template_source="Hello {{ name }}", template_category=TemplateCategory.BASIC, templating_context={"name": "Grace"}
        )
        assert (first, second) == ("Hello Ada", "Hello Grace")
        assert compile_spy.call_count == 1

    def test_the_settings_of_the_environment_are_part_of_the_key(self, mocker: MockerFixture) -> None:
        """A category that escapes HTML compiles its own template from the same source, and renders as it did."""
        _COMPILED_TEMPLATES.clear()
        compile_spy = mocker.spy(jinja2_rendering, "_compile_with_env")
        context = {"value": "<b>"}
        basic = jinja2_rendering.render_jinja2_sync(
            template_source="{{ value }}", template_category=TemplateCategory.BASIC, templating_context=context
        )
        html = jinja2_rendering.render_jinja2_sync(template_source="{{ value }}", template_category=TemplateCategory.HTML, templating_context=context)
        assert (basic, html) == ("<b>", "&lt;b&gt;")
        assert compile_spy.call_count == 2

    def test_a_render_with_its_own_finalize_compiles_afresh(self, mocker: MockerFixture) -> None:
        """A caller's `finalize` belongs to its render, so its template is never kept."""
        _COMPILED_TEMPLATES.clear()
        compile_spy = mocker.spy(jinja2_rendering, "_compile_with_env")

        async def render(suffix: str) -> str:
            return await jinja2_rendering.render_jinja2_async(
                template_source="{{ value }}",
                template_category=TemplateCategory.BASIC,
                templating_context={"value": "x"},
                finalize=lambda value: f"{value}{suffix}",
            )

        assert asyncio.run(render("!")) == "x!"
        assert asyncio.run(render("?")) == "x?"
        assert compile_spy.call_count == 2
        assert len(_COMPILED_TEMPLATES) == 0

    def test_a_template_that_fails_to_compile_is_not_kept(self) -> None:
        """Every render of an invalid template raises, none being kept."""
        _COMPILED_TEMPLATES.clear()
        for _ in range(2):
            with pytest.raises(Jinja2TemplateInvalidError):
                jinja2_rendering.render_jinja2_sync(
                    template_source="{{ value | no_such_filter }}",
                    template_category=TemplateCategory.BASIC,
                    templating_context={"value": 1},
                    template_owner=TemplateOwner.METHOD,
                )
        assert len(_COMPILED_TEMPLATES) == 0

    def test_a_kept_template_is_reused_on_the_loop_without_a_thread(self, mocker: MockerFixture) -> None:
        """A long template compiles in a worker thread once; later renders take the kept one without compiling it."""
        _COMPILED_TEMPLATES.clear()
        template_source = "{{ a }}" + "y" * 2000
        compile_spy = mocker.spy(jinja2_rendering, "_compile_jinja2_template")

        async def render() -> str:
            return await jinja2_rendering.render_jinja2_async(
                template_source=template_source, template_category=TemplateCategory.BASIC, templating_context={"a": "ok"}
            )

        assert asyncio.run(render()).startswith("ok")
        assert asyncio.run(render()).startswith("ok")
        assert compile_spy.call_count == 1

    def test_large_templates_are_kept_within_the_byte_budget(self) -> None:
        """What the kept templates weigh follows their text, so many large ones release one another rather than add up."""
        _COMPILED_TEMPLATES.clear()
        template_text = "word " * 1_000_000
        for index_template in range(20):
            jinja2_rendering.render_jinja2_sync(
                template_source=f"{index_template} {template_text}", template_category=TemplateCategory.BASIC, templating_context={}
            )
        assert len(template_text) <= _COMPILED_TEMPLATES.held_bytes <= _COMPILED_TEMPLATES.budget_bytes
        assert 0 < len(_COMPILED_TEMPLATES) < 20
        _COMPILED_TEMPLATES.clear()

    def test_a_template_weighs_its_nodes_beside_its_text(self) -> None:
        """A short template of many expressions holds far more once compiled than its text."""
        _COMPILED_TEMPLATES.clear()
        template_source = "{{ value }}" * 2000
        jinja2_rendering.render_jinja2_sync(
            template_source=template_source, template_category=TemplateCategory.BASIC, templating_context={"value": "x"}
        )
        assert _COMPILED_TEMPLATES.held_bytes > 10 * len(template_source)

    def test_a_template_near_the_node_limit_is_kept(self) -> None:
        """Any template the node limit lets through is compiled once, however many nodes it holds."""
        _COMPILED_TEMPLATES.clear()
        source = "{{ a }}" * (MAX_TEMPLATE_NODES - 100)
        jinja2_rendering.render_jinja2_sync(template_source=source, template_category=TemplateCategory.BASIC, templating_context={"a": ""})
        assert len(_COMPILED_TEMPLATES) == 1
        _COMPILED_TEMPLATES.clear()

    def test_the_registry_environment_follows_a_template_registered_again(self) -> None:
        """An included template registered again with another source renders its new source through the kept environment."""
        _COMPILED_TEMPLATES.clear()
        TemplateRegistry.register(key="cache_test/part.jinja2", template_source="first")
        try:

            def render() -> str:
                return jinja2_rendering.render_jinja2_sync(
                    template_source='{% include "cache_test/part.jinja2" %}',
                    template_category=TemplateCategory.BASIC,
                    templating_context={},
                    use_registry=True,
                )

            assert render() == "first"
            TemplateRegistry.register(key="cache_test/part.jinja2", template_source="second")
            assert render() == "second"
        finally:
            TemplateRegistry._templates.pop("cache_test/part.jinja2", None)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

    def test_the_sigil_rewrite_of_a_template_is_kept(self) -> None:
        """Rewriting the same template twice returns the kept rewrite, equal to the first."""
        kept_rewrites = template_preprocessor._REWRITTEN_TEMPLATES  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        kept_rewrites.clear()
        first = rewrite_template_sigils("Hello $name\n@doc\n")
        second = rewrite_template_sigils("Hello $name\n@doc\n")
        assert "{{" in first
        assert second is first
        assert len(kept_rewrites) == 1

    def test_large_rewrites_are_kept_within_the_byte_budget(self) -> None:
        kept_rewrites = template_preprocessor._REWRITTEN_TEMPLATES  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        kept_rewrites.clear()
        template_text = "word " * 600_000
        for index_template in range(20):
            rewrite_template_sigils(f"{index_template} $name {template_text}")
        assert len(template_text) <= kept_rewrites.held_bytes <= kept_rewrites.budget_bytes
        assert 0 < len(kept_rewrites) < 20
        kept_rewrites.clear()
