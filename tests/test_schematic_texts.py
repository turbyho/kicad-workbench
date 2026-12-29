"""The texts and the frames of a sheet, with a schematic in the memory in place of KiCad."""

import asyncio
from types import SimpleNamespace

import pytest
from kipy.common_types import CompoundShape, PageSettings
from kipy.proto.common.types.base_types_pb2 import PageSettings as PageSettingsMessage
from kipy.schematic_types import SchematicGraphicShape, SchematicText, SchematicTextBox

from kicad_workbench.errors import InputError
from kicad_workbench.tools import schematic_texts as tools
from kicad_workbench.utils.schematic_texts import (
    Note,
    NoteChange,
    NoteStyle,
    apply_notes,
    overlaps,
    read_notes,
)

NM = 1_000_000


class FakeSchematic:
    """One sheet that takes the items as KiCad does."""

    def __init__(self, *items):
        self.sheet = SimpleNamespace(name="demo", filename="demo.kicad_sch", children=[])
        self.items, self.steps, self.updated = list(items), [], []

    def get_hierarchy(self):
        return SimpleNamespace(top_level_sheets=[self.sheet])

    def for_sheet(self, sheet):
        return self

    def get_text(self, sheet_path=None):
        return [item for item in self.items if not isinstance(item, SchematicGraphicShape)]

    def get_shapes(self, sheet_path=None):
        return [item for item in self.items if isinstance(item, SchematicGraphicShape)]

    def get_page_settings(self):
        return PageSettings(PageSettingsMessage(page_size="PS_A5", orientation="PO_LANDSCAPE"))

    def begin_commit(self):
        return None

    def push_commit(self, _, title):
        self.steps.append(title)

    def drop_commit(self, _):
        pass

    def create_items(self, items):
        for item in items:
            item.proto.id.value = f"new{len(self.items):05}-0000"
            self.items.append(item)
        return items

    def remove_items(self, items):
        gone = {item.id.value for item in items}
        self.items = [item for item in self.items if item.id.value not in gone]

    def update_items(self, items):
        self.updated += items


class FakeKicad:
    """The outline of each text is one line of 10 x 0 mm at its anchor, with a width of 0.2 mm."""

    def get_text_as_shapes(self, texts):
        return [self._shape(text) for text in texts]

    def _shape(self, text):
        compound = CompoundShape()
        shape = compound._proto.shapes.add()
        shape.attributes.stroke.width.value_nm = NM // 5
        for corner, right in ((shape.segment.start, 0), (shape.segment.end, 10 * NM)):
            corner.x_nm, corner.y_nm = text.position.x + right, text.position.y
        return compound


def text(key, value, x=0, y=0):
    item = SchematicText()
    item.proto.id.value, item.value = key, value
    item.proto.text.position.x_nm, item.proto.text.position.y_nm = x * NM, y * NM
    return item


def corners(message, left, top, right, bottom):
    message.top_left.x_nm, message.top_left.y_nm = left * NM, top * NM
    message.bottom_right.x_nm, message.bottom_right.y_nm = right * NM, bottom * NM


def frame(key, *box):
    item = SchematicGraphicShape()
    item.proto.id.value = key
    corners(item.proto.shape.rectangle, *box)
    return item


def text_box(key, value, *box):
    item = SchematicTextBox()
    item.proto.id.value, item.value = key, value
    corners(item.proto.textbox, *box)
    return item


def circle(key):
    item = SchematicGraphicShape()
    item.proto.id.value = key
    item.proto.shape.circle.center.x_nm = NM
    return item


def read(schematic):
    return {note.key: note for note in read_notes(FakeKicad(), schematic, schematic.sheet)}


def apply(schematic, changes=None, texts=(), frames=(), removals=()):
    return apply_notes(
        schematic, schematic.sheet, NoteChange(changes or {}, texts, frames, removals)
    )


def test_a_new_frame_has_its_title_in_its_corner():
    schematic = FakeSchematic()
    made = apply(schematic, frames=(NoteStyle(x=25.4, y=50.8, width=76.2, height=25.4, text="A"),))
    assert len(made) == 2 and schematic.steps == ["Change texts and frames"]
    box, title = read(schematic).values()
    assert box.kind == "frame" and box.box == (25.4, 50.8, 101.6, 76.2)
    assert title.style == NoteStyle(
        x=26.67, y=53.34, text="A", size=1.27, bold=False, align="left", valign="center",
        vertical=False,
    )  # fmt: skip


def test_a_new_text_has_its_top_left_corner_at_its_place():
    schematic = FakeSchematic()
    apply(schematic, texts=(NoteStyle(x=1, y=2, text="A\nB", vertical=True, size=2.54),))
    (note,) = read(schematic).values()
    assert (note.style.align, note.style.valign, note.style.vertical) == ("left", "top", True)
    assert note.style.size == 2.54
    assert note.box == (0.9, 1.9, 11.1, 2.1)  # With the width of the line.


