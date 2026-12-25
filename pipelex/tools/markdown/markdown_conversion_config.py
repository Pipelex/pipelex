from collections.abc import Callable
from typing import Annotated

from pydantic import Field

from pipelex.system.configuration.config_model import ConfigModel


class MarkdownConversionConfig(ConfigModel):
    """`[runtime.markdown_conversion]`: how much Markdown the runtime converts to HTML at once, outside a template render.

    A template render has a budget of its own, which the Markdown it converts is charged to. This limit bounds the
    conversions made outside one: the HTML of a run's output, and the HTML view of a `Markdown` value in Python code.

    ``max_characters`` is about the most characters of Markdown one conversion takes, the Markdown values of one output
    taken together. A cell of a Markdown table counts as four characters, a short row counted as wide as its header row,
    and the HTML counts too, at one character for each 128 of its own, taken from the parsed text before it is written.
    A value past it is refused as ``input.too_large``, and a run's output past it is written as plain text in its HTML.
    """

    max_characters: Annotated[int, Field(ge=1)]


MARKDOWN_CONVERSION_FALLBACK = MarkdownConversionConfig(max_characters=500_000)
"""The limit when no config is loaded: the default `pipelex/pipelex.toml` ships, which a test pins."""


def _shipped_limits() -> MarkdownConversionConfig:
    return MARKDOWN_CONVERSION_FALLBACK


class MarkdownConversionLimitsSlot:
    """Process-global slot holding how the limit is read, which the boot points at the loaded config.

    The content classes and the template filters convert Markdown, and the config is loaded by a hub that imports both, so
    the config reaches the conversion as it reaches `repeated_values_limits_slot`: a defaulted callable that
    `RuntimeBoot.__init__` replaces, so a process that converts Markdown without booting is held to the shipped default.
    """

    def __init__(self) -> None:
        self._resolver: Callable[[], MarkdownConversionConfig] = _shipped_limits

    def install(self, *, resolver: Callable[[], MarkdownConversionConfig]) -> None:
        self._resolver = resolver

    def resolve(self) -> MarkdownConversionConfig:
        return self._resolver()


markdown_conversion_limits_slot = MarkdownConversionLimitsSlot()
