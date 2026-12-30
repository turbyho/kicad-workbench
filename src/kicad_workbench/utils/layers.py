"""The layers of a board by their names."""

from collections.abc import Callable
from typing import Any

# The files have the short form, the editor shows the long one.
LONG = {"SilkS": "Silkscreen", "CrtYd": "Courtyard", "Adhes": "Adhesive"}


class LayerNames(dict[str, Any]):
    """The layers by the names that the board shows.

    A user can give a layer an other name ("Top_layer"). The standard name ("F.Cu") then still finds
    it, but the list of the names does not have it.
    """

    def __init__(self, board: Any, use: Callable[[Any], bool] = lambda layer: True) -> None:
        from kipy.util.board_layer import canonical_name

        layers = [layer for layer in board.get_enabled_layers() if use(layer)]
        super().__init__({board.get_layer_name(layer): layer for layer in layers})
        self._standard = {}
        for layer in layers:
            name = canonical_name(layer)
            side, _, kind = name.partition(".")
            self._standard |= {name: layer, f"{side}.{LONG.get(kind, kind)}": layer}

    def __contains__(self, name: object) -> bool:
        return super().__contains__(name) or name in self._standard

    def __missing__(self, name: str) -> Any:
        return self._standard[name]


def copper_layers(board: Any) -> LayerNames:
    from kipy.util.board_layer import is_copper_layer

    return LayerNames(board, is_copper_layer)