def test_a_change_keeps_the_other_values():
    schematic = FakeSchematic(
        text("aaaa", "A", 1, 2),
        frame("bbbb", 10, 10, 30, 20),
        text_box("cccc", "C", 40, 10, 50, 20),
    )
    schematic.items[0].proto.text.hyperlink = "https://example.com"
    apply(
        schematic,
        {
            "aaaa": NoteStyle(x=5),
            "bbbb": NoteStyle(x=12.7, height=5),
            "cccc": NoteStyle(y=0, text="D", width=20),
        },
    )
    notes = read(schematic)
    assert (notes["aaaa"].style.x, notes["aaaa"].style.y, notes["aaaa"].style.text) == (5, 2, "A")
    assert schematic.items[0].proto.text.hyperlink == "https://example.com"
    assert notes["bbbb"].box == (12.7, 10, 32.7, 15)
    assert notes["cccc"].box == (40, 0, 60, 10) and notes["cccc"].style.text == "D"
    assert len(schematic.updated) == 3


def test_a_frame_with_corners_in_an_other_order_keeps_its_place():
    schematic = FakeSchematic(frame("bbbb", 30, 20, 10, 10))
    apply(schematic, {"bbbb": NoteStyle(width=25)})
    assert read(schematic)["bbbb"].box == (10, 10, 35, 20)


def test_the_removal_also_of_an_other_shape():
    schematic = FakeSchematic(text("aaaa", "A"), circle("dddd"))
    assert read(schematic)["dddd"].kind == "circle"
    apply(schematic, removals=("dddd", "dddd"))
    assert list(read(schematic)) == ["aaaa"]


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"changes": {"zzzz": NoteStyle(x=1)}}, "no text and no frame 'zzzz'"),
        ({"removals": ("zzzz",)}, "no text and no frame 'zzzz'"),
        ({"changes": {"aaaa": NoteStyle(x=1)}, "removals": ("aaaa",)}, "not the two together"),
        ({"changes": {"aaaa": NoteStyle(width=1)}}, "is a text, and it has no width"),
        ({"changes": {"bbbb": NoteStyle(text="B")}}, "is a frame, and it has no text"),
        ({"changes": {"dddd": NoteStyle(x=1)}}, "is a circle"),
        ({"changes": {"eeee": NoteStyle(x=1)}}, "is locked"),
        ({"removals": ("eeee",)}, "is locked"),
        ({"changes": {"aaaa": NoteStyle(size=0)}}, "not possible"),
        ({"changes": {"aaaa": NoteStyle(x=float("nan"))}}, "not possible"),
        ({"changes": {"aaaa": NoteStyle(x=-1)}}, "outside of the page"),
        ({"changes": {"bbbb": NoteStyle(width=205)}}, "outside of the page .A5, 210 x 148 mm"),
        ({"texts": (NoteStyle(text="A", x=1, y=149),)}, "new text is outside of the page"),
        ({"changes": {"aaaa": NoteStyle(text=" ")}}, "is empty"),
        ({"texts": (NoteStyle(text="A", x=1),)}, "needs text, x and y"),
        ({"frames": (NoteStyle(x=1, y=1, width=5),)}, "needs x, y, width and height"),
        ({"frames": (NoteStyle(x=1, y=1, width=5, height=-5),)}, "not possible"),
        ({"frames": (NoteStyle(x=1, y=1, width=5, height=5, size=2),)}, "needs a title"),
    ],
)
def test_a_wrong_change_changes_nothing(values, message):
    locked = text("eeee", "FIX")
    locked.locked = True
    schematic = FakeSchematic(
        text("aaaa", "A"), frame("bbbb", 10, 10, 30, 20), circle("dddd"), locked
    )
    with pytest.raises(InputError, match=message):
        apply(schematic, **values)
    assert not schematic.steps and len(schematic.items) == 4


def test_a_sheet_file_with_two_uses_is_refused():
    schematic = FakeSchematic()
    schematic.sheet.children = [SimpleNamespace(name="B", filename="demo.kicad_sch", children=[])]
    with pytest.raises(InputError, match="more than one time"):
        apply(schematic, texts=(NoteStyle(x=1, y=1, text="A"),))


def test_the_texts_over_a_text_or_a_line():
    def note(key, kind, *box):
        return Note(key, kind, NoteStyle(x=box[0], y=box[1], text=key), box, False)

    notes = [
        note("frame", "frame", 0, 0, 100, 50),
        note("inside", "text", 1, 1, 10, 3),
        note("edge", "text", 95, 10, 105, 12),
        note("near", "text", 9, 2, 20, 4),
        note("out", "text", 120, 10, 130, 12),
    ]
    assert overlaps(notes, {"inside"}) == [
        "'inside' (inside, at 1, 1) is over 'near' (near, at 9, 2)"
    ]
    assert overlaps(notes, {"edge"}) == [
        "'edge' (edge, at 95, 10) is over the line of the frame frame"
    ]
    assert overlaps(notes, {"out"}) == []


def test_a_call_with_nothing_to_do_is_an_error(monkeypatch):
    async def answer(project, sheet, change):
        with pytest.raises(InputError, match="Give a text or a frame"):
            change(None, None)
        return "refused"

    monkeypatch.setattr(tools, "answer_change", answer)
    for values in ({}, {"change": {"aaaa": {}}}):
        assert asyncio.run(tools.change_schematic_texts("x", **values)) == "refused"
