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


@mcp.tool()
async def check_symbol_fields(project: str, start: int = 1) -> str:
    """Tell which components changed after the user confirmed their Value and MPN.

    Use this tool when the MCP server datasheet-lens is not available. Its project_check does the
    same comparison, and it also checks the datasheets.

    Value has the general value ("100nF 10V"). MPN has the orderable part numbers, the fitted part
    first, then the alternatives. The hidden fields Value_Confirmed and MPN_Confirmed are the
    copies of the last confirmation. The tool compares them in the BOM of KiCad, for the default
    variant and each variant, also for the components with DNP. It changes nothing.

    The states of a component:

    - changed: Value or MPN is not as the user confirmed it. When only the Value changed, the
      MPN can be the number of the old part. Tell the user about each change.
    - not confirmed: the component has an MPN, and Value_Confirmed or MPN_Confirmed is empty.
    - no MPN: no part is selected. The MPN "-" tells that the component needs no part.
    - confirmed: the two fields are as the user confirmed them.

    A component with different fields in its units, or with two MPN fields that are not equal, is a
    conflict. The tool also reads other usual names of the field MPN, for example "Manufacturer
    Part Number".

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the
            project folder.
        start: The first row of the table. One answer has up to 200 rows.

    Returns:
        The number of the components in each state, the conflicts, the components with no MPN, and
        a table of the changed and the not confirmed components. Its column "Write" has the fields
        that a confirmation writes. Write them with set_symbol_fields only after the user confirmed
        them, with all changes of one variant in one call, the default variant first. When the user does not agree with a
        change, the Value or the MPN must change back.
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
