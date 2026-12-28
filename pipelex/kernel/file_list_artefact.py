"""A list of images or documents as a prompt's template reads it: its items to loop over, its files' tokens where it is printed."""

from typing import Any, Self

from typing_extensions import override

from pipelex.core.stuffs.stuff import Stuff
from pipelex.core.stuffs.stuff_artefact import StuffArtefact
from pipelex.tools.jinja2.textual_list import TextualList


class FileListArtefact(StuffArtefact, TextualList):
    """The artefact of a list input whose files the prompt sends beside its text.

    A template loops over it, counts it and reads its items as it does with any list, while its text is the tokens naming
    its files (`[Image 1], [Image 2]`), whether the template prints it, joins it to another text, formats it, looks for
    a text in it, calls a method of a text on it or hands it to a filter that works on text.
    """

    __slots__ = ("_token",)

    def __init__(self, stuff: Stuff, *, token: str) -> None:
        super().__init__(stuff=stuff)
        object.__setattr__(self, "_token", token)

    @classmethod
    def make_from_artefact(cls, *, artefact: StuffArtefact, token: str) -> Self:
        """Make the file list of a list input's artefact, printed as the given tokens."""
        return cls(stuff=artefact._stuff, token=token)  # ruff: ignore[private-member-access] - another artefact of the same stuff

    @override
    def _rendered_data(self) -> object:
        return str(self)

    @override
    def __str__(self) -> str:
        token: str = object.__getattribute__(self, "_token")
        return token

    @override
    def __repr__(self) -> str:
        """The text as a list or a dict of the template that holds the file list prints it."""
        return repr(str(self))

    def __getattr__(self, name: str) -> Any:
        """A method of the text, such as `replace`, for a name that neither the list nor its artefact has."""
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(str(self), name)

    @override
    def __format__(self, format_spec: str) -> str:
        return format(str(self), format_spec)

    @override
    def __contains__(self, key: Any) -> bool:
        return key in str(self) if isinstance(key, str) else any(item == key for item in self)

    # The filter `indent` adds a line break to what it is given before it reads it as text.
    def __add__(self, other: str) -> str:
        return str(self) + other

    def __radd__(self, other: str) -> str:
        return other + str(self)
