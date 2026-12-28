"""Where a spreadsheet formula names cells, read in one pass whose cost follows the formula's length.

openpyxl's own tokenizer copies the rest of the formula for each token it reads and keeps them all, so it is not used on
a formula a file supplies.
"""

import re
from collections.abc import Iterator

# What a formula is made of, as openpyxl's tokenizer cuts it: a text, a part of an operand (a name, a number, a reference
# or a quoted sheet title), an error code, which ends its operand, a bracket, which an operand holds up to the one closing
# it, the parenthesis that makes the name before it a function's, and whatever else ends an operand.
_PIECE = re.compile(
    r"""(?P<text>"[^"]*+(?:""[^"]*+)*+")"""
    r"""|(?P<operand>[^"'\[#(){},; \n+\-*/^&=><%]++|'[^']*+(?:''[^']*+)*+')"""
    r"""|(?P<error>\#(?:NULL!|DIV/0!|VALUE!|REF!|NAME\?|NUM!|N/A|GETTING_DATA))"""
    r"""|(?P<bracket>\[)"""
    r"""|(?P<call>\()"""
    r"""|(?P<end>[){},; \n+\-*/^&=><%]++)"""
)
_BRACKET = re.compile(r"[\[\]]")


class UnreadableFormulaError(ValueError):
    """A formula no spreadsheet writes: a text, a sheet title or a bracket nothing closes, or an unknown error code."""


def operand_spans(*, formula: str) -> Iterator[tuple[int, int]]:
    """Where a formula's operands lie in it, as (start, end), but its texts and its error codes: references, names, numbers and booleans.

    Raises:
        UnreadableFormulaError: while iterating, where the formula stops being one.
    """
    position = 0
    operand_start: int | None = None
    while position < len(formula):
        piece = _PIECE.match(formula, position)
        if piece is None:
            msg = "The formula holds a quote that nothing closes, or an unknown error code."
            raise UnreadableFormulaError(msg)
        match piece.lastgroup:
            case "operand":
                operand_start = position if operand_start is None else operand_start
                position = piece.end()
            case "bracket":
                operand_start = position if operand_start is None else operand_start
                position = _end_of_brackets(formula=formula, start=position)
            case "error":
                # A code alone is an error; one after a sheet's title is what is left of a reference to it.
                if operand_start is not None:
                    yield operand_start, piece.end()
                operand_start = None
                position = piece.end()
            case "call":
                operand_start = None
                position = piece.end()
            case _:
                if operand_start is not None:
                    yield operand_start, position
                operand_start = None
                position = piece.end()
    if operand_start is not None:
        yield operand_start, position


def _end_of_brackets(*, formula: str, start: int) -> int:
    """The position after the bracket that closes the one at `start`, the pairs between them included."""
    nb_open = 0
    for bracket in _BRACKET.finditer(formula, start):
        nb_open += 1 if bracket.group() == "[" else -1
        if nb_open == 0:
            return bracket.end()
    msg = "The formula holds a bracket that nothing closes."
    raise UnreadableFormulaError(msg)
