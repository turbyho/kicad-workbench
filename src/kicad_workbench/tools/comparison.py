"""The tool that compares two states of a design."""

import asyncio
from collections import defaultdict

from ..errors import InputError
from ..server import mcp
from ..utils.board_reader import number
from ..utils.design_comparison import (
    Comparison,
    compare_boards,
    compare_schematics,
    state_before,
)
from ..utils.documents import find_any_project
from ..utils.tables import table
from ..utils.tool_errors import error_answer

ROWS = 60  # The rows of one table. A comparison with more is not a check of a small change.


def _short_table(titles: list[str], rows: list[list[str]]) -> str:
    text = table(titles, rows[:ROWS])
    return text + (f"\n\n… and {len(rows) - ROWS} more." if len(rows) > ROWS else "")


def _short_list(texts: list[str], mark: str) -> str:
    more = f"{mark}… and {len(texts) - ROWS} more" if len(texts) > ROWS else ""
    return mark.join(texts[:ROWS]) + more


def _text(title: str, found: Comparison) -> str:
    parts = [f"## {title}", found.source]
    if found.general:
        parts.append("\n".join(f"- {line}" for line in found.general))
    if found.components:
        same = defaultdict(list)
        for name, texts in found.components.items():
            same["; ".join(texts)].append(name)
        rows = [[", ".join(names), text] for text, names in same.items()]
        parts += [
            f"Changed components: {len(found.components)}.",
            _short_table(["Component", "Change"], rows),
        ]
    if found.pins:
        parts += [
            f"Pins with an other net: {len(found.pins)}.",
            _short_table(["Pin", "Net before", "Net after"], [list(row) for row in found.pins]),
        ]
    if found.renamed:
        nets = [f"{one} → {two}" for one, two in found.renamed]
        parts.append(f"Nets with only an other name: {_short_list(nets, ', ')}.")
    if found.copper:
        rows = [
            [
                change.net,
                _counts(change.gone),
                _counts(change.new),
                ", ".join(change.layers),
                ", ".join(number(round(value, 1)) for value in change.box),
            ]
            for change in found.copper
        ]
        titles = ["Net", "Removed", "New", "Layers", "Box (left, top, right, bottom)"]
        parts += ["Tracks and vias:", _short_table(titles, rows)]
    if found.others:
        parts.append("Other items: " + _short_list(found.others, "; ") + ".")
    if found.is_empty:
        parts.append("✅ No difference.")
    return "\n\n".join(parts)


def _counts(counts: dict[str, int]) -> str:
    return ", ".join(f"{count} {noun}{'s' if count > 1 else ''}" for noun, count in counts.items())


def _compare(path: str, before: str) -> str:
    project = find_any_project(path)
    parts = []
    with state_before(project, before) as (old, text):
        if old.folder == project.folder and old.name == project.name:
            raise InputError(f"{before!r} is the project itself. Give its earlier state.")
        for title, name, compare in (
            ("Schematic", "schematic", compare_schematics),
            ("Board", "board", compare_boards),
        ):
            there = [getattr(state, name).is_file() for state in (old, project)]
            if all(there):
                parts.append(_text(title, compare(old, project)))
            elif any(there):
                parts.append(f"## {title}\n\nThe {name} is {'gone' if there[0] else 'new'}.")
    if not parts:
        raise InputError("The two states have no schematic and no board.")
    head = f"# {project.name}\n\nBefore: {text}\n\nAfter: {project.folder}"
    return "\n\n".join([head, *parts])


@mcp.tool(output_schema=None)
async def compare_designs(project: str, before: str) -> str:
    """Compare a project with its earlier state: the components, the pins with an other net, the
    footprints, the tracks, the zones and the design rules.

    Use it after the change of a finished design, to show that nothing else changed. The earlier
    state can have an older format of KiCad.

    Args:
        project: The project folder, or a file of the project.
        before: The earlier state: a revision of git ("HEAD", "v1.0"), a folder, or a ZIP file, for
            example that of convert_project.
    """
    try:
        return await asyncio.to_thread(_compare, project, before)
    except Exception as error:
        return error_answer(error, "Error comparing the designs")
