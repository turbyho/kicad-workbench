"""The outline of a global label as KiCad draws it: the SVG of kicad-cli.

SCH_LABEL_BASE::AutoplaceFields places the intersheet references field of a global
label after the body of the label (GetBodyBoundingBox). The body is the outline of
SCH_GLOBALLABEL::CreateGraphicShape, and its length comes from the width of the text in
the font of KiCad (GetTextBox). The server does not have the font: kicad-cli draws the
label in a temporary sheet ("kicad-cli sch export svg"), and the tool reads the points of
the outline. The SVG has the points in mm with 4 decimals: 1 IU of the schematic is
100 nm, thus the points are exact (KiCad 10.0.8, 2026-12-01).
"""

from __future__ import annotations

import subprocess
import tempfile
import threading
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

from ..errors import WorkbenchError
from ..parsers.sch_geometry import iu
from .kicad_cli import run_kicad_cli_sync

Point = tuple[int, int]

# The outlines of the last labels: (the label text, the project file text, the file
# version) -> the points.
_CACHE: dict[tuple[str, str, int], list[Point]] = {}
_CACHE_SIZE = 256
_LOCK = threading.Lock()


class LabelOutlineError(WorkbenchError):
    """kicad-cli could not draw the label, or the SVG has no single outline."""


def _outline_paths(svg: Path) -> list[str]:
    """The "d" of each path of the SVG that is a polygon of points "x,y" (KiCad writes
    the outline of a label so; the strokes of the text have "M x y L x y")."""
    found = []
    for element in ET.parse(svg).iter():
        if element.tag.rsplit("}", 1)[-1] != "path":
            continue
        d = element.get("d", "")
        if d.lstrip().startswith("M ") and "," in d:
            found.append(d)
    return found


def _points(d: str) -> list[Point]:
    words = d.replace("M", " ").replace("Z", " ").split()
    points = []
    for word in words:
        x, y = word.split(",")
        points.append((iu(float(x)), iu(float(y))))
    return points


def global_label_outline(label: str, project_text: str | None, version: int) -> list[Point]:
    """Return the points of the outline of a global label, as kicad-cli draws it.

    Args:
        label: The text of the (global_label ...) item, with its final text, shape,
            point, angle and effects.
        project_text: The text of the project file (its settings and its text
            variables), or None for no project file.
        version: The file version of the schematic.

    Raises:
        LabelOutlineError: kicad-cli could not draw the label, or the SVG does not have
            exactly one outline.
    """
    key = (label, project_text or "", version)
    with _LOCK:
        if key in _CACHE:
            return list(_CACHE[key])
    sheet = (
        f'(kicad_sch (version {version}) (generator "eeschema") (generator_version "10.0") '
        f'(uuid "{uuid.uuid4()}") (paper "A4") (lib_symbols)\n{label}\n'
        '(sheet_instances (path "/" (page "1"))))\n'
    )
    try:
        # The thread that runs kicad-cli owns its temporary folder (CLAUDE.md).
        with tempfile.TemporaryDirectory(prefix="kicad-workbench-") as work:
            folder = Path(work)
            schematic = folder / "label.kicad_sch"
            schematic.write_text(sheet, encoding="utf-8")
            if project_text is not None:
                (folder / "label.kicad_pro").write_text(project_text, encoding="utf-8")
            output = folder / "svg"
            result = run_kicad_cli_sync(
                ["sch", "export", "svg", "-e", "-n", "-o", str(output), str(schematic)],
                english=True,
            )
            svgs = sorted(output.glob("*.svg"))
            if result.returncode != 0 or len(svgs) != 1:
                raise LabelOutlineError(
                    "kicad-cli could not draw the global label to measure its length: "
                    + (result.stderr or result.stdout or "no SVG file").strip()
                )
            paths = _outline_paths(svgs[0])
    except (OSError, ET.ParseError, subprocess.TimeoutExpired) as e:
        raise LabelOutlineError(
            f"kicad-cli could not draw the global label to measure its length: {e}"
        ) from e
    if len(paths) != 1:
        raise LabelOutlineError(
            f"the SVG of kicad-cli has {len(paths)} label outlines, not 1: the tool cannot "
            "measure the length of the global label."
        )
    try:
        points = _points(paths[0])
    except ValueError as e:
        raise LabelOutlineError(
            f"the SVG of kicad-cli has an outline that the tool cannot read: {paths[0]!r}"
        ) from e
    with _LOCK:
        if len(_CACHE) >= _CACHE_SIZE:
            _CACHE.pop(next(iter(_CACHE)))
        _CACHE[key] = points
    return list(points)
