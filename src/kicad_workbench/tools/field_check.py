"""The tool that compares the parts of a schematic with their last confirmation."""

import asyncio
import json

from ..server import mcp
from ..utils.confirmed_fields import (
    CHANGED,
    CONFIRMED,
    NO_MPN,
    NOT_CONFIRMED,
    Check,
    Finding,
    check_fields,
)
from ..utils.counts import count_of
from ..utils.documents import find_project
from ..utils.session import Source, open_schematic
from ..utils.tables import page
from ..utils.tool_errors import error_answer


def _check(project: str) -> tuple[str, Source, Check]:
    found = find_project(project)
    with open_schematic(found) as opened:
        return found.name, opened.source, check_fields(opened.api)


def _place(finding: Finding) -> str:
    variant = f" (variant {finding.variant!r})" if finding.variant else ""
    return f"{finding.reference}{variant}"


def _summary(check: Check) -> list[str]:
    """The result in words, with the components that need no write."""
    counts = [
        f"{state}: {len(check.of(state))}" for state in (CHANGED, NOT_CONFIRMED, NO_MPN, CONFIRMED)
    ]
    lines = []
    if not check.findings and not check.conflicts:
        lines.append("The BOM has no components.")
    elif not check.conflicts and len(check.of(CONFIRMED)) == len(check.findings):
        lines.append(
            f"✅ {count_of(len(check.findings), 'component')} checked: each Value and MPN is as "
            "the user confirmed it."
        )
    else:
        lines.append(f"Components: {', '.join(counts)}, with a conflict: {len(check.conflicts)}.")
    if check.variants:
        lines.append(
            f"The check has the default variant and the variants {', '.join(check.variants)}. A "
            "variant is only in the answer when it is different from the default variant."
        )
    lines += [f"⚠️ KiCad tells about the BOM: {message}" for message in check.messages]
    if check.conflicts:
        lines.append(
            "⚠️ These components are not checked. When a component has different texts, ask the "
            "user which one is correct, and write it with set_symbol_fields:\n"
            + "\n".join(f"- {text}" for text in check.conflicts)
        )
    if missing := check.of(NO_MPN):
        lines.append(
            "⚠️ No MPN. Select the part with the user and write its number into MPN, or write "
            f'"-" when the component needs no part: {", ".join(map(_place, missing))}.'
        )
    if check.skipped:
        lines.append(f"Not in the BOM, not checked: {', '.join(check.skipped)}.")
    return lines


@mcp.tool(output_schema=None)
async def check_symbol_fields(project: str, start: int = 1) -> str:
    """Tell which components changed after the user confirmed their Value and MPN.

    Use it when the MCP server datasheet-lens is not available: its project_check does this too.

    Args:
        project: The project folder, or a file of the project.
        start: The first row; one answer has up to 200.
    """
    try:
        name, source, check = await asyncio.to_thread(_check, project)
        lines = [f"# Confirmed parts of {name}", source.text(), *_summary(check)]
        open_items = check.of(CHANGED) + check.of(NOT_CONFIRMED)
        if open_items:
            rows = [
                [_place(f), f.state, f.text, json.dumps(f.write, ensure_ascii=False)]
                for f in open_items
            ]
            titles = ["Reference", "State", "Change", "Write"]
            lines.append(page(titles, rows, len(rows), "component", start))
            lines.append("Write these fields only after the user confirmed them.")
        return "\n\n".join(lines)
    except Exception as error:
        return error_answer(error, "Error checking the fields")
