import html as html_module
from typing import Any, cast

from pydantic import BaseModel, ConfigDict
from typing_extensions import override

from pipelex.core.stuffs.html_rendering import render_value_html
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.tools.misc.markdown_utils import convert_to_markdown
from pipelex.tools.typing.pydantic_utils import ValueFormRenderable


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
        return convert_to_markdown(data=_with_stored_values(value=self, dumped=self.smart_dump()), level=level, is_pretty=is_pretty)

    @override
    def rendered_html(self) -> str:
        rows: list[str] = []
        for component_name, component_value in self.components.items():
            rendered_value = render_value_html(component_value)
            rows.append(f"<tr><th>{html_module.escape(component_name)}</th><td>{rendered_value}</td></tr>")
        if not rows:
            return "<table><tr><td><em>empty</em></td></tr></table>"
        return f"<table>{''.join(rows)}</table>"


def _with_stored_values(*, value: Any, dumped: Any) -> Any:
    """What `value` serialized into, each content held in storage replaced by its value: nothing its models leave out is added."""
    if isinstance(value, ValueFormRenderable) and not isinstance(value, CompositeContent):
        return value.rendered_value_form()
    if isinstance(dumped, dict):
        dumped_dict = cast("dict[Any, Any]", dumped)
        parts: dict[Any, Any]
        if isinstance(value, CompositeContent):
            parts = value.components
        elif isinstance(value, BaseModel):
            parts = {name: getattr(value, name) for name in type(value).model_fields}
        elif isinstance(value, dict):
            parts = cast("dict[Any, Any]", value)
        else:
            return dumped_dict
        return {key: _with_stored_values(value=parts[key], dumped=item) if key in parts else item for key, item in dumped_dict.items()}
    if isinstance(value, list) and isinstance(dumped, list):
        items = cast("list[Any]", value)
        dumped_items = cast("list[Any]", dumped)
        if len(items) != len(dumped_items):
            return dumped_items
        return [_with_stored_values(value=item, dumped=dumped_item) for item, dumped_item in zip(items, dumped_items, strict=True)]
    return dumped
