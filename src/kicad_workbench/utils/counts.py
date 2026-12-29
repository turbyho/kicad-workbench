"""Numbers and lists of names as text, for the output of the tools."""


def count_of(number: int, noun: str, plural: str = "") -> str:
    """Return the number and the noun in the form for the number: "1 pin", "3 pins".

    Give plural when the plural form is not the noun with "s" (for example "properties").
    """
    if number == 1:
        return f"{number} {noun}"
    return f"{number} {plural or noun + 's'}"


def some_of(names: list[str], limit: int = 10) -> str:
    """The first names, and the number of the others: "R1, R2 and 5 more"."""
    more = f" and {len(names) - limit} more" if len(names) > limit else ""
    return ", ".join(names[:limit]) + more
