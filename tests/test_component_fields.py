"""Tests of the write of fields and attributes with a schematic of kicad-python.

The modules are utils/component_edit.py, component_fields.py and component_attributes.py.
"""

import copy
from types import SimpleNamespace

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.utils.component_attributes import AttributeWrite, set_attributes
from kicad_workbench.utils.component_fields import FieldWrite, set_fields
from kicad_workbench.utils.session import KicadError

pytest.importorskip("kipy.schematic", reason="needs kicad-python for KiCad 11")


class FakeSchematic:
    """A schematic with two sheets. An update changes the stored symbols, as KiCad does."""

    def __init__(self, *sheets, sheet=None, main=None):
        self.main = main or self
        self.sheets, self.sheet = sheets, sheet
        self.log, self.sent, self.ignore, self.fail = [], [], False, False

    @property
    def document(self):
        from kipy.proto.common.types.base_types_pb2 import DocumentSpecifier

        return DocumentSpecifier()

    @property
    def client(self):
        return self

    def iter_sheets(self):
        for number in range(len(self.sheets)):
            path = SimpleNamespace(path=[SimpleNamespace(value=str(number))])
            yield SimpleNamespace(number=number, path=SimpleNamespace(proto=path))

    def get_symbols(self, sheet_path):
        return [copy.deepcopy(symbol) for symbol in self.sheets[sheet_path.number]]

    def get_variants(self):
        return [SimpleNamespace(name=name, description="") for name in ("Lite", "Pro")]

    def for_sheet(self, sheet):
        return FakeSchematic(*self.sheets, sheet=sheet.number, main=self)

    def begin_commit(self):
        self.log.append("begin")

    def push_commit(self, commit, message):
        self.log.append(f"push {message}")

    def drop_commit(self, commit):
        self.log.append("drop")

    def send(self, command, response):
        from kipy.proto.common.commands import editor_commands_pb2 as commands
        from kipy.proto.common.types.base_types_pb2 import ItemRequestStatus
        from kipy.proto.schematic.schematic_types_pb2 import SchematicSymbolInstance

        (item,) = command.items
        message = SchematicSymbolInstance()
        assert item.Unpack(message)
        self.main.sent.append((self.sheet, message))
        answer = commands.UpdateItemsResponse(status=ItemRequestStatus.IRS_OK)
        code = "ISC_INVALID_DATA" if self.main.fail else "ISC_OK"
        answer.updated_items.add().status.code = commands.ItemStatusCode.Value(code)
        for number, sheet in enumerate([] if self.main.ignore else self.sheets):
            for symbol in sheet:
                if symbol.id.value == message.id.value:
                    old = copy.deepcopy(symbol._proto)
                    symbol._proto.CopyFrom(message)
                    symbol._proto.reference_field.CopyFrom(old.reference_field)
                    if number != self.sheet:  # The variants are apart for each sheet.
                        symbol._proto.variants.CopyFrom(old.variants)
        return answer


def symbol(uuid, reference, value="1k", unit=1, **fields):
    from kipy.schematic_types import SchematicField, SchematicSymbolInstance

    found = SchematicSymbolInstance()
    found._proto.id.value = uuid
    found.reference, found.value, found.unit = reference, value, unit
    found.definition.show_pin_names = True
    for name, text in fields.items():
        field = SchematicField()
        field.name, field.text.value = name, text
        found.user_fields.append(field)
    return found


def test_a_field_goes_into_all_units():
    schematic = FakeSchematic([symbol("a", "U1", "X"), symbol("b", "U1", "Y", 2, MPN="M")])
    writes = set_fields(schematic, {"U1": {"Value": "X", "MPN": "M"}})
    assert writes == [
        FieldWrite("U1", "Value", "'X' | 'Y'", "X"),
        FieldWrite("U1", "MPN", "(no field) | 'M'", "M"),
    ]
    assert schematic.log == ["begin", "push KiCad Workbench: set fields"]
    assert {message.id.value for _, message in schematic.sent} == {"a", "b"}
    (field,) = schematic.sheets[0][0].user_fields
    assert (field.name, field.text.value, field.visible) == ("MPN", "M", False)


