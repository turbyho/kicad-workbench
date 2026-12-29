"""The tool that connects the ground planes of a board with a grid of vias."""

import asyncio
import math

from fastmcp.utilities.types import Image

from ..errors import InputError
from ..server import mcp
from ..utils.board_comparison import cut_nets, ratsnest_text, violations_text
from ..utils.board_edit import edit_board, save_board
from ..utils.board_picture import Region, read_region
from ..utils.board_reader import number
from ..utils.counts import count_of
from ..utils.documents import find_board
from ..utils.routing import apply_change
from ..utils.tool_errors import error_answer
from ..utils.via_grid import (
    PART_OF_WAVE,
    Gap,
    NoNewViaError,
    ViaGrid,
    board_epsilon_r,
    pitch_for,
    try_grid,
    vias_of,
)


def _gap(gap: Gap | None) -> str:
    if gap is None:
        return "no connection"
    return f"{gap.distance:.1f} mm, at {number(gap.place[0])}, {number(gap.place[1])}"


def _stitch(
    project: str, net: str, pitch: float, frequency: float, sizes: dict, test_only: bool
) -> list[Image | str] | str:
    found = find_board(project)
    with edit_board(found) as opened:
        source = "your value"
        if frequency:
            epsilon_r = board_epsilon_r(opened.api)
            pitch = pitch_for(frequency, epsilon_r)
            source = (
                f"1/{PART_OF_WAVE} of the wavelength of {frequency:g} MHz in the board, "
                f"epsilon r {epsilon_r:g}"
            )
        grid = ViaGrid(net=net, pitch=pitch, **sizes)
        plan, trial = try_grid(found, opened, grid)
        done = count_of(len(plan.places), "new via")
        if trial.errors:
            state = (
                f"❌ Nothing changed: the grid makes {count_of(len(trial.errors), 'new error')} in the "
                'DRC. Leave out this part of the board ("avoid"), or select a smaller via.'
            )
        elif test_only:
            state = f"✅ The test is complete, with no new error: {done}. Nothing changed."
        else:
            apply_change(opened.api, vias_of(opened.api, grid, plan))
            if save_board(found, opened):
                state = f"✅ {done}. Saved: `{found.board}`"
            else:
                state = (
                    f"✅ {done}, in the open window of KiCad. The fill of the zones is a step of "
                    "Ctrl+Z of its own. The change is not saved: tell the user to save the board."
                )
    parts = [
        f"# {found.board.name}",
        state,
        f"- Pitch: {pitch:.2f} mm ({source})\n"
        f"- Layers with a fill of {net}: {', '.join(plan.layers)}\n"
        f"- Connections of these layers before: {plan.old}\n"
        f"- Largest distance to a connection before: {_gap(plan.before)}\n"
        f"- Largest distance to a connection after: {_gap(plan.after)}",
    ]
    limit = pitch / math.sqrt(2)
    if plan.after and plan.after.distance > limit + 0.1:
        parts.append(
            f"⚠️ With this pitch, no place must be farther than {limit:.1f} mm from a connection. A part "
            "of the planes has not sufficient room for vias: look at the place. When it is important, "
            "move the tracks there."
        )
    if cut := cut_nets(trial.old_ratsnest, trial.new_ratsnest):
        nets = ", ".join(f"{name} ({count} more)" for name, count in cut.items())
        parts.append(f"⚠️ These nets have more missing connections than before: {nets}.")
    parts += [
        ratsnest_text(trial.old_ratsnest, trial.new_ratsnest),
        violations_text(trial.before, trial.after, trial.made),
    ]
    text = "\n\n".join(parts)
    if trial.picture:
        return [Image(data=trial.picture.png, format="png"), text]
    return text


@mcp.tool(output_schema=None)
async def add_stitching_vias(
    project: str,
    net: str = "GND",
    frequency_mhz: float = 0,
    pitch: float = 0,
    region: list[float] | None = None,
    avoid: list[list[float]] | None = None,
    via_diameter: float | None = None,
    via_drill: float | None = None,
    test_only: bool = False,
) -> list[Image | str] | str:
    """Connect the ground planes of a board with a grid of vias (via stitching).

    The pitch comes from the wavelength, not from the eye: a gap between the vias that is large
    against the wavelength lets the planes act as a cavity or a slot antenna. Give the highest
    frequency that can occur on the board: a harmonic of the clocks and of the fast edges, or the
    band of a radio. The tool uses 1/20 of the wavelength in the board. Ask the user when you do not
    know the frequency.

    Do this after the routing. The tool uses the fill of the zones of KiCad: a via goes to a place
    where the net has copper for the full via on two layers or more, with the clearance from all
    other copper, and not into a pad. A node of the grid that has no room moves to the nearest free
    place. Then more vias fill the parts that are too far from a connection. The vias and the
    plated holes that the net has already count as connections: a second call adds only what is
    missing.

    - The rule areas that permit no vias (keepout) stay free. KiCad examines the grid on a copy of the
      board, as in route_tracks. A via with an error of the DRC gets a different place.
    - The tool does not know the function of the parts. Give the regions with no vias in "avoid", for
      example under an antenna. For a row of vias along an RF track, use route_tracks.
    - A via can go through a plane of a different net, for example a supply plane: the zone makes
      room for it.
    - A window that has the board open gets the vias, and the user saves it. With no window, the
      tool saves the board.

    Args:
        project: The path of the board (.kicad_pcb), the project file (.kicad_pro), the schematic
            or the project folder.
        net: The net of the planes. It needs a zone on two copper layers or more (change_zones).
        frequency_mhz: The highest frequency in MHz, for example 1575 for GPS. Give it or the pitch.
        pitch: The distance of the vias in mm, in place of the frequency.
        region: Only this part of the board in mm: [left, top, width, height]. Empty: the full board.
        avoid: The parts of the board with no new vias, as a list of regions.
        via_diameter: The diameter of the vias in mm. Default: the net class.
        via_drill: The drill of the vias in mm. Default: the net class.
        test_only: Examine the grid, and do not change the board.

    Returns:
        The number of the vias, the pitch, the largest distance of a place in the planes to a
        connection before and after with its position, the ratsnest and the new violations of the
        DRC. For a refused grid also a PNG image of the errors.
    """
    try:
        values = (frequency_mhz, pitch)
        if not all(math.isfinite(value) and value >= 0 for value in values) or (
            bool(frequency_mhz) == bool(pitch)
        ):
            raise InputError("Give the frequency or the pitch, one of the two. Nothing changed.")
        avoided = [read_region(part) for part in avoid or []]
        sizes = {
            "diameter": via_diameter,
            "drill": via_drill,
            "region": read_region(region),
            "avoid": tuple(part for part in avoided if isinstance(part, Region)),
        }
        return await asyncio.to_thread(
            _stitch, project, net, pitch, frequency_mhz, sizes, test_only
        )
    except NoNewViaError as answer:
        return str(answer)
    except Exception as error:
        return error_answer(error, "Error adding the vias")
