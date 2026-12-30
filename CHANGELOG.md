# Changelog

Each release of KiCad Workbench, with the changes for the user.

## 1.0.0 (not released yet)

Version 1.0 is for KiCad 11 and has new code. With version 0.3, an agent read a design and made some
changes. With version 1.0, it can do the full way from an empty folder to the files for the manufacturer.

### What you must know before you change from 0.3

- **Version 1.0 needs KiCad 11,** a build from 27 December 2026 or later. The API of the release candidate 1
  has no functions for the libraries. The server does not work with an installed KiCad 10 or older. With these
  versions, stay with 0.3: `"kicad-workbench<1"`.
- **Linux, Windows and macOS.** We use the server on Linux, and we tested it with KiCad 11 on the two other
  systems. `docs/installation.md` has the notes for them.
- **It needs Python 3.12 or later.** It does not need the Python of KiCad (`pcbnew`). Install it into an
  environment of its own.
- **It reads a project of KiCad 6 to 10, but it does not change it.** `convert_project` converts the project
  to KiCad 11 when you ask for it, and keeps the old files in a ZIP file. KiCad 10 cannot open the project
  after that.
- **The tools are different.** The server has 75 tools, and only some of them have the name of a tool of
  0.3. An instruction for your agent that names the tools must change. See `docs/tools.md`.
- **These functions are gone:** the search in the parts registry (PartReel), the selection of items in a
  window, the analysis of the power and the signal integrity, the derived symbols, and the files with the
  netlist, the ERC report, the DRC report and the SVG picture. The environment variables `KICAD_PYTHON` and
  `PARTS_REGISTRY_*` have no effect.
- **There are no separate `ipc_*` tools.** Each tool uses the open window when there is one.

### New

- **The windows of KiCad stay open.** The agent reads and changes an open schematic or board in its window,
  also with changes that are not saved. You see the change at once, and you can undo most changes with Ctrl+Z.
- **KiCad does the work.** The server uses the API of KiCad 11 and `kicad-cli`. It does not write the
  schematic and the board files itself. The stackup, the new or changed symbols and the new footprints are
  exceptions, because the API cannot do them: the server writes a copy, and KiCad reads and saves it.
- **Schematic:** the agent draws a schematic, arranges its texts and blocks, makes sheets, replaces a
  symbol, swaps pins, and updates the symbols from their library. The server compares the netlist before
  and after the change.
- **Board:** the outline, the stackup, the design rules and the custom rules, the placement, the routing, the
  zones, the keepout areas, the ground vias and the texts. KiCad examines new copper on a copy of the
  board first.
- **Pictures:** the board with a grid, the numbers of the pads and the names of the nets, the schematic with
  the positions of its symbols, and the board in 3D.
- **Libraries:** the agent draws a new symbol or a new footprint from the data of a datasheet, changes
  it, and adds a 3D model to a component.
- **Files:** one tool makes the Gerber and drill files and the positions, with a new fill of the zones
  and a DRC before the export. Other tools make the STEP file and the PDF files.
- **Comparison:** `compare_designs` shows what changed since a commit of git, a folder or a ZIP file.

## 0.3.0 (2026-12-28)

KiCad Workbench 0.3.0 adds 13 tools: the server now has 90 tools. With the new tools,
the agent edits a schematic item by item: it deletes, moves and drags items, turns
symbols, and sets the fields and the labels. It also places footprints in a closed
board, sets net classes and compares two netlists.

### The last version with new functions for KiCad 10

- After 0.3.0, the versions 0.3.x for KiCad 10 get only repairs of serious defects.
- The next major version, 1.0, is for KiCad 11 and has new code. It does not support
  KiCad 10.
- What this means for you: when you use KiCad 10, install `"kicad-workbench<1"`. Then an
  upgrade does not install version 1.0. From 0.3.0, the notice about a newer release
  is only about a release of the same major version.

### Supported KiCad versions

- The server supports each build of KiCad 10.0. A newer patch release gives no warning
  and does not stop a tool. Before, each answer had a warning with a patch release that
  the server did not know, and the IPC tools gave an error.
