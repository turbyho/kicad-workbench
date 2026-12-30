"""The Markdown tables of the answers, with a limit for the rows of one answer."""

from fnmatch import fnmatchcase

from ..errors import InputError
from .counts import count_of

ROW_LIMIT = 200


def cell(text: str) -> str:
    """A text in one cell of a Markdown table."""
    return " ".join(text.replace("|", "\\|").split())


def table(titles: list[str], rows: list[list[str]]) -> str:
    """A Markdown table."""
    lines = [f"| {' | '.join(titles)} |", "|" + "---|" * len(titles)]
    lines += [f"| {' | '.join(cell(text) for text in row)} |" for row in rows]
    return "\n".join(lines)


def matches(pattern: str, *texts: str) -> bool:
    """True when the pattern (with the wildcards * and ?) is equal to one full text. A bracket is
    a normal character: names of nets and pins have it."""
    folded = pattern.casefold().replace("[", "[[]")
    return not pattern or any(fnmatchcase(text.casefold(), folded) for text in texts)


def page(
    titles: list[str],
    rows: list[list[str]],
    total: int,
    noun: str,
    start: int,
    limit: int | None = None,
) -> str:
    """The rows from the row start, up to the limit (ROW_LIMIT), with the numbers of the full list."""
    limit = limit or ROW_LIMIT
    if start < 1:
        raise InputError("start must be 1 or more.")
    if not rows:
        hint = " For a part of a name, use * as a wildcard." if total else ""
        return f"No match in {count_of(total, noun)}.{hint}"
    if start > len(rows):
        raise InputError(f"start is {start}, but the list has only {count_of(len(rows), 'row')}.")
    shown = rows[start - 1 : start - 1 + limit]
    last = start + len(shown) - 1
    head = count_of(total, noun)
    if len(rows) != total:
        head += f", {len(rows)} with a match"
    if len(shown) != len(rows):
        head += f". This answer has the rows {start} to {last}"
    text = f"{head}.\n\n{table(titles, shown)}"
    if last < len(rows):
        text += f"\n\n⚠️ The list is not complete: call the tool again with start={last + 1}."
    return text
