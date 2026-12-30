"""Tests of the comparison of two states of a design (utils/design_comparison.py)."""

import copy
import subprocess
import zipfile
from types import SimpleNamespace

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.tools.comparison import _text
from kicad_workbench.utils.design_comparison import (
    Comparison,
    State,
    compare_rules,
    compare_states,
    moved_pins,
    read_item,
    state_before,
)
from kicad_workbench.utils.design_rules import DesignRules, NetClass
from kicad_workbench.utils.documents import find_any_project
from kicad_workbench.utils.schematic_reader import Net, Netlist, Pin


def mm(x, y):
    return {"x_nm": str(int(x * 1e6)), "y_nm": str(int(y * 1e6))}


def board_field(name, text, angle=0.0):
    look = {"angle": {"value_degrees": angle}, "keep_upright": True}
    return {
        "name": name,
        "text": {"text": {"text": text, "position": mm(0, 1), "attributes": look}},
    }


def footprint(reference="R1", value="10k", x=10.0, turn=0.0, pads=("GND", "VCC")):
    kind = "type.googleapis.com/kiapi.board.types."
    return {
        "id": {"value": "any"},
        "position": mm(x, 20),
        "orientation": {"value_degrees": turn},
        "definition": {
            "id": {"library_nickname": "R", "entry_name": "0603"},
            "items": [
                *(
                    {
                        "@type": f"{kind}Pad",
                        "id": {"value": net},
                        "number": str(n),
                        "net": {"name": net},
                    }
                    for n, net in enumerate(pads, 1)
                ),
                {"@type": f"{kind}Field", **board_field("MPN", "ABC")},
            ],
        },
        "reference_field": board_field("Reference", reference),
        "value_field": board_field("Value", value),
        "attributes": {},
    }


def state(**items):
    return State({key: read_item(kind, message) for key, (kind, message) in items.items()}, {})


def part(**values):
    return "FootprintInstance", footprint(**values)


def track(net="VCC", x=1, layer="BL_F_Cu"):
    return "Track", {"start": mm(x, 1), "end": mm(5, 1), "layer": layer, "net": {"name": net}}


def test_new_ids_and_an_other_order_are_no_change():
    one, two = part(), copy.deepcopy(part())
    items = two[1]["definition"]["items"]
    for item in items:
        item["id"] = {"value": "new"}
    items.reverse()
    two[1]["parent"] = {"value": "new"}
    assert compare_states(state(a=one), state(a=two)).is_empty


def test_the_net_of_a_pad_is_a_change():
    stays = track("VCC")
    found = compare_states(state(a=part(), b=stays), state(a=part(pads=("GND", "+5V")), b=stays))
    assert found.components == {"R1": ["net of pad 2: VCC → +5V"]}
    assert found.renamed == []


def test_a_net_with_only_an_other_name_changes_no_item():
    old = state(a=part(), b=track("VCC"), c=track("GND"))
    new = state(a=part(pads=("GND", "+3V3")), b=track("+3V3"), c=track("GND"), d=track("+3V3", 9))
    found = compare_states(old, new)
    assert found.renamed == [("VCC", "+3V3")]
    assert not found.components
    (change,) = found.copper
    assert (change.net, change.gone, change.new) == ("+3V3", {}, {"track": 1})


def test_two_nets_that_become_one_are_not_renamed():
    old = state(a=track("A"), b=track("B"))
    assert compare_states(old, state(a=track("C"), b=track("C"))).renamed == []


def test_the_data_of_the_symbols_are_one_entry():
    one, two = part(), part()
    two[1]["symbol_sheet_name"] = "/"
    two[1]["definition"]["items"][0]["symbol_pin"] = {"name": "A_1"}
    found = compare_states(state(a=one), state(a=two))
    assert not found.components
    (text,) = found.others
    assert text.startswith("data of the symbols on 1 footprint (sheet name, pin names): the update")


def test_a_moved_footprint_has_one_text():
    found = compare_states(state(a=part()), state(a=part(x=12.5, turn=90.0)))
    assert found.components == {"R1": ["moved: x 10 → 12.5, rotation 0 → 90"]}


def test_a_text_that_stays_upright_is_the_same_after_a_turn():
    one, two = part(), part()
    two[1]["reference_field"] = board_field("Reference", "R1", 180.0)
    assert compare_states(state(a=one), state(a=two)).is_empty


def test_a_component_with_an_other_uuid_is_replaced():
    found = compare_states(state(a=part()), state(b=part(value="22k")))
    assert found.components == {"R1": ["replaced", "Value: 10k → 22k"]}


def test_an_equal_item_with_an_other_uuid_is_no_change():
    assert compare_states(state(a=part(), t=track()), state(b=part(), u=track())).is_empty


def test_a_new_empty_field_is_no_moved_text():
    one, two = part(), part()
    field = {"@type": "type.googleapis.com/kiapi.board.types.Field", **board_field("Note", "")}
    two[1]["definition"]["items"].append(field)
    found = compare_states(state(a=one), state(a=two))
    assert found.components == {"R1": ["new empty fields: Note"]}


def test_the_teardrops_are_one_entry():
    zone = {"copper_settings": {"net": {"name": "A"}, "teardrop": {"type": "ZTDT_VIA_PAD"}}}
    other = {"copper_settings": {"net": {"name": "B"}, "teardrop": {"type": "ZTDT_VIA_PAD"}}}
    found = compare_states(state(), state(a=("Zone", zone), b=("Zone", other)))
    assert found.others == ["teardrop: 2 new"]


