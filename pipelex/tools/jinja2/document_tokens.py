"""The tokens a prompt prints for the documents its templates read through a field of an input, and for its lists of files.

A document that is an input itself is replaced by its token in the render's variables. A document held in a field
(`claim.form`) cannot be, since the input holding it is immutable, so the value stays where it is and its token is
looked up when the template prints it: by the `format` and `tag` filters, and by the render's `finalize` for a plain
`{{ claim.form }}`. So does a list of images or documents that is an input, which a template may loop over, and each document in
it. A file read from an item of a list, through a loop variable (`{% for claim in claims %}{{ claim.form }}`), and a list of
images held in a field are found the same way. The loop may skip items, so such a file has no number until it is printed.
Everything else the template asks of the value, a field of it, whether it is there or the items of
a list, still reads the value.
"""

from collections.abc import Callable
from typing import Any


class DocumentTokens:
    """The token of each document, or list of documents, one render may print, found by the value itself.

    A value is matched by identity, never by its URL, since a prompt numbers each document it references even when two
    of them name one file.
    """

    def __init__(self) -> None:
        # The value is kept beside its token, so its identity cannot be reused while the tokens live.
        self._tokens_by_identity: dict[int, tuple[Any, str]] = {}
        # The values that take their token the first time they are printed, each with what gives it.
        self._numbering_by_identity: dict[int, tuple[Any, Callable[[], str]]] = {}

    def add(self, *, value: Any, token: str) -> None:
        """Give a value its token, unless it has one already: a value two paths reach prints the first path's."""
        self._tokens_by_identity.setdefault(id(value), (value, token))

    def add_when_printed(self, *, value: Any, make_token: Callable[[], str]) -> None:
        """Give a value the token `make_token` returns, asked the first time the value is printed and never for one that is not."""
        self._numbering_by_identity.setdefault(id(value), (value, make_token))

    def token_of(self, *, value: Any) -> str | None:
        """The token to print for a value, `None` for one that has none. A value numbered when printed is numbered by this call."""
        entry = self._tokens_by_identity.get(id(value))
        if entry is not None:
            return entry[1]
        numbering = self._numbering_by_identity.get(id(value))
        if numbering is None:
            return None
        token = numbering[1]()
        self.add(value=value, token=token)
        return token

    def make_finalize(self, *, next_finalize: Callable[[Any], Any] | None) -> Callable[[Any], Any]:
        """A Jinja2 `finalize` printing the token of each value that has one, and handing any other to `next_finalize`."""

        def finalize(value: Any) -> Any:
            token = self.token_of(value=value)
            if token is not None:
                return token
            return next_finalize(value) if next_finalize is not None else value

        return finalize

    def __len__(self) -> int:
        return len(self._tokens_by_identity.keys() | self._numbering_by_identity.keys())
