"""Tests of add_schematic_rectangle and add_schematic_text: the graphic items as the
schematic editor of KiCad 10 draws them (spike/kicad-versions/graphics_check.py compares
them with the GUI of KiCad 10.0.8 and 10.0.7)."""

import asyncio
import json
from pathlib import Path

import pytest

from kicad_workbench.parsers.sexpr import parse
from kicad_workbench.tools import schematic_graphics as sg

ROOT = "11111111-1111-4111-8111-111111111111"
R1 = "33333333-3333-4333-8333-333333333333"
JUNCTION = "77777777-7777-4777-8777-777777777777"
KICAD10, KICAD9 = "20260306", "20250114"


@pytest.fixture(autouse=True)
def kicad_10(monkeypatch, tmp_path, kicad_version):
    async def version():
        return kicad_version

    monkeypatch.setattr(sg, "get_kicad_version", version)
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(tmp_path / "kicad-config"))


def sheet(folder: Path, items: str = "", version=KICAD10, size=None) -> Path:
    path = folder / "board.kicad_sch"
    path.write_text(
        f'(kicad_sch\n\t(version {version})\n\t(generator "eeschema")\n\t(uuid "{ROOT}")\n'
        '\t(lib_symbols\n\t\t(symbol "A:R"\n\t\t\t(symbol "R_1_1")\n\t\t)\n\t)\n'
        f"{items})\n",
        encoding="utf-8",
    )
    settings = {} if size is None else {"schematic": {"drawing": {"default_text_size": size}}}
    (folder / "board.kicad_pro").write_text(json.dumps(settings), encoding="utf-8")
    return path


R1_SYMBOL = (
    '\t(symbol\n\t\t(lib_id "A:R")\n\t\t(at 100 50 0)\n\t\t(unit 1)\n'
    '\t\t(property "Reference" "R1"\n\t\t\t(at 100 45 0)\n\t\t)\n'
    '\t\t(property "Value" "1k"\n\t\t\t(at 100 55 0)\n\t\t)\n'
    f'\t\t(uuid "{R1}")\n'
    f'\t\t(instances\n\t\t\t(project "board"\n\t\t\t\t(path "/{ROOT}"\n'
    '\t\t\t\t\t(reference "R1")\n\t\t\t\t\t(unit 1)\n\t\t\t\t)\n\t\t\t)\n\t\t)\n\t)\n'
)


def flat(path: Path, kind: str) -> list[str]:
    """Each item of the kind on one line up to its UUID, sorted (KiCad saves the items of
    one type in the order of their UUIDs, and the tools make random UUIDs)."""
    content = path.read_text(encoding="utf-8")
    found = []
    for node in parse(content).children(kind):
        text = " ".join(content[node.start : node.end].split())
        found.append(text[: text.index(" (uuid")])
    return sorted(found)


def rect(path: Path, *args, **kwargs) -> str:
    return asyncio.run(sg.add_schematic_rectangle(str(path), *args, **kwargs))


def text(path: Path, *args, **kwargs) -> str:
    return asyncio.run(sg.add_schematic_text(str(path), *args, **kwargs))