def test_new_and_removed_components():
    found = compare_states(state(a=part()), state(b=part(reference="C1", value="1u")))
    assert found.components == {"C1": ["new: 1u, R:0603"], "R1": ["removed: 10k, R:0603"]}


def test_the_values_of_a_variant_are_changes():
    symbol = {
        "position": mm(1, 1),
        "reference_field": {"name": "Reference", "text": {"text": "R1"}},
    }
    lite = {"name": "Lite", "attributes": {"do_not_populate": True}, "fields": {"Value": "47k"}}
    kind = "SchematicSymbolInstance"
    found = compare_states(
        state(a=(kind, symbol)), state(a=(kind, symbol | {"variants": {"variants": [lite]}}))
    )
    assert found.components["R1"] == [
        "variant Lite, do not populate: no → yes",
        "variant Lite, Value: (empty) → 47k",
    ]


def test_tracks_are_counted_for_each_net():
    found = compare_states(state(a=track(), b=track("GND")), state(a=track(x=2), b=track("GND")))
    (change,) = found.copper
    assert (change.net, change.gone, change.new) == ("VCC", {"track": 1}, {"track": 1})
    assert change.box == (1, 1, 5, 1)


def test_an_other_fill_of_a_zone_has_its_own_word():
    zone = {"layers": ["BL_F_Cu"], "copper_settings": {"net": {"name": "GND"}}}
    one, two = (("Zone", zone | {"filled_polygons": [{"shapes": x}]}) for x in ("a", "b"))
    old, new = state(a=one), state(a=two)
    old.layers = {"BL_F_Cu": "top"}
    assert compare_states(old, new).others == ["zone GND on top: 1 only an other fill"]


def netlist(**nets):
    pins = {
        name: [Pin(*key.split("."), "", "passive") for key in keys.split()]
        for name, keys in nets.items()
    }
    references = {pin.reference for found in pins.values() for pin in found}
    components = [SimpleNamespace(reference=name) for name in references]
    return Netlist([], components, [Net(name, "Default", found) for name, found in pins.items()])


def test_pins_with_an_other_net():
    moved, renamed = moved_pins(
        netlist(VCC="U1.1 R1.1 C1.1", GND="U1.2 C1.2"),
        netlist(VDD="R1.1 C1.1", GND="U1.1 U1.2 C1.2"),
    )
    assert moved == [("U1.1", "VCC", "GND")]
    assert renamed == [("VCC", "VDD")]


def test_the_pins_of_a_new_component_come_last():
    moved, renamed = moved_pins(netlist(A="U1.1 U2.1"), netlist(A="U1.1 U2.1 C9.1"))
    assert moved == [("C9.1", "(new component)", "A")]
    assert not renamed


def test_changed_rules():
    old = DesignRules({"track": 0.2}, (NetClass("Default", 0, {"track": 0.2}, ("A", "B")),), (), ())
    new = DesignRules(
        {"track": 0.15},
        (NetClass("Default", 0, {"track": 0.25}, ("A",)), NetClass("RF", 1, {}, ("B",))),
        (),
        (),
    )
    assert compare_rules(old, new) == [
        "Minimum rule, track: 0.2 mm → 0.15 mm",
        "Net class Default, track: 0.2 mm → 0.25 mm",
        "Net class RF: new",
        "Net class of B: Default → RF",
    ]


def test_the_answer_says_that_nothing_changed():
    assert "✅ No difference." in _text("Board", Comparison())
    assert "✅" not in _text("Board", Comparison(general=["Title: A → B"]))


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "repo" / "hw"
    folder.mkdir(parents=True)
    (folder / "a.kicad_pro").write_text("{}")
    (folder / "a.kicad_sch").write_text("old")
    return find_any_project(str(folder))


def test_the_state_of_a_zip_file(project, tmp_path):
    file = tmp_path / "old.zip"
    with zipfile.ZipFile(file, "w") as archive:
        archive.write(project.folder / "a.kicad_pro", "a.kicad_pro")
    with state_before(project, str(file)) as (found, _):
        assert found.name == "a"
        assert found.folder != project.folder


def test_the_state_of_a_revision(project, monkeypatch):
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(name, raising=False)

    def git(*arguments):
        settings = [
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "-c",
            "commit.gpgsign=false",
        ]
        subprocess.run(["git", "-C", project.folder, *settings, *arguments], check=True)

    git("init", "-q", "..")
    git("add", ".")
    git("commit", "-q", "-m", "First")
    project.schematic.write_text("new")
    with state_before(project, "HEAD") as (found, text):
        assert found.schematic.read_text() == "old"
        assert "First" in text
    assert project.schematic.read_text() == "new"


@pytest.mark.parametrize("before", ["no-such-state", "--output=x"])
def test_an_unknown_state_is_refused(project, before):
    with pytest.raises(InputError, match="no folder, no file and no revision"):
        with state_before(project, before):
            pass


@pytest.mark.parametrize(
    ("kind", "path"),
    [("Group", "items"), ("TuningPattern", "members"), ("ViaStitchArea", "members")],
)
def test_an_other_order_of_the_members_is_no_change(kind, path):
    one, two, other = (
        read_item(kind, {path: [{"value": key} for key in keys]}) for keys in ("abc", "cab", "abd")
    )
    assert one.same_as(two) and not one.same_as(other)
