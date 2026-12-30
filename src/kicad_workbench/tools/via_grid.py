"""The tools that connect the ground planes of a board with vias: a grid, and rows along a track."""

import asyncio
import math
from functools import partial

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
from ..utils.session import open_board
from ..utils.tables import table
from ..utils.tool_errors import error_answer
from ..utils.tool_inputs import Point, RegionInput
from ..utils.via_fence import plan_fence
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
from ..utils.via_places import FreePlace, ViaSearch, search_places


def _gap(gap: Gap | None) -> str:
    if gap is None:
        return "no connection"
    return f"{gap.distance:.1f} mm, at {number(gap.place[0])}, {number(gap.place[1])}"


def _stitch(
    project: str,
    net: str,
    pitch: float,
    frequency: float,
    sizes: dict,
    test_only: bool,
    along: str = "",
) -> list[Image | str] | str:
    """Add a grid of vias, or rows of vias along the tracks of a net."""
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
        plan, trial = try_grid(
            found, opened, grid, partial(plan_fence, along=along) if along else None
        )
        done = count_of(len(plan.places), "new via")
        if trial.errors:
            state = (
                f"❌ Nothing changed: the vias make {count_of(len(trial.errors), 'new error')} in the "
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
    where = f" of a place next to {along}" if along else ""
    parts = [
        f"# {found.board.name}",
        state,
        f"- Pitch: {pitch:.2f} mm ({source})\n"
        f"- Layers with a fill of {net}: {', '.join(plan.layers)}\n"
        f"- Connections of these layers before: {plan.old}\n"
        f"- Largest distance{where} to a connection before: {_gap(plan.before)}\n"
        f"- Largest distance{where} to a connection after: {_gap(plan.after)}",
    ]
    if plan.after and plan.after.distance > plan.limit + 0.1:
        parts.append(
            f"⚠️ With this pitch, no place must be farther than {plan.limit:.1f} mm from a connection. "
            "A part of the planes has not sufficient room for vias: look at the place. When it is important, "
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


def _check_pitch(frequency: float, pitch: float) -> None:
    if not all(math.isfinite(value) and value >= 0 for value in (frequency, pitch)) or (
        bool(frequency) == bool(pitch)
    ):
        raise InputError("Give the frequency or the pitch, one of the two. Nothing changed.")


@mcp.tool(output_schema=None)
async def add_stitching_vias(
    project: str,
    net: str = "GND",
    frequency_mhz: float = 0,
    pitch: float = 0,
    region: RegionInput | None = None,
    avoid: list[RegionInput] | None = None,
    via_diameter: float | None = None,
    via_drill: float | None = None,
    test_only: bool = False,
) -> list[Image | str] | str:
    """Connect the ground planes of a board with a grid of vias, for fast signals or a radio.

    Do this after the routing, the zones and add_via_fence. The pitch is 1/20 of the wavelength of
    the highest frequency on the board (a harmonic of the clocks, or the band of a radio): ask the
    user when you do not know it. A high frequency gives many vias: use test_only first. Vias that
    are there count.

    Args:
        project: The project folder, or a file of the project.
        net: The net of the planes. It needs a zone on two copper layers.
        frequency_mhz: The highest frequency. Give it or the pitch.
        pitch: The distance of the vias in mm.
        region: Only [left, top, width, height] in mm.
        avoid: Regions with no new vias.
        via_diameter: In mm. Default: the net class.
        via_drill: In mm. Default: the net class.
        test_only: Examine the vias, and do not add them.
    """
    try:
        _check_pitch(frequency_mhz, pitch)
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


@mcp.tool(output_schema=None)
async def add_via_fence(
    project: str,
    along: str,
    net: str = "GND",
    frequency_mhz: float = 0,
    pitch: float = 0,
    via_diameter: float | None = None,
    via_drill: float | None = None,
    test_only: bool = False,
) -> list[Image | str] | str:
    """Add a row of ground vias on each side of the tracks of a net, for example along an RF track.

    Do this after the routing and the zones, and before add_stitching_vias. The pitch comes from
    the frequency, as in add_stitching_vias. Vias that are there count.

    Args:
        project: The project folder, or a file of the project.
        along: The net of the track, for example "/ANT-RF".
        net: The net of the vias. It needs a zone on two copper layers next to the track.
        frequency_mhz: The highest frequency on the track. Give it or the pitch.
        pitch: The largest distance of the vias in a row in mm.
        via_diameter: In mm. Default: the net class.
        via_drill: In mm. Default: the net class.
        test_only: Examine the vias, and do not add them.
    """
    try:
        _check_pitch(frequency_mhz, pitch)
        if not along:
            raise InputError('Give the net of the track in "along". Nothing changed.')
        sizes = {"diameter": via_diameter, "drill": via_drill}
        return await asyncio.to_thread(
            _stitch, project, net, pitch, frequency_mhz, sizes, test_only, along
        )
    except NoNewViaError as answer:
        return str(answer)
    except Exception as error:
        return error_answer(error, "Error adding the vias")


def _places_text(places: list[FreePlace]) -> str:
    rows = [
        [
            f"{number(p.place[0])}, {number(p.place[1])}",
            number(round(p.distance, 2)),
            p.direction,
            ", ".join(p.zones) or "-",
        ]
        for p in places
    ]
    return table(["Place", "Distance", "Direction", "In a zone of the net on"], rows)


@mcp.tool(output_schema=None)
async def find_via_places(
    project: str,
    near: str | Point,
    net: str = "",
    max_distance: float = 3,
    via_diameter: float | None = None,
    via_drill: float | None = None,
) -> str:
    """Find places for a via near a pad or a point: free on all copper layers, and with no new error
    in the DRC of KiCad. It changes nothing.

    The answer has the nearest place in each direction, and the layers where the via gets to a zone
    of its net. Then route to it with route_tracks.

    Args:
        project: The project folder, or a file of the project.
        near: A pad ("U3.4"), or [x, y] in mm.
        net: The net of the via. Default: the net of the pad.
        max_distance: In mm, up to 20.
        via_diameter: In mm. Default: the net class.
        via_drill: In mm. Default: the net class.
    """

    def read() -> str:
        if not 0 < max_distance <= 20:
            raise InputError("The max_distance must be from 0 to 20 mm.")
        if not isinstance(near, str) and not all(math.isfinite(value) for value in near):
            raise InputError("A point has two numbers in mm.")
        found = find_board(project)
        start = near if isinstance(near, str) else (near[0], near[1])
        search = ViaSearch(start, max_distance, net, via_diameter, via_drill)
        with open_board(found) as opened:
            result, source = search_places(found, opened, search), opened.source.text()
        sizes = f"{number(result.sizes.diameter)} mm, drill {number(result.sizes.drill)} mm"
        where = f"{number(result.center[0])}, {number(result.center[1])}"
        parts = [f"# {found.board.name}", source]
        parts.append(f"A via of {result.net} ({sizes}) near {where}:")
        if result.places:
            parts.append(_places_text(result.places))
        else:
            diameter, drill = result.smallest
            parts.append(
                f"⚠️ No free place in {number(max_distance)} mm. The rules of the board permit a via of "
                f"{number(diameter)} mm with a drill of {number(drill)} mm: ask the user before you use a "
                "smaller via. Or search farther away, or move the copper (list_copper shows it). The tool "
                "gives no place in a pad: vias in the exposed pad of a component go there with route_tracks."
            )
        if result.old:
            parts.append(f"Vias of {result.net} that are there:\n\n{_places_text(result.old[:10])}")
        return "\n\n".join(parts)

    try:
        return await asyncio.to_thread(read)
    except Exception as error:
        return error_answer(error, "Error finding places for a via")
