"""The ratsnest: the connections of a board that have no copper, from the DRC of KiCad."""

import math
from dataclasses import dataclass
from typing import Any

from .drc import UNCONNECTED
from .net_names import shown_name
from .violations import CheckResult

Point = tuple[float, float]


@dataclass(frozen=True)
class Connection:
    """A missing connection between two items of a net, in mm. An end at a zone has no place."""

    net: str
    start: Point | None
    end: Point | None
    items: tuple[str, ...] = ()

    @property
    def length(self) -> float:
        return math.dist(self.start, self.end) if self.start and self.end else 0.0


@dataclass(frozen=True)
class Ratsnest:
    connections: list[Connection]

    @property
    def length(self) -> float:
        return sum(connection.length for connection in self.connections)

    def crossings(self) -> list[tuple[Connection, Connection]]:
        """The pairs of connections of two different nets that cross, as straight lines."""
        lines = [c for c in self.connections if c.start and c.end]
        return [
            (one, other)
            for number, one in enumerate(lines)
            for other in lines[number + 1 :]
            if one.net != other.net and _cross(one, other)
        ]


def read_ratsnest(board: Any, result: CheckResult) -> Ratsnest:
    """The missing connections of a DRC result, with the places of their ends."""
    places: dict[str, tuple[str, Point, Point]] = {}
    for item in (*board.get_pads(), *board.get_vias()):
        point = item.position.x / 1e6, item.position.y / 1e6
        places[item.id.value] = shown_name(item.net.name), point, point
    for track in board.get_tracks():
        ends = [(end.x / 1e6, end.y / 1e6) for end in (track.start, track.end)]
        places[track.id.value] = shown_name(track.net.name), *ends
    zones = {zone.id.value: shown_name(zone.net.name) for zone in board.get_zones() if zone.net}
    found = []
    for violation in result.violations:
        if violation.rule != UNCONNECTED or len(violation.ids) != 2:
            continue
        ends = [places.get(key) for key in violation.ids]
        names = [end[0] for end in ends if end] + [zones.get(key, "") for key in violation.ids]
        start = end = None
        if ends[0] and ends[1]:  # The nearest ends, when an item is a track.
            start, end = min(
                ((a, b) for a in ends[0][1:] for b in ends[1][1:]),
                key=lambda pair: math.dist(*pair),
            )
        name = next((name for name in names if name), "")
        found.append(Connection(name, start, end, tuple(violation.items)))
    return Ratsnest(found)


def _cross(one: Connection, other: Connection) -> bool:
    def side(a: Point, b: Point, c: Point) -> float:
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    a, b, c, d = one.start, one.end, other.start, other.end
    return side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0