class TestRectangle:
    def test_the_drawing_tool_defaults_and_the_normalized_corners(self, tmp_path):
        path = sheet(tmp_path)
        out = rect(path, [120, 80], [100, 60.5])
        assert out.startswith("✅ Rectangle added from (100, 60.5) to (120, 80)"), out
        assert flat(path, "rectangle") == [
            "(rectangle (start 100 60.5) (end 120 80) (stroke (width 0) (type default) ) "
            "(fill (type none) )"
        ]

    def test_the_values_of_the_dialog(self, tmp_path):
        path = sheet(tmp_path)
        rect(
            path,
            [0, 0],
            [10, 10],
            line_width=0.254,
            line_style="dash",
            line_color=[0, 0, 0],
            fill="cross_hatch",
            fill_color=[0, 194, 194, 0.5],
        )
        # A style argument: the dialog saves "solid" for the default style.
        rect(path, [20, 0], [30, 10], line_color=[255, 0, 0, 1])
        rect(path, [40, 0], [50, 10], border=False, fill="solid")
        assert flat(path, "rectangle") == [
            "(rectangle (start 0 0) (end 10 10) (stroke (width 0.254) (type dash) "
            "(color 0 0 0 1) ) (fill (type cross_hatch) (color 0 194 194 0.5) )",
            "(rectangle (start 20 0) (end 30 10) (stroke (width 0) (type solid) "
            "(color 255 0 0 1) ) (fill (type none) )",
            "(rectangle (start 40 0) (end 50 10) (stroke (width -0.0001) (type solid) ) "
            "(fill (type color) (color 0 0 0 0) )",
        ]

    @pytest.mark.parametrize(
        ("kwargs", "error"),
        [
            ({"line_color": [0, 0, 300]}, "red, green and blue must be integers 0 to 255"),
            ({"line_color": [0, 0, float("inf")]}, "red, green and blue must be integers"),
            ({"line_color": [0, 0, float("nan")]}, "red, green and blue must be integers"),
            ({"line_color": [0, 0, 0, float("nan")]}, "the alpha must be 0 to 1"),
            ({"line_color": [0, 0]}, "must have 3 or 4 numbers"),
            ({"fill_color": [0, 0, 0, 2], "fill": "solid"}, "the alpha must be 0 to 1"),
            ({"fill_color": [0, 0, 0]}, "fill_color needs a fill"),
            ({"border": False, "line_width": 0.2}, "line_width needs a border"),
            ({"line_width": -1}, "line_width must be 0 or more"),
        ],
    )
    def test_arguments_that_the_dialog_cannot_give(self, tmp_path, kwargs, error):
        path = sheet(tmp_path)
        before = path.read_text(encoding="utf-8")
        out = rect(path, [0, 0], [10, 10], **kwargs)
        assert out.startswith("❌") and error in out, out
        assert path.read_text(encoding="utf-8") == before

    def test_a_file_of_kicad_9_is_refused(self, tmp_path):
        path = sheet(tmp_path, version=KICAD9)
        out = rect(path, [0, 0], [10, 10])
        assert "is a schematic of KiCad 8 or 9" in out, out

    def test_the_save_order(self, tmp_path):
        junction = f'\t(junction\n\t\t(at 1 1)\n\t\t(diameter 0)\n\t\t(uuid "{JUNCTION}")\n\t)\n'
        path = sheet(tmp_path, junction)
        text(path, "T", 5, 5)
        rect(path, [0, 0], [10, 10])
        heads = [node.head for node in parse(path.read_text(encoding="utf-8")).children()]
        # SCH_SHAPE_T, then SCH_TEXT_T, then SCH_JUNCTION_T (SCH_IO_KICAD_SEXPR::Format).
        assert heads[-3:] == ["rectangle", "text", "junction"]


class TestText:
    def test_the_default_text_size_and_the_cross_reference(self, tmp_path):
        path = sheet(tmp_path, R1_SYMBOL, size=60)
        out = text(path, "Block ${R1:VALUE}\nline 2", 101.6, 63.5)
        saved = f"Block ${{/{ROOT}/{R1}:VALUE}}\\nline 2"
        assert out.startswith("✅ Text added at (101.6, 63.5)"), out
        assert "**Size:** 1.524 mm (the default text size of the schematic)" in out
        assert "The file has the text" in out
        assert flat(path, "text") == [
            f'(text "{saved}" (exclude_from_sim no) (at 101.6 63.5 0) (effects (font '
            "(size 1.524 1.524) ) )"
        ]

    def test_the_values_of_the_dialog(self, tmp_path):
        path = sheet(tmp_path)
        text(path, "A", 0, 0, size=2.54, bold=True, italic=True)
        text(path, "B", 0, 10, justify_h="left", justify_v="top", vertical=True)
        text(path, "C", 0, 20, size=2, bold=True, color=[255, 113, 0], exclude_from_sim=True)
        assert flat(path, "text") == [
            '(text "A" (exclude_from_sim no) (at 0 0 0) (effects (font (size 2.54 2.54) '
            "(thickness 0.508) (bold yes) (italic yes) ) )",
            '(text "B" (exclude_from_sim no) (at 0 10 90) (effects (font (size 1.27 1.27) ) '
            "(justify left top) )",
            '(text "C" (exclude_from_sim yes) (at 0 20 0) (effects (font (size 2 2) '
            "(thickness 0.4) (bold yes) (color 255 113 0 1) ) )",
        ]

    @pytest.mark.parametrize("size", [0.005, 1001])
    def test_a_text_size_out_of_the_limits(self, tmp_path, size):
        path = sheet(tmp_path)
        out = text(path, "A", 0, 0, size=size)
        assert out.startswith(f"❌ The text size {size} mm is not 0.01 to 1000 mm."), out

    def test_a_file_of_kicad_9_is_refused(self, tmp_path):
        path = sheet(tmp_path, version=KICAD9)
        out = text(path, "A", 0, 0)
        assert "is a schematic of KiCad 8 or 9" in out, out
