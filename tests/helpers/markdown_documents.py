"""Markdown texts of known sizes: links to one address, wide tables, and a long ordinary report."""

_REPORT_SECTION = """## Results of period {number}

The team shipped **three** features and *two* fixes, as [the plan](https://example.com/plan/{number}) and `config.toml` describe.
Revenue grew by 12% over the period, while costs stayed flat.

- A first point, with a **bold** word
- A second point, quoting "someone" & others

| Region | Units | Revenue |
| --- | --- | --- |
| North | 12 | 3400 |
| South | 7 | 1200 |

"""


def reused_reference(*, uses: int, address_length: int) -> str:
    """One long address, defined once and linked `uses` times."""
    return "[a][r] " * uses + "\n\n[r]: https://example.com/" + "p" * address_length + "\n"


def wide_tables(*, count: int, columns: int = 250, rows: int = 255) -> str:
    """Tables with a wide header over rows of one cell."""
    table = "|" + "a|" * columns + "\n|" + "-|" * columns + "\n" + "|b\n" * rows + "\n"
    return table * count


def long_report(*, length: int) -> str:
    """An ordinary report of at least `length` characters."""
    sections: list[str] = []
    total = 0
    while total < length:
        section = _REPORT_SECTION.format(number=len(sections) + 1)
        sections.append(section)
        total += len(section)
    return "".join(sections)
