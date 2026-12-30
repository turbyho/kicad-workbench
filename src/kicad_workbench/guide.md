# KiCad Workbench: guide for the agent

This guide is optional. The descriptions of the tools are sufficient for usual work. Read a section
when you start a larger task, or when the result of a tool is not clear.

- [The data and the open windows](#the-data-and-the-open-windows)
- [The order of a new design](#the-order-of-a-new-design)
- [The change of a finished design](#the-change-of-a-finished-design)
- [Schematic](#schematic)
- [Fields, attributes and variants](#fields-attributes-and-variants)
- [Placement](#placement)
- [Rules and stackup](#rules-and-stackup)
- [Routing](#routing)
- [Zones, keepout areas and ground vias](#zones-keepout-areas-and-ground-vias)
- [Texts and pictures of a board](#texts-and-pictures-of-a-board)
- [DRC and ERC](#drc-and-erc)
- [Files to order and to share](#files-to-order-and-to-share)
- [Libraries](#libraries)
- [Projects of an older version](#projects-of-an-older-version)

## The data and the open windows

- When a window of KiCad has the document open and its API is on (Preferences, Plugins), the tools
  read and change the document in that window. The result has the changes that are not saved, and the
  user saves the changes of the tools.
- With no window, the server starts `kicad-cli api-server` for the call. It reads the files, and a
  tool that makes a change saves them.
- When a window has a schematic open and its API does not answer, the tools refuse a change.
- A change is one step of Ctrl+Z in the window. These have more steps: `place_symbols`,
  `update_symbols_from_library`, `update_board_from_schematic` with reload_footprints, a footprint that goes to
  the other side, and a tool that fills the zones (one step for the fill). The answer tells the number.
- KiCad has no Ctrl+Z for the design rules, the custom rules, the title block and the page format.
- `change_custom_rules` writes the rules file (.kicad_dru) at once, also when a window has the board open. To
  close the window with no save does not take the rules back.
- `change_stackup` needs a closed board: the API of KiCad 11 has no function for the stackup.
- `run_erc` and `run_drc` run in the open window, and it shows the new markers. As in KiCad, a DRC
  exclusion that finds no violation is gone after `run_drc` and the next save. The ERC keeps such an
  exclusion. The DRC of all other tools runs on a copy.

## The order of a new design

1. `create_project`, `set_page_format`, `set_title_block`.
2. `place_symbols` and `connect_pins` for each block, then `view_schematic`. Then the frames and the
   notes (`change_schematic_texts`), orderly rows (`move_schematic_blocks`), readable references and
   values (`list_symbol_texts` with only_covering, `change_symbol_texts`), and `run_erc`.
3. `create_board`, `change_stackup` with the values of the manufacturer, and
   `update_board_from_schematic`.
4. `change_design_rules`, and `change_custom_rules` for differential pairs.
5. `place_footprints`, `change_keepouts` for an antenna, `get_ratsnest`, `view_board`.
6. `route_tracks`: the supplies and the critical signals first.
7. `change_zones`, then `add_via_fence` along RF tracks, then `add_stitching_vias`.
8. `change_board_texts`, `view_board_3d`, `run_drc`.
9. `export_fabrication`, `export_bom`, `export_step`, `export_schematic_pdf`, `export_board_pdf`.

Steps 5 to 7 are a loop. A bad path is often a sign of a bad placement.

## The change of a finished design

1. Before the change, call `run_erc`, `run_drc` and `get_board_info`, and keep the numbers. Violations
   that are there already are not from your work.
2. Compare the pins of the old and the new part: `get_component`, `get_library_symbol` and the
   datasheet. The same package can have its pins in a different order: 7805 has IN, GND, OUT, and
   AMS1117 has GND, OUT, IN. No check of KiCad finds a wrong order, because it compares only the
   numbers of the pins and the pads.
3. When the pins are the same, `set_symbol_fields` with Value, Footprint and MPN is sufficient. When
   they are different, `replace_symbol` gives the component the new symbol: it keeps its wires, its nets
   and its place on the board. It connects the pins by their names. When it asks for `pins`, take the
   functions from the two datasheets. Then correct the other fields, for example the MPN. A component
   with more than one unit needs `remove_schematic_items`, `place_symbols` and `connect_pins`.
4. `run_erc`. "power_pin_not_driven" on a supply that comes from a connector or through a diode: place
   `power:PWR_FLAG` on that net.
5. `update_board_from_schematic` with test_only. When you removed and placed a symbol, the footprint of the
   old symbol stays: call it with `delete_extra_footprints`, after you looked at all footprints that go.
   A component that got an other footprint in the schematic needs `update_footprints`.
6. `place_footprints`, `route_tracks` with `remove` and `routes` in one call, `change_board_texts`,
   `fill_zones`, `run_drc`. Then compare with the numbers of step 1.
7. `compare_designs` with the state before the change: a revision of git, a copy of the folder, or the ZIP
   file of `convert_project`. Read each row, and tell the user each change that is not from the task. The
   update of the board from the schematic can also change attributes of other components.

`compare_designs` compares the items by their UUIDs. An item with an other UUID and equal data is no
difference, and a component with an other UUID is "replaced". It does not compare the severities of the
ERC, the 3D view, the output formats of the plot and the files of the libraries.

A board can have its own names of the layers ("top_layer" for F.Cu). `get_board_info` gives them, and all
tools use them. Look also at the notes in the schematic and on the board: a text with a voltage or the
name of the old part can be wrong after the change.

## Schematic

- KiCad gives a net with no label a name from one of its pins ("Net-(R1-Pad2)"), and an open pin a net
  "unconnected-(...)". A net on a sheet has the path of the sheet in its name ("/power/EN").
- KiCad makes one component of all symbols with one reference ("R?"). `get_schematic_info`,
  `list_components`, `get_component` and `list_nets` give a warning, and the tools that change a component
  refuse the reference.
- KiCad leaves a pin out of the netlist when the footprint has no pad for it. `get_component` then gives
  a warning.
- `place_symbols` puts the reference and the value on a side with no pin. When each side has pins, and for a
  power symbol, they keep the places of the library. The tool refuses a pin that would touch an other pin,
  a wire or a label, because that would connect them.
- `connect_pins` compares the netlist of KiCad before and after the change. When a connection is not as
  you named it, it brings back the old state. It refuses to connect two nets that have different names:
  remove the wrong label or symbol first.
- KiCad keeps a straight wire as one item, also where other wires branch from it. Thus
  `remove_schematic_items` removes the full wire. When two wires cross at the place, the two go.
- `swap_pins` swaps the labels of the two pins. When a pin has no label, it moves all that is
  at the two pins: the label with its wires, or the no-connect flag. It refuses a pin with a wire
  to an other component, a power symbol or a sheet pin, and pins on two sheets. Then the user swaps
  the pins in the schematic editor. A pin of an MCU can have a function that an other pin does not
  have: ADC, a clock, a boot pin, a voltage domain.
- `move_schematic_blocks` moves an item when all its points are in the block: the pins of a symbol, the
  ends of a wire, the anchor of a text.
- `change_schematic_texts` warns when a text is over an other text or the line of a frame. It does not examine
  symbols, wires and labels: look at the picture.
- Sheets: outside, wires or labels connect to the sheet pin. Inside, a hierarchical label with the same
  name continues the net. `run_erc` finds a pin with no label, and a label with no pin. With an open
  window, KiCad makes the file of a new sheet when the user saves.
- When a design uses a sheet file two times, its two components are one symbol. The drawing tools
  refuse such a sheet. The field and attribute tools need the same change for the two components, or a
  variant.
- Each sheet file has its own title block and its own page format.

## Fields, attributes and variants

- `Value` has the general value ("100nF 10V"). `MPN` has the orderable part numbers: the fitted part
  first, then the alternatives. The MPN "-" tells that the component needs no part.
- `Value_Confirmed` and `MPN_Confirmed` are hidden copies of the last confirmation of the user.
  `check_symbol_fields` compares them: changed, not confirmed, no MPN, confirmed. When only the Value
  changed, the MPN can be the number of the old part: tell the user.
- `set_symbol_fields` writes all units of a component. It refuses a name that is different from a field
  only in upper case and lower case ("mpn" for "MPN"). A unit that `place_symbols` adds later gets the
  fields, the attributes and the variants of the units that are there.
- A variant keeps its own values when the default variant changes. The answer names these variants. To
  remove the own text of a variant, write the text of the default variant.
- A variant with an own record for a component has its own value for all five attributes.
- The BOM of KiCad shows "exclude from board" only for the default variant. "Update PCB from Schematic"
  does not bring it for a variant.
- The board has its own list of variants. `add_variant` does not change it.
- A BOM for the assembly of a variant: `export_bom` with the variant and exclude_dnp. In the variant, a
  component that is not fitted has dnp (`set_symbol_attributes`); its footprint stays on the board.
- For `project_check` of datasheet-lens, make one BOM file for each variant, and give it all files, the
  default variant first.

## Placement

- Start with the main parts and the connectors. Then route the supplies and the critical signals as a
  test of the placement, and place again. The other nets come last.
- To go back to an earlier placement, call `place_footprints` with the values of the column "Before".
- A shorter ratsnest with fewer crossings is easier to route. Look also at the current loops of the
  supplies.
- "courtyards_overlap" tells that two footprints are too near. KiCad cannot tell this for a footprint
  with no courtyard.
- A change of the side with no rotation mirrors the footprint from left to right, as the key F.
- After `update_board_from_schematic`, a net with a new name can lose its net class. The answer gives
  these nets: repair them with `change_design_rules`.

## Rules and stackup

- The minimum rules are the limits of the manufacturer: the DRC finds each smaller value. In a new
  project, some of them give only a warning, and the tools do not refuse the change: hole_to_hole,
  connection_width, silk_clearance, silk_text_height and silk_line_width. Read the new warnings too.
  0 is no limit. A net class gives the sizes for the nets of one kind. An empty size comes from the
  class Default.
- The stackup and the width of a track give its impedance. The tools do not calculate it.
- The DRC does not compare a differential pair with `diff_pair_gap` of its class. A custom rule does it,
  also in each later call of `route_tracks`. At a connector and an ESD part, the pads move the tracks
  apart: this is the uncoupled length, and the largest gap must permit it.
- Conditions of custom rules: `A.NetClass == 'USB'`, `A.inDiffPair('USB-D')`, `A.NetName == 'CLK*'`,
  `A.insideArea('name of a rule area')`. For a clearance also B. `&&` is and, `||` is or.
- `skew` compares all nets of the condition with the longest one. With `within_pairs`, it compares only
  the two nets of each pair.
- A custom rule has priority over the net classes, and the last rule over the rules before it.
- `change_custom_rules` warns when a rule finds nothing on the board: KiCad accepts a name that is not
  there.
- KiCad cannot write some custom rules again, for example a rule with a comment outside of it. The tool
  then refuses the change, and gives the text of a new rule for the user.
- The tools do not remove a net class. The user removes it in the board setup.

## Routing

- Route some nets in one call, then look at the picture. When a net is in the way, remove it and route
  it again in one call.
- Route the two nets of a differential pair in one call: with only one of them, the skew and the
  uncoupled length are errors.
- KiCad does not give each conflict of a track at the same time. The next attempt can show an error at
  an other place of the same track.
- A zone of a different net makes room for a new track. When a track cuts a ground zone, use a
  different way, or connect the parts of the zone with vias.
- A warning, for example "track_dangling", does not stop the change. Locked tracks stay.
- The exclusion of a violation is for the old item: it comes back when you route the track again.

## Zones, keepout areas and ground vias

- Usual: one ground zone on each outer layer over the full board, after the routing.
- "starved_thermal": a pad has no room for its spokes. Connect it with a track. For the exposed pad of
  a chip, add a small zone of the same net over the pad, with `"connection": "solid"` and a higher
  priority.
- KiCad cuts the fill at the outline. A part of the fill with no pad of the net goes away. A small zone
  in a larger one of a different net needs a higher priority.
- A keepout area can cut a plane into parts, or cut the way of a return current: look at the parts of
  the fill in the answer. A ground via in the area has no plane after the fill. The default area
  forbids the via (an error). An area that forbids only zones gives the warning via_dangling.
- Ground vias: a gap that is large against the wavelength lets the planes act as a cavity or a slot
  antenna. Thus the pitch comes from the highest frequency. A call for 5 GHz on a small board can add
  hundreds of vias.
- `find_via_places` helps on a dense board: a pad that needs a via to a plane, or a track that must change
  its layer. It gives no place in a pad, because the hole takes the solder away. An exposed pad is different: its
  datasheet tells the vias in it, and `route_tracks` makes them.
- `add_stitching_vias` puts no via into a pad and not into a rule area that permits no vias. It moves a
  via with no room to the nearest free place. The warning about a place that is far from a connection
  can be a large pad: look at the place.
- The rows of `add_via_fence` are as near to the track as the zone and the clearances permit. The
  distance changes the impedance of the track.

## Texts and pictures of a board

- "silk_over_copper" and "silk_overlap" are warnings: the text has gaps on the manufactured board.
- Useful texts: the signals at a connector, the polarity, the name and the version of the board.
- Usual lines of the silkscreen: 0.12 to 0.15 mm. Use the limits of the manufacturer.
- The tools do not make texts on copper.
- `view_board`: a pad with only a number has no connection, or there is no room for the name.
  `list_copper` gives the full names and the exact positions.
- `view_board_3d` shows the layers of the plot settings of the board (File, Plot). When the silkscreen or
  the solder mask is not there, look at them. It has no perspective. A high part can be cut in the
  picture (higher than 15 mm, or than a quarter of the long side of a small region): give a larger region.

## DRC and ERC

- "lib_footprint_issues", "lib_footprint_mismatch", "lib_symbol_issues" and "footprint_link_issues" compare
  the design with the libraries of this computer. They also tell about a library that is not in the
  library tables here.
- A board that an older KiCad filled can have an old fill with no change of the board: KiCad 11 fills in
  a different way. Call `fill_zones`.
- A project ignores some checks: a new project of KiCad ignores 5 of the DRC (for example a missing
  courtyard) and 4 of the ERC. `run_drc` names them. The user sees them in the setup of the board and
  of the schematic, page Violation Severity.
- KiCad gives not more than 499 missing connections.

## Files to order and to share

- The ZIP file of `export_fabrication` has the copper, the solder mask, the solder paste and the
  silkscreen of the two sides, the outline, the job file and the drill files (Excellon, mm, the plated
  and the other holes in two files). It does not use the plot settings of the board. A layer with text
  for the manufacturer, for example User.Comments, is not in it: tell the user.
- The zero point of all these files is the drill and place origin of the board, and Y goes upwards.
- The CSV file has the columns of KiCad (Ref, Val, Package, PosX, PosY, Rot, Side), seen from the top also
  for the bottom side. It has no components with DNP or "exclude from position files". Some
  manufacturers want other names, or an other rotation: tell the user to look at the picture of the
  assembly in the order.
- When a window has the board open, ask the user to save it before an order.
- The size of a body in a STEP file comes from the 3D model, not from the datasheet.
- `set_component_model` changes the components on the board, not the footprint in the library. An update
  of the footprint in the window of KiCad can bring the old model back. A model with a flat underside stays at
  its own zero point: the tool cannot find its place.

## Libraries

- `list_libraries` shows the library table of the project. `change_library_table` adds a library that is on
  the disk (also in a git submodule), makes a new empty library in any folder of the project, and removes a
  row. A removed row does not delete files.
- A derived symbol is copied with its parents: KiCad cannot load the library without them.
- The tools refuse a library that has an item open in the symbol editor or the footprint editor.
- `create_symbol` draws a rectangle with the pins on its sides, on the grid of 2.54 mm. A part with many
  pins can have more than one unit, for example one for the supplies.
- `change_library_symbol` changes only the values that you give. The pins of a derived symbol come from its
  parent: change the parent. All symbols that are derived from it then have the new pins.
- A change in the library does not change the placed components: call `update_symbols_from_library`. It
  keeps their fields and tells which ones are different in the library.
- A change of a footprint in the library does not change the board: call `update_board_from_schematic`
  with reload_footprints. The places, the nets, the texts, the teardrops and the 3D models of the board
  stay. Other changes that the user made to a pad on the board go away. Unlock a locked footprint first.
- `create_footprint`: a bottom view of a datasheet has the pads mirrored. An exposed pad usually has
  solder paste on a part of 0.5 to 0.8 of its area, as the datasheet tells.

## Projects of an older version

- The tools read a project of KiCad 10 or older, and convert nothing. They refuse a change, because a
  save writes the format of KiCad 11, and KiCad 10 cannot open it.
- `convert_project` converts the schematic, the board and the project libraries in the project folder,
  all or nothing. To go back, the user unpacks the ZIP file into the project folder.
- It does not convert libraries outside of the project folder, old libraries (.lib, .mod) and design
  blocks. KiCad 11 reads the old libraries.
- A library in an other git repository below the project (a submodule) keeps its format, because other
  projects can use it. KiCad 11 reads it, but the tools cannot change it. When the user wants the library in
  KiCad 11 too, give its name in shared_libraries, then make a commit in the submodule.
- After the conversion, the zones need a new fill (`fill_zones`).
- The first `update_board_from_schematic` of a project from KiCad 9 or older can set "in position files" to
  yes for test points and holes: the old schematic does not have this value. Call it with `test_only`, and tell
  the user. `set_symbol_attributes` sets the value in the schematic.