def test_the_update_has_no_definition():
    schematic = FakeSchematic([symbol("a", "R1")])
    set_fields(schematic, {"R1": {"Value": "2k"}})
    ((_, message),) = schematic.sent
    assert not message.HasField("definition") and message.value_field.text.text == "2k"


def test_no_change_sends_nothing():
    schematic = FakeSchematic([symbol("a", "R1")])
    assert set_fields(schematic, {"R1": {"Value": "1k"}}) == [FieldWrite("R1", "Value", "1k", "1k")]
    assert schematic.log == []


def test_a_symbol_with_two_references_needs_the_two():
    schematic = FakeSchematic([symbol("a", "R1")], [symbol("a", "R2")])
    for changes in ({"R1": {"Value": "2k"}}, {"R1": {"Value": "2k"}, "R2": {"Value": "3k"}}):
        with pytest.raises(InputError, match="are one symbol"):
            set_fields(schematic, changes)
    assert schematic.log == []
    set_fields(schematic, {"R1": {"Value": "2k"}, "R2": {"Value": "2k"}})
    assert len(schematic.sent) == 1


@pytest.mark.parametrize(
    ("reference", "name", "text", "message"),
    [
        ("R?", "Value", "", "Annotate"),
        ("#PWR1", "Value", "", "Annotate"),
        ("R9", "Value", "", "no component 'R9'"),
        ("R2", "Value", "", "More than one component"),
        ("R1", "Reference", "R5", "does not change the reference"),
        ("R1", "value", "", "has the field 'Value'"),
        ("R1", "mpn", "", "has the field 'MPN'"),
        ("R1", "reference", "", "has the field 'Reference'"),
        ("R1", " MPN", "", "a space at an end"),
        ("R1", "Value", "${R2:VALUE}", "an other symbol"),
    ],
)
def test_a_wrong_change_is_refused_before_the_first_write(reference, name, text, message):
    symbols = [symbol("a", "R1", MPN="M"), symbol("b", "R2"), symbol("c", "R2")]
    schematic = FakeSchematic([*symbols, symbol("d", "R3")])
    with pytest.raises(InputError, match=message):
        set_fields(schematic, {"R3": {"Value": "2k"}, reference: {name: text}})
    assert schematic.log == [] and schematic.sent == []


def test_two_new_names_with_a_different_case_are_refused():
    schematic = FakeSchematic([symbol("a", "R1")])
    with pytest.raises(InputError, match="different only in their case"):
        set_fields(schematic, {"R1": {"MPN": "A", "mpn": "B"}})
    assert schematic.log == []


def test_a_text_variable_is_not_a_reference_to_an_other_symbol():
    set_fields(FakeSchematic([symbol("a", "R1")]), {"R1": {"Value": "${SIM.PARAMS}"}})


def test_an_error_of_kicad_drops_the_commit():
    schematic = FakeSchematic([symbol("a", "R1")])
    schematic.fail = True
    with pytest.raises(KicadError, match="refused the change of R1: ISC_INVALID_DATA"):
        set_fields(schematic, {"R1": {"Value": "2k"}})
    assert schematic.log == ["begin", "drop"]


def test_a_change_that_kicad_does_not_keep_is_an_error():
    schematic = FakeSchematic([symbol("a", "R1")])
    schematic.ignore = True
    with pytest.raises(KicadError, match="a different text in 1 field after the change: R1 Value"):
        set_fields(schematic, {"R1": {"Value": "2k"}})


def with_variant(found, name, dnp=False, **fields):
    record = found._proto.variants.variants.add(name=name, description="")
    record.attributes.do_not_populate = dnp
    record.fields.update(fields)
    return found