- We compared the rules with the schematic editor and the PCB editor of KiCad 10.0.7
  and 10.0.8, and with kicad-cli 10.0.9.
- The IPC tools need a running KiCad 10.0.6 or a later build 10.0.x. From KiCad 10.0.7,
  they also write while the schematic editor is open.
- The existing tools also work with KiCad 8 and 9, as before. The new tools give an
  error with these versions.
- The server reads the libraries of KiCad 11 (a nightly build or a release candidate),
  but many tools refuse this version. Do not use 0.3.0 for work with KiCad 11.

### Install

- The optional extra `ipc` now installs
  [kicad-python](https://pypi.org/project/kicad-python/) 0.9.2 (before: 0.8.0). The
  server needs this exact version. The other dependencies do not change.

### New tools (13)

#### Schematic edits (10)

These tools need KiCad 10.0. They refuse a file that KiCad has open. After an edit, a
save in KiCad does not change the new items again.

- `list_schematic_items`: lists the items of a sheet with their UUIDs. The other tools
  find an item by its UUID, or by its kind and position.
- `delete_schematic_items`: deletes items, as Delete of the schematic editor.
- `move_schematic_items`: moves items, as the key M. The wires do not follow.
- `drag_schematic_items`: drags items, as the key G. The wires follow.
- `set_symbol_orientation`: turns and mirrors a placed symbol, as the Symbol Properties
  dialog.
- `set_symbol_field_placement`: sets the position, the direction, the justification and
  the visibility of the fields of a placed symbol, as KiCad draws them.
- `set_label_properties`: sets the text, the shape and the orientation of a label, as
  the Label Properties dialog.
- `add_no_connect`: adds a no-connect flag to a pin.
- `add_schematic_rectangle`: adds a rectangle, for example a frame of a block.
- `add_schematic_text`: adds a text, for example a title or a note.

#### Boards (2)

- `set_footprint_placement`: sets the position, the orientation and the side of
  footprints in a closed board, as the Footprint Properties dialog. The Python module
  `pcbnew` of KiCad does the change. Needs KiCad 10.0.
- `ipc_set_net_classes`: adds net classes or changes their values in the project of the
  open board, as the Net Classes panel of Board Setup. Needs a running KiCad 10.0.7 or a
  later build 10.0.x.

#### Netlist (1)

- `compare_netlists`: compares two netlists, for example before and after a change of
  the schematic: the added, removed and changed components, and the changed
  connections. Needs KiCad 10.0.

### New arguments

- `angle` and `mirror` of `add_component_from_library`: the orientation of the new
  symbol.
- `replace` and `override_locks` of `ipc_add_board_outline`: the tool deletes the old
  outline and adds the new one in one undo step. Needs KiCad 10.0.7 or a later build
  10.0.x.
- `output_path` of `generate_netlist`: saves a copy of the netlist, for example for
  `compare_netlists`.

### Changes

- With a file of KiCad 10, the edit tools write each new item in the form and at the
  place that a save of KiCad gives it. Before, the next save in KiCad moved and changed
  each new item, which made a large difference in git.
- `set_symbol_fields` and `set_symbol_attributes` save a reference to a field of an
  other symbol (`${R1:VALUE}`) with the UUID path of that symbol. Thus the reference
  stays correct after a new annotation. The answer gives each changed field.
- `run_drc`, `get_drc_violations` and `export_drc_report` give a warning for a board with
  custom DRC rules, and no "✅". When the rules file has an error, kicad-cli ignores
  the rules and gives no message.
- `get_erc_violations` and `export_erc_report` tell it when they check the root
  schematic in place of the given sub-sheet.
- `check_pin_pad_mapping` and `check_schematic_pin_pad_mapping` refuse KiCad 11: it maps
  the pins to the pads with other rules.

### Fixes

- With KiCad 10.0.8 and later, `add_wire` and `add_component_from_library` removed a
  junction where two wires cross. Then one net became two nets. KiCad keeps this
  junction from 10.0.8, and now the tools keep it too.
- `add_label`, `add_global_label` and `add_hierarchical_label` now write the text as the
  label dialog of KiCad 10: "/" becomes `{slash}`, a reference to an other symbol gets
  the UUID path, and the text has the default size of the schematic.
- `add_component_from_library` cut a wire in a different way than KiCad when a bus or a
  third pin was on the wire.
- `search_library_symbols` gives a derived symbol the footprint of its parent only from
  KiCad 10.0.8, as the symbol chooser of KiCad.
- The IPC tools tell the user to install KiCad when the computer has no KiCad.
- The notice about a newer release does not offer a new major version.

### Known limits with KiCad 10.0.9

KiCad 10.0.9 changed two rules that 0.3.0 does not have:

- A symbol with two properties whose names differ only in case (`Value` and `value`):
  KiCad 10.0.9 uses the first one, and the server uses the last one, as KiCad 10.0.8.
  Give the second property an other name.
- "Update Symbols from Library" of a symbol with automatically placed fields: KiCad can
  place these fields again. `update_symbols_from_library` keeps their positions, and it
  refuses `update_field_positions` for such a symbol.

All tools are in [docs/tools.md](https://github.com/turbyho/kicad-workbench/blob/main/docs/tools.md).

## 0.2.0 (2026-11-20)

KiCad Workbench 0.2.0 adds 26 tools: the server now has 77 tools. With the new tools,
the agent makes and changes the project libraries, writes the attributes and the
footprints of placed symbols, and updates placed symbols from their libraries. It also
changes the board in the PCB editor of a running KiCad, through the IPC API of KiCad.
A tool call that takes longer than 20 s now continues as a background job. KiCad 10 is
now the supported version.

### Supported KiCad versions

- KiCad 10 and later is the supported version. The checks of the server compare its
  rules with KiCad 10.0.7.
- The existing tools also work with KiCad 8 and 9, as in 0.1.0. Their rules for
  KiCad 8 and 9 do not change.
- The new tools and the new argument `refill_zones` have the rules of KiCad 10.0 only.
  With KiCad 8 or 9, or with a nightly build, they give an error. `job_status` needs no
  KiCad.
- The IPC tools need a running KiCad 10.0.6. The server has IPC rules only for this
  version: a different version gives an error.
- What this means for you: install KiCad 10 to use the new functions. A project that
  you use with KiCad 8 or 9 continues to work with the existing tools.

### Install

- New optional extra `ipc` for the IPC tools: `kicad-workbench[ipc]`. It installs
  [kicad-python](https://pypi.org/project/kicad-python/) 0.8.0. The server needs this
  exact version. The extra `test` also has kicad-python 0.8.0. The other dependencies
  do not change.
- The IPC tools also need the API server of KiCad. In KiCad, select Preferences >
  Preferences > Plugins, then set "Enable KiCad API". The server connects to the
  default socket of kicad-python, or to the socket of the environment variable
  `KICAD_API_SOCKET` of KiCad when it is set.
- With KiCad 10.0.6, the IPC tools do not write while the schematic editor is open: a
  commit then stops KiCad (KiCad bug #24966, fixed in KiCad 10.0.7).

### New tools (26)

#### Project libraries (13)

These tools change the project library tables and the libraries in them, as the
editors of KiCad 10 do. The global library tables do not change. The tools need KiCad
10.0, and they refuse a project that KiCad has open. When a tool changes a library,
kicad-cli saves it, and a second save must give the same bytes.

- `create_project_library`: makes a new, empty symbol or footprint library and adds it
  to the project table, as "New Library" of the symbol editor and of the footprint
  editor.
- `add_library_to_table`: adds a KiCad library that exists to the project table, as the
  table dialog of KiCad.
- `remove_library_from_table`: removes a library from the project table. The library
  files stay.
- `set_library_table_row`: enables or disables a library of the project table, and
  shows or hides a symbol library.
- `upgrade_project_libraries`: converts the older libraries of the project tables to
  the file version of the installed KiCad, with `kicad-cli sym upgrade` and
  `kicad-cli fp upgrade`. The tool writes a library only when a second save of KiCad
  gives the same bytes and the same names. It makes no backup.
- `copy_symbol_to_library`: copies a symbol into a project library, as "Save As" of
  the symbol editor. A derived symbol goes with its parents, or as one flattened symbol
  (`flatten=True`).
- `copy_footprint_to_library`: copies a footprint into a project library, as "Save As"
  of the footprint editor.
- `set_library_symbol_properties`: changes the fields, the keywords and the footprint
  filters of a symbol of a project library, as the Symbol Properties dialog.
- `create_derived_symbol`: makes a new symbol that extends a symbol of the same project
  library, as "Derive from existing symbol".
- `rename_library_symbol`: gives a symbol of a project library a new name, as "Rename"
  of the symbol editor. The answer gives the placed symbols with the old name as a
  warning: KiCad does not change them.
- `delete_library_symbol`: deletes a symbol from a project library, as "Delete" of the
  symbol editor. With `delete_derived=True`, it also deletes the derived symbols. The
  answer gives the placed symbols that use a deleted symbol.
- `rename_library_footprint`: gives a footprint of a project library a new name, as
  "Rename" of the footprint editor. The answer gives the uses of the old name in the
  project as a warning: KiCad does not change them.
- `delete_library_footprint`: deletes a footprint from a project library, as "Delete"
  of the footprint editor. The answer gives the uses of the footprint in the project.

#### Schematic edits (3)

These tools need KiCad 10.0. They check all changes and all files first, then write all
files or no file. They refuse a file that KiCad has open.

- `set_symbol_attributes`: writes the attributes of placed symbols, as the Symbol
  Properties dialog: "Do not populate" and "Exclude from" bill of materials, board,
  position files and simulation. It also writes the attributes of a variant.
- `assign_footprint`: writes the footprint of placed symbols, as CvPcb ("Assign
  Footprints") saves it. The footprint must be in a library that KiCad loads. When the
  footprint filters or the pin count do not match, the answer has a warning.
- `update_symbols_from_library`: updates placed symbols from their library symbols, as
  "Update Symbols from Library" of the schematic editor, with the options and the
  defaults of that dialog.

#### Live board edits through the IPC API (9)

These tools operate on the board that is open in the PCB editor of a running KiCad
10.0.6. KiCad does each change, and one tool call is one undo step. The API of KiCad 10
cannot run DRC: after a change, run DRC.

- `ipc_status`: shows the state of the connection to the running KiCad, if the IPC
  tools can operate now, and the limits of the running KiCad version. Use it first.
- `ipc_get_selection`: shows the items that the user selected in the PCB editor.
- `ipc_select_items`: selects footprints by reference, and the tracks, arcs, vias and
  shapes of nets. The selection is not a change of the board.
- `ipc_place_footprints`: moves footprints to the other side of the board. With KiCad
  10.0.6, the tool can only change the side, not the position, the rotation or the
  lock.
- `ipc_add_tracks`: adds straight tracks and through vias on one net.
- `ipc_add_zone`: adds a copper zone with a solid fill on one net and one copper layer.
  The zone settings are required arguments. KiCad does not fill the new zone.
- `ipc_add_board_outline`: adds the board outline as one closed polygon on Edge.Cuts,
  to a board that has no Edge.Cuts shapes.
- `ipc_refill_zones`: fills all zones, as "Fill All Zones", and waits for the end of
  the fill.
- `ipc_save_board`: saves the board into its file, as File > Save.

#### Background jobs (1)

- `job_status`: lists the background jobs, gives the state or the result of one job,
  or cancels a job.

A tool call that takes longer than 20 s becomes a background job. The answer starts
with "⏳" and gives the job ID. The work continues, also when the MCP client stops its
wait (Claude Desktop stops after 60 s). A second call of the same tool with the same
arguments while the job runs starts no second run. The jobs are in the memory of the
server process: a restart of the server loses them. A finished job stays for 1 h.

A cancel stops the job at its next step. Work that kicad-cli, the Python of KiCad or a
file write already does can still end and change files.

### New arguments

- `refill_zones` of `run_drc`, `get_drc_violations` and `export_drc_report`: with
  `True`, kicad-cli fills all zones again before the DRC (`--refill-zones`), as the DRC
  dialog of KiCad does by default. The fill is only in memory: the board file does not
  change. The default (`False`) checks the zone fills of the file. Each answer has the
  line "Zones". With `refill_zones`, `export_drc_report` writes
  `<board>_drc_refill_report.json` by default. Needs KiCad 10.0.
- `refill_zones` of `export_gerber`: with `True`, kicad-cli fills all zones again before
  the plot (`--check-zones`), as the Plot dialog of KiCad does by default. The board
  file does not change. Needs KiCad 10.0.
- `severity` of `detect_pin_conflicts`: `"error"` or `"warning"`. Empty gives all
  violations.

### Changes

- `detect_pin_conflicts` now runs the ERC of kicad-cli and gives the items about the
  connections of the symbol pins. It uses the pin map, the severities and the
  exclusions of the project. Before, the tool used its own rules on the netlist: two
  driver pins on a net were an error, and a net with one pin was a warning. In the
  default pin map of KiCad, two open collector pins are not a conflict. With KiCad 8 or
  9, the answer has a warning.
- `export_gerber` now uses the plot settings that the board saves, as the Plot dialog
  of KiCad. The drill files use the drill origin of the board (the auxiliary origin
  when the plot settings use it). Before, the tool used the default options of
  kicad-cli and the absolute origin. The answer gives the plot settings, the zone
  fills, the drill origin and the Gerber job file.
- `get_symbol_details` now gives each field of the placed symbol as KiCad 10 loads it:
  the mandatory fields, then the user fields (for example MPN). Each text is a JSON
  string. Before, the field list had only the Reference field. With KiCad 8 or 9, the
  tool gives the five mandatory fields and a warning. A unit with different field texts
  gets a warning line.
- `get_erc_violations` and `get_drc_violations` count only the active violations. The
  table still shows an excluded violation with "(excluded)". `get_erc_violations`
  refuses an unknown severity.
- `get_drc_violations`: a type filter that matches no active violation gives "✅" only
  when the board has no other active violation. Else the answer is "⚠️" with their
  count, also for a type with a typing error.
- The board tools give the standard names of the copper layers (F.Cu, In1.Cu, B.Cu),
  also when the board has user names for them. `list_pcb_footprints` refuses a
  `filter_layer` other than F.Cu or B.Cu. Before, it gave an empty list.
- The board tools count only the copper zones, as the Zone Manager of KiCad: no rule
  area, no teardrop, and no zone that is only on non-copper layers. Each zone has all
  of its copper layers.
- `find_tracks_by_net` also gives the copper zones of the net, and finds a net that has
  only zones. The line "Track Layers" replaces "Layers Used".
- With no `pcbnew`, the board tools now give the same answers as with `pcbnew`, except
  the board size, the net count, the design rules and the fill state of the zones. The
  warning names these limits. Before, the text reader of each tool had its own
  output, with different counts and word lists, and no RF nets in
  `analyze_pcb_signal_integrity`.
- The board tools do not block the server while they read a board. A long board call
  can become a background job.
- `get_netlist_nets`, `analyze_hierarchical_nets` and `search_symbols`: a filter
  pattern that is not a regular expression gives an error, and a search that takes
  longer than 15 s gives an error. The searches do not block the server.
- `add_component_from_library` with KiCad 10.0 copies the library symbol as a save of
  kicad-cli gives it, thus with the texts as KiCad loads them. A symbol of an older
  library with "~" as an empty text or with a second body style is not refused now.
- With KiCad 10, the tools read the text of a mandatory field as KiCad 10 loads it: "~"
  of an older file is an empty text, and the white space at the two ends goes.
- The descriptions of the tools now tell how each tool operates, what it refuses, and
  the properties of its result that are correct but can look strange.

### Fixes

- The pcbnew reader gave F.Cu as the layer of each zone. Thus
  `analyze_pcb_power_integrity` gave a false warning about the GND zones on each board
  with more than 2 copper layers, and `find_tracks_by_net` gave wrong zone layers.
- `add_global_label` and `add_hierarchical_label` now take the angle of a label on a
  pin from the direction of the pin, as KiCad does. Before, a label on the long side of
  a tall symbol pointed along the body.
- `add_label` wrote "left" justification at each angle, thus a label at 180 degrees
  had its text over the wire. The label tools now write the justification and the
  integer angle as KiCad writes them. `add_label` refuses an angle that is not 0, 90,
  180 or 270.
- `add_global_label` now writes the hidden field Intersheetrefs at the point of the
  label, as KiCad makes it. Before, the field was at the point 0, 0.
- `set_symbol_fields` with KiCad 10 finds a field by the name that KiCad gives it at
  the load: a second "MPN" field is "MPN_1". Before, the tool added a new field for
  "MPN_1", and refused "MPN" when the symbol had two such fields.
- With KiCad 10, the library tools read the library tables with the rules of KiCad 10.
  Before, they showed libraries that KiCad 10 does not load.
- `get_netlist_nets` gave a traceback for a pattern that is not a regular expression.

All tools are in [docs/tools.md](https://github.com/turbyho/kicad-workbench/blob/main/docs/tools.md).

## 0.1.0 (2026-11-08)

KiCad Workbench is an MCP server that lets an AI agent work with KiCad 8, 9 and 10
projects. The agent reads schematics, boards and libraries, runs the checks of KiCad,
makes the bill of materials (BOM), and writes changes to the schematic. This is the
first release.

KiCad Workbench started as a fork of
[Seeed-Studio/kicad-mcp-server](https://github.com/Seeed-Studio/kicad-mcp-server) (MIT).
The notes below give the changes for a user of that server.

### Install

- The package, the command and the Python module have new names:
  `kicad-workbench` (PyPI), the command `kicad-workbench`, the module
  `kicad_workbench`. The server gives the name `kicad-workbench` to the client (before:
  `kicad-mcp-server`). The documentation registers it in the client with the key
  `kicad`: the tools are then `mcp__kicad__<tool>` in Claude Code.
- Requirements: Python 3.10 or later, KiCad 8, 9 or 10 with kicad-cli. For exact board
  data, install the server into a Python that can import the module `pcbnew` of
  KiCad ([docs/installation.md](https://github.com/turbyho/kicad-workbench/blob/v0.3.0/docs/installation.md)).
- Dependencies: `kicad-skip`, `python-dotenv`, `jinja2` and the extra `cli` of `mcp`
  are not necessary now. New: `packaging` and `resvg-py`. The extras `hardware` and
  `all` are removed. The extra `test` has `hatchling` (new) and no `pytest-mock`. The
  extra `dev` is the extra `test` and ruff (one version): it has no `black` and no
  `mypy`.

### Removed

- The server does not read a file `.env` now (the template `.env.example` and the
  dependency `python-dotenv` are removed), and the resource `kicad://config` is
  removed. No tool read their values (`KICAD_PROJECT_PATHS`, `DEFAULT_SUMMARY_DETAIL_LEVEL`,
  `INCLUDE_NETS_IN_SUMMARY`, `INCLUDE_POWER_IN_SUMMARY`, `DEFAULT_TEST_FRAMEWORK`,
  `DEFAULT_TEST_TYPE`).
- The 8 firmware tools are not in this release: `analyze_pin_functions`,
  `extract_pinmux_config`, `extract_gpio_config`, `extract_i2c_devices`,
  `extract_spi_devices`, `extract_power_domains`, `validate_pin_configuration` and
  `generate_device_tree`. They guessed the data from the net names and the values,
  gave values that come from no datasheet, and `generate_device_tree` gave a device
  tree that `dtc` refuses. A new design for more than one SDK (Zephyr, STM32Cube,
  ESP-IDF, Linux and others) is planned. `detect_pin_conflicts` stays: it reads the
  pin types of the netlist of KiCad.

### New tools (12)

The server has 51 tools: 39 of the 47 tools of the fork, and 12 new tools.

- Libraries: `list_libraries`, `search_library_symbols`, `search_library_footprints`,
  `get_library_symbol`, `get_library_footprint`, `render_library_item` (PNG images of
  a symbol or a footprint at 300 DPI or more).
- Checks: `check_pin_pad_mapping` (a library symbol and a footprint),
  `check_schematic_pin_pad_mapping` (each symbol of a schematic, as "Update PCB from
  Schematic"), `check_library_links` (the links to the symbol and footprint libraries
  and the 3D models).
- BOM and fields: `export_bom` (the BOM of kicad-cli, also for the variants of KiCad
  10), `check_symbol_fields` (the check of the confirmed MPNs), `set_symbol_fields`
  (the fields of placed symbols, as KiCad writes them).

### KiCad is the specification

- The tools use KiCad where KiCad has an interface: kicad-cli for the netlist, the
  BOM, ERC, DRC and the exports, and `pcbnew` for boards and footprints. Where KiCad
  has no interface, the tools use the rules of the KiCad source for the installed
  KiCad version. We compare these rules with KiCad 8.0.9, 9.0.9 and 10.0.7.
- The tools read a file as the installed KiCad loads it. The server does not convert
  files:
  - A schematic, a board or a library of an older version than the installed KiCad
    gives a warning with the step for the user (the conversion in KiCad, or
    `kicad-cli sym upgrade` and `kicad-cli fp upgrade` for a library).
  - A tool that writes refuses an older schematic or board.
  - A file of a newer version than the installed KiCad is an error.
- With no KiCad, each tool that needs KiCad gives an error that tells the user to
  install KiCad 8 or later. The minimum is KiCad 8.
- The installed KiCad version: each tool that uses KiCad refuses a KiCad that the
  server has no rules for (for example 11.0, or a nightly build other than 10.99) and
  a release candidate. The tools of the parts registry and the tools that read a
  netlist file need no KiCad. A newer patch release (for example 10.0.8) and a
  development build of a release branch get the rules of the newest compared patch
  release, and each answer of a tool that uses this KiCad gets a warning. The server reads the full version from `kicad-cli version --format about`.
- The server finds kicad-cli in the environment variable `KICAD_CLI`, then in `PATH`,
  then in the standard install folder of KiCad (on Windows the newest version folder
  that has kicad-cli). The Python of KiCad for `pcbnew` comes from `KICAD_PYTHON`,
  else the Python of the server process when it can import `pcbnew`, else the Python
  of the installation of kicad-cli. A `KICAD_CLI` or `KICAD_PYTHON` with a path that is
  not a file is an error: the server does not use a different KiCad then.
- The text of a result is honest: an error starts with "❌", a warning with "⚠️", and
  a "✅" comes only after a full check. A tool tells when a result can be incomplete,
  for example with an annotation error of the schematic.

### Schematics and edits

- The tools read the files with an own S-expression parser (the lexer rules of
  KiCad), not with `kicad-skip`.
- A placed symbol has the reference and the unit of each sheet path, as KiCad gives
  them: a sheet that the hierarchy uses two times gives two references.
- The edits (`add_component_from_library`, `add_wire`, the label tools,
  `set_symbol_fields`) write the format of the file version. Components, wires and
  labels get the junctions and the connection grid of the schematic editor. A tool
  refuses a file that KiCad has open (the lock file of KiCad), and it saves a file as
  KiCad does: a temporary file, then a rename.
- `run_erc` and `get_erc_violations` add the annotation check of the ERC dialog,
  which kicad-cli does not run, with the severities and the exclusions of the
  project.

### Boards

- The board tools use the `pcbnew` of the installed KiCad. A `pcbnew` of a different
  KiCad version than kicad-cli is an error. With no `pcbnew`, they read the board file
  as text and give a warning with the limits of each tool.
- `list_pcb_footprints` gives the full library ID and the number of pads of each
  footprint.
- `render_pcb` needs KiCad 9 or later, and writes PNG or JPEG images.
- `export_pcb_3d` gives a warning for each 3D model that kicad-cli did not add to the
  STEP file.

### Other

- kicad-cli writes its messages and reports in English, also when the user selected
  a different language in KiCad.
- The server tells the agent about a newer release on PyPI (one check a day). A value
  other than "" and "0" in the environment variable `KICAD_WORKBENCH_NO_UPDATE_CHECK`
  stops this check.
- The descriptions of the tools are in ASD-STE100 Simplified Technical English.

All tools are in [docs/tools.md](https://github.com/turbyho/kicad-workbench/blob/main/docs/tools.md).
