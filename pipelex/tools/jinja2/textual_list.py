"""The mark of a list that a template prints as a text of its own."""


class TextualList:
    """A list whose text is not its items', such as a prompt's list of files, printed as the tokens naming them.

    A template loops over it and counts it as a list. A filter that works on text reads its text, and so do the filters of
    Jinja's that ask whether they were given a text before they read anything: the render hands them the text itself.
    """

    __slots__ = ()


# The filters of Jinja's that work on a text and do not convert to one what they are given.
FILTERS_GIVEN_THE_TEXT = frozenset({"tojson", "truncate", "urlencode", "wordwrap"})