def test_a_field_of_a_variant_changes_only_the_variant():
    schematic = FakeSchematic([symbol("a", "R1")], [symbol("a", "R2")])
    writes = set_fields(schematic, {"R1": {"Value": "2k"}}, "Lite")
    assert writes == [FieldWrite("R1", "Value", "1k", "2k")]
    ((sheet, message),) = schematic.sent
    assert sheet == 0 and message.value_field.text.text == "1k"
    (record,) = message.variants.variants
    assert dict(record.fields) == {"Value": "2k"} and not record.HasField("attributes")
    assert schematic.sheets[1][0].value == "1k"


def test_two_references_of_one_symbol_have_their_own_variants():
    schematic = FakeSchematic([symbol("a", "R1")], [symbol("a", "R2")])
    set_attributes(schematic, {"R1": {"dnp": True}, "R2": {"exclude_from_bom": True}}, "Lite")
    records = [message.variants.variants[0].attributes for _, message in schematic.sent]
    assert [r.do_not_populate for r in records] == [True, False]
    assert [r.exclude_from_bill_of_materials for r in records] == [False, True]


def test_an_update_has_no_description_of_a_variant():
    schematic = FakeSchematic([with_variant(symbol("a", "R1"), "Lite", Value="3k")])
    set_fields(schematic, {"R1": {"Value": "2k"}})
    ((_, message),) = schematic.sent
    assert not message.variants.variants[0].HasField("description")


@pytest.mark.parametrize(
    ("variant", "name", "message"),
    [("lite", "Value", "no variant 'lite'. Its variants: Lite, Pro"), ("Lite", "MPN", "no field")],
)
def test_a_wrong_change_of_a_variant_is_refused(variant, name, message):
    schematic = FakeSchematic([symbol("a", "R1")])
    with pytest.raises(InputError, match=message):
        set_fields(schematic, {"R1": {name: "x"}}, variant)
    assert schematic.log == []


def test_a_variant_with_an_other_symbol_is_refused_for_fields():
    found = with_variant(symbol("a", "R1"), "Lite")
    found._proto.variants.variants[0].symbol_override.entry_name = "R_Small"
    with pytest.raises(InputError, match="has an other symbol in the variant"):
        set_fields(FakeSchematic([found]), {"R1": {"Value": "2k"}}, "Lite")


def test_the_attributes_go_into_all_units():
    schematic = FakeSchematic([symbol("a", "U1"), symbol("b", "U1", unit=2)])
    schematic.sheets[0][1]._proto.attributes.do_not_populate = True
    writes = set_attributes(schematic, {"U1": {"dnp": True, "exclude_from_board": False}})
    assert writes == [
        AttributeWrite("U1", "dnp", None, True),
        AttributeWrite("U1", "exclude_from_board", False, False),
    ]
    ((_, message),) = schematic.sent
    assert message.id.value == "a" and message.attributes.do_not_populate


def test_a_new_record_of_a_variant_has_all_attributes_of_the_symbol():
    found = symbol("a", "R1")
    found._proto.attributes.exclude_from_board = True
    schematic = FakeSchematic([found])
    set_attributes(schematic, {"R1": {"dnp": True}}, "Lite")
    ((_, message),) = schematic.sent
    attributes = message.variants.variants[0].attributes
    assert attributes.do_not_populate and attributes.exclude_from_board
    assert not message.attributes.do_not_populate


def test_the_variants_that_keep_an_own_value_are_named():
    found = with_variant(symbol("a", "R1"), "Lite", dnp=True, Value="3k")
    schematic = FakeSchematic([with_variant(found, "Pro")])
    (write,) = set_attributes(schematic, {"R1": {"dnp": True}})
    assert write.other_variants == ["Pro"]
    (write,) = set_fields(schematic, {"R1": {"Value": "2k"}})
    assert write.other_variants == ["Lite"]


def test_an_attribute_that_kicad_does_not_keep_is_an_error():
    schematic = FakeSchematic([symbol("a", "R1")])
    schematic.ignore = True
    with pytest.raises(KicadError, match="a different value in 1 attribute .*: R1 dnp"):
        set_attributes(schematic, {"R1": {"dnp": True}})
