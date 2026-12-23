import asyncio

import pytest
from pytest_mock import MockerFixture

from pipelex.cogt.templating import template_preprocessor
from pipelex.cogt.templating.template_preprocessor import rewrite_template_sigils
from pipelex.tools.jinja2 import jinja2_rendering
from pipelex.tools.jinja2.exceptions import Jinja2TemplateInvalidError
from pipelex.tools.jinja2.jinja2_template_registry import TemplateRegistry
from pipelex.tools.jinja2.template_category import TemplateCategory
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

    def test_the_least_recently_used_template_is_released_first(self) -> None:
        """The cache holds its bound, releasing the template used least recently."""
        kept = jinja2_rendering._CompiledTemplates(max_entries=2)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        keys = [
            jinja2_rendering._CompiledTemplateKey(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
                template_source=f"{index_key}",
                template_category=TemplateCategory.BASIC,
                use_registry=False,
                enable_async=False,
                is_undefined_strict=False,
                max_template_nodes=10,
            )
            for index_key in range(3)
        ]
        templates = [
            jinja2_rendering.shared_jinja2_env(
                template_category=TemplateCategory.BASIC, use_registry=False, enable_async=False, is_undefined_strict=False
            ).from_string(f"{index_template}")
            for index_template in range(3)
        ]
        kept.put(key=keys[0], template=templates[0])
        kept.put(key=keys[1], template=templates[1])
        assert kept.get(key=keys[0]) is templates[0]
        kept.put(key=keys[2], template=templates[2])
        assert kept.get(key=keys[1]) is None
        assert kept.get(key=keys[0]) is templates[0]
        assert len(kept) == 2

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
        template_preprocessor.rewrite_template_sigils.cache_clear()
        first = rewrite_template_sigils("Hello $name\n@doc\n")
        second = rewrite_template_sigils("Hello $name\n@doc\n")
        assert first == second
        assert "{{" in first
        assert template_preprocessor.rewrite_template_sigils.cache_info().hits == 1
