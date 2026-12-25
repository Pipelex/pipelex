import html as html_module
from typing import Any

from pydantic import ConfigDict
from typing_extensions import override

from pipelex.core.stuffs.html_rendering import render_value_html
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.tools.misc.markdown_utils import convert_to_markdown
from pipelex.tools.typing.pydantic_utils import clean_model_to_dict


class CompositeContent(StuffContent):
    """Untyped named composition of contents — the structure class of `native.Composite`.

    Holds its named sub-contents as top-level fields (pydantic `extra="allow"`), so the
    serialized shape matches a bespoke structured concept: `{name: content, ...}` with no
    wrapper key. This is the combination vehicle for a `PipeParallel` whose author does not
    want to declare a bespoke concept: each branch's `result` name becomes a field.
    """

    model_config = ConfigDict(extra="allow")

    @property
    def components(self) -> dict[str, Any]:
        """Named sub-contents of this composite, keyed by their given names."""
        return dict(self.model_extra or {})

    def __json_encode__(self) -> dict[str, Any]:  # ruff: ignore[bad-dunder-method-name] — kajson encoder hook, name fixed by kajson's protocol
        """Kajson encoding hook.

        Pydantic stores `extra="allow"` fields outside `__dict__`, so kajson's default
        `__dict__` fallback would silently drop every component. Handing kajson the live
        components lets it recursively encode each one with its own class metadata, so a
        kajson round-trip rebuilds typed sub-contents.
        """
        return self.components

    @property
    @override
    def short_desc(self) -> str:
        component_names = ", ".join(self.components) or "nothing"
        return f"composite of {component_names}"

    def rendered_value_form(self) -> dict[str, Any]:
        """The components by name, as they are held, for a rendering to read in place of the declared fields, of which there are none."""
        return self.components

    @override
    def rendered_markdown(self, *, level: int = 1, is_pretty: bool = False) -> str:
        return convert_to_markdown(data=clean_model_to_dict(obj=self), level=level, is_pretty=is_pretty)

    @override
    def rendered_html(self) -> str:
        rows: list[str] = []
        for component_name, component_value in self.components.items():
            rendered_value = render_value_html(component_value)
            rows.append(f"<tr><th>{html_module.escape(component_name)}</th><td>{rendered_value}</td></tr>")
        if not rows:
            return "<table><tr><td><em>empty</em></td></tr></table>"
        return f"<table>{''.join(rows)}</table>"
