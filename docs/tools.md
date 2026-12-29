# Tools

Version 1.0 is in development. It reads a schematic and a board, draws a schematic, changes the fields and the attributes of
the components, adds variants, updates the board from the schematic, places the footprints and the texts of a board, routes its tracks,
makes the files to order it, copies and draws library items, and converts a project of an older version.

| Tool | Content |
|---|---|
| `get_schematic_info(project)` | The sheets with their title blocks, the numbers of the components and the nets, and the variants |
| `list_components(project, match?, start?)` | The components with their value, footprint, symbol and marks (DNP, not in BOM, not on board) |
| `get_component(project, reference)` | All fields of one component, and its pins with their nets |
| `list_nets(project, match?, start?)` | The nets with their net class and pins |
| `run_erc(project, match?, start?)` | The electrical rules check of KiCad: the numbers for each rule, and the violations with their sheet, position and items |
| `export_bom(project, output_path?, fields?, group_by?, exclude_dnp?, variant?, start?)` | The bill of materials that KiCad makes, as a table and as a CSV file |
| `set_symbol_fields(project, changes, variant?)` | Write the fields of components (Value, Footprint, MPN and all others), and give each field before and after |
| `set_symbol_attributes(project, changes, variant?)` | Write the attributes of components: do not populate, not in the BOM, not on the board, not in the position files, not in the simulation |
| `add_variant(project, name, description?)` | Add a variant to the design |
| `swap_pins(project, reference, pin_1, pin_2)` | Swap the nets of two pins of a component, for a board with fewer crossings |
| `view_schematic(project, sheet?, region?, pins_of?, start?)` | A picture (PNG) of a sheet or of a part of it, with the positions of the symbols and of the pins |
| `place_symbols(project, symbols, sheet?)` | Place components, power symbols and flags from the libraries |
| `connect_pins(project, wires?, labels?, no_connects?, sheet?)` | Draw wires, labels and no-connect flags, and give the nets that changed |
| `remove_schematic_items(project, references?, places?, sheet?)` | Remove components, wires, labels and no-connect flags |
| `list_schematic_texts(project, sheet?, start?)` | The free texts, the text boxes and the frames of a sheet with their places and their boxes |
| `change_schematic_texts(project, frames?, texts?, change?, remove?, sheet?)` | Add frames with titles and texts, change them and remove them |
| `move_schematic_blocks(project, blocks, sheet?)` | Move blocks (a frame or a region with all its items) to other places, with the same nets |
| `add_schematic_sheet(project, name, x, y, pins?, width?, height?, file?, sheet?)` | Add a new, empty sheet with its pins below a sheet |
| `add_sheet_pins(project, sheet, pins)` | Add pins to a sheet that is there |
| `set_title_block(project, title?, revision?, date?, company?, comments?, sheets?, document?)` | Fill in the title block of the schematic or of the board |
| `set_page_format(project, page_format, orientation?, width?, height?, sheet?)` | Give a sheet an other page format. A page that is too small for the drawing is refused |
| `check_symbol_fields(project, start?)` | The components whose Value or MPN changed after the last confirmation of the user |
| `create_project(folder, name)` | Make a new project with an empty schematic, with the default settings of KiCad |
| `convert_project(project)` | Convert a project of KiCad 10 or older to the format of KiCad 11 |
| `get_board_info(project)` | The size, the layers, the stackup, the numbers of the items, the minimum rules and the title block of the board |
| `list_footprints(project, match?, start?)` | The footprints with their side, position, rotation and marks (locked, DNP, not in BOM and others) |
| `get_footprint(project, reference)` | The fields of one footprint, and its pads with their nets and positions |
| `list_board_nets(project, match?, start?)` | The nets with their net class, pads, tracks, length, widths, layers, vias and zones |
| `run_drc(project, match?, start?)` | The design rules check of KiCad: the numbers for each rule, and the violations with their position and items |
| `get_ratsnest(project, match?, start?)` | The connections that have no copper, with their ends, their length and the nets that they cross |
| `view_board(project, side?, layers?, region?, ratsnest?, labels?)` | A picture (PNG) of the board or of a part of it, with the ratsnest, a grid in mm, the numbers of the pads and the names of the nets |
| `view_board_3d(project, side?, tilt?, turn?, region?)` | A 3D picture (PNG) of the board or of a part of it with its components, from each direction |
| `get_design_rules(project)` | The minimum rules of the board, the net classes with their sizes and nets, and the custom rules |
| `change_design_rules(project, minimums?, net_classes?, nets?, test_only?)` | Set the minimum rules, add or change net classes, and give the nets their class. The answer gives the violations that the new rules find |
| `change_custom_rules(project, rules?, remove?, test_only?)` | Custom rules for the DRC: the gap, the uncoupled length and the skew of a differential pair, or a length, a track width or a clearance for selected items. The tool warns when a rule finds nothing on the board |
| `change_stackup(project, copper, dielectrics, finish?, impedance_control?, test_only?)` | Set the thickness of the copper and the layers between the copper. The board must be closed: the API of KiCad 11 cannot change a stackup |
| `change_board_outline(project, left?, top?, width?, height?, corner_radius?, test_only?)` | Change the size, the place or the corners of a rectangular outline. A zone over the full board follows it |
| `change_board_shape(project, outline?, add_cutouts?, remove_cutouts?, test_only?)` | An outline of any form (corners with a radius, notches, a circle), and cutouts in the board. A mounting hole is a component of the schematic, not a cutout |
| `create_board(project, width, height, corner_radius?, copper_layers?, left?, top?)` | A new board for a project that has only a schematic: the layers and a rectangular outline |
| `update_board_from_schematic(project, test_only?, update_footprints?, delete_extra_footprints?)` | "Update PCB from Schematic" of KiCad: the new footprints, the values, the fields and the nets, with a comparison of the board and the schematic |
| `place_footprints(project, changes)` | Set the position, the rotation, the side and the lock of footprints |
| `move_footprints(project, references, dx?, dy?, rotation?, around?)` | Move and turn a group of footprints as one part |
| `list_board_texts(project, region?, match?, hidden?, start?)` | The references, the values and the free texts of a board with their places and their boxes |
| `change_board_texts(project, change?, add?, remove?)` | Place, turn, size and hide the references, and add, change or remove free texts |
| `list_copper(project, region?, match?, start?)` | The pads, the tracks and the vias of a region with their exact places |
| `route_tracks(project, routes?, remove?, test_only?)` | Add tracks and vias along the paths of the agent, and remove tracks. KiCad examines the change first |
| `list_zones(project)` | The copper zones with their net, their copper area and their separate parts |
| `fill_zones(project)` | Fill all copper zones again (key B of the board editor), and tell how many zones changed |
| `change_zones(project, add?, remove?, test_only?)` | Add copper zones, for example a ground plane, and remove zones. KiCad examines the change first |
| `change_keepouts(project, add?, remove?, test_only?)` | Add and remove keepout areas: no tracks, no vias, no copper of the zones, no pads or no footprints in them, for example below an antenna |
| `add_stitching_vias(project, net?, frequency_mhz?, pitch?, region?, avoid?, via_diameter?, via_drill?, test_only?)` | Connect the ground planes with a grid of vias. The pitch comes from the highest frequency. KiCad examines the vias first |
| `add_via_fence(project, along, net?, frequency_mhz?, pitch?, via_diameter?, via_drill?, test_only?)` | Add a row of ground vias on each side of a track, for example along an RF track. The pitch comes from the frequency |
| `export_fabrication(project, output_folder?, variant?)` | The files to order a board: the Gerber and drill files as a ZIP file, and the positions of the components as a CSV file |
| `set_component_model(project, references, model, offset?, rotation?)` | A 3D model from a STEP file for components of the board. The tool finds its place on the pads and in the holes, compares it with them, and gives two pictures |
| `export_step(project, output_folder?, variant?, origin?, include_dnp?)` | A STEP file of the board with its components, for the design of an enclosure. The answer lists the components that are not in the file because their 3D model is missing |
| `export_schematic_pdf(project, output_folder?, variant?, black_and_white?)` | A PDF file of the full schematic, one page for each sheet |
| `search_library(project, query, kind?, library?, start?)` | The symbols or the footprints of all libraries whose name, description or keywords have all words |
| `get_library_symbol(project, lib_id, picture?)` | One symbol: its fields, its pins, a picture, and its pins against the pads of its footprint |
| `get_library_footprint(project, lib_id, picture?)` | One footprint: its pads, its 3D models and a picture |
| `copy_to_project_library(project, lib_id, library, kind?)` | Copy a symbol (with its parents) or a footprint into a library of the project |
| `create_symbol(project, library, name, reference, pins, description, …)` | Draw a new symbol from the datasheet of a part |
| `create_footprint(project, library, name, pads, body, description, …)` | Draw a new footprint from the datasheet of a part |
| `job_status(job_id?, cancel?)` | The background jobs, the state or the result of one job, or the cancel of a job |

A tool call that takes longer than 20 s becomes a background job. The answer starts with
"⏳" and gives the job ID, and the work continues. A finished job stays 1 h (the 50 newest
finished jobs). The jobs are in the memory of the server process: a restart of the server
loses them.

## Source of the data

`project` is the project file, the schematic, the board or the project folder. The tools read
the schematic or the board through KiCad 11:

- When a window of KiCad has the document open and its API is on (Preferences, Plugins), the
  result has also the changes that are not saved.
- Else the server starts `kicad-cli api-server` for the call. The result is the state of the
  files. A tool that only reads changes no file.

When a window has the document open, `run_erc` and `run_drc` start the check in that window,
and the window shows the new markers.

The line "Source" of the answer of a tool that reads tells which one it is.

## Board

- A board needs no schematic and no project: `project` can be a `.kicad_pcb` file alone.
- The positions are in millimeters from the top left corner of the page, and Y increases
  downwards, as in the board editor.
- The length of a net is the sum of its tracks, with no height of the vias.
- A net with tracks is not always complete: `run_drc` gives the missing connections
  ("unconnected_items").

- The picture is always seen from the front. Thus its positions agree with the other tools.
- After a placement, the answer compares the ratsnest (the number, the length, the crossings) and
  gives the violations of the DRC that the change made. The tracks do not move with a footprint, and
  the zones keep their old fill: call `fill_zones` when the placement is complete.
- `run_drc` fills a copy of the board and compares the copper. It gives a warning when the fill of the
  board is old: then the errors at the zones can be wrong.

- `route_tracks` makes the change on a temporary copy of the board first, fills the zones and runs
  the DRC. A path with a new error does not go to the board: the answer has a picture of it, with
  the errors in circles. The agent plans the path: the tool has no automatic search for a path.

## From a schematic to a board

1. `create_board` makes the board.
2. `update_board_from_schematic` brings the footprints and the nets. `change_design_rules` sets the
   rules of your manufacturer and the net classes. For an RF track, `change_stackup` sets the
   layers of your manufacturer first: the width of the track depends on them. For a differential
   pair, `change_custom_rules` sets its limits: the DRC does not compare it with the net class.
3. `place_footprints`, then `view_board` with the ratsnest. When nets cross, `swap_pins` on a
   connector or on a part with equal pins can help.
4. `change_keepouts` makes the areas with no copper, for example for an antenna. `change_zones` adds
   the ground plane.
5. `route_tracks` adds the tracks. `add_via_fence` adds the ground vias along an RF track, then
   `add_stitching_vias` connects the ground planes.
6. `change_board_texts` moves the references to free places, and adds the names of the signals at a
   connector.
7. `view_board_3d` shows the board from its two sides and from its edges: the connectors, the high
   parts and the texts.
8. `run_drc` and `export_fabrication`.

Not possible: texts on copper. Use the board editor.

## Changes

- When a window has the document open, the change goes into that window as one step of
  Ctrl+Z. It is not saved: save the document in KiCad. A footprint that goes to the other side of
  the board makes one more step, and also the new fill of the zones after `route_tracks`.
  `place_symbols` makes two steps.
- With no window, the tool saves the files.
- When a window has the schematic open and its API does not answer, the tool refuses the
  change.
- The tool refuses a schematic in the format of KiCad 10 or older, because a save converts it
  and KiCad 10 cannot open it after that. Use `convert_project` first.
- The board gets the changes of a schematic with `update_board_from_schematic`. KiCad does the
  update. Then the tool compares the net of each pin with its pad. With `test_only`, the board
  does not change.
- The update refuses a schematic with an annotation that is not complete ("R?", or two components
  with one reference).
- With `variant`, a change applies only to that variant of the design. A variant keeps its own
  values when the default variant changes, and the answer names them.
- `add_variant` adds a variant that is equal to the default variant. The board has its own list of
  variants, and the tool does not change it.
- `swap_pins` moves the label with its wire, or the no-connect flag, from each of two pins to the
  other pin. The tool does not know which pins have the same function: the agent reads the
  datasheet and asks you. It refuses a pin with a wire to an other component, a power symbol or
  a sheet pin, and two pins whose wires go to two buses. Before and after the change, it compares the netlist of KiCad: only the two pins
  can change. Then `update_board_from_schematic` brings the new nets to the board.
- A net class has the name of its net. When a net gets a new name in the schematic,
  `update_board_from_schematic` tells which nets lost their class, and `change_design_rules` repairs it.

## Drawing a schematic

`create_project` makes a new project with an empty schematic.

The agent selects the positions: the tools have no automatic layout. The steps are
`view_schematic` (a free place), `place_symbols` (it gives the positions of all pins),
`connect_pins`, `run_erc`, and `view_schematic` again.

- A place is a pin ("U1.14") or a position in mm on the grid of 1.27 mm, from the top left corner of the
  page, with y downwards.
- `view_schematic` and `list_schematic_texts` give the size of the page and the places of its frame and
  its title block, also for the drawing sheet of the project (`.kicad_wks`). The tools refuse a symbol, a text, a frame or a block outside of the page.
- `connect_pins` connects only what the agent names. It refuses a wire that would touch an other
  pin, a label or the end of an other wire on its way, and it refuses to connect two nets that have
  different names. Then it compares the netlist of KiCad before and after. When a connection is
  wrong, the schematic gets its old state again.
- `place_symbols` puts the reference and the value next to the body of the symbol, on a side with no
  pin. A new component gets the first free number.
- KiCad keeps a straight wire as one item: `remove_schematic_items` removes all of it. The answer gives
  the labels that have no wire after that.
- The tools refuse a sheet file that the design uses more than one time.
- `change_schematic_texts` puts a frame with a title around each function block, and adds notes. It
  tells when a text is over an other text or over the line of a frame. A change of a frame does not move
  the items in it.
- `move_schematic_blocks` moves a frame or a region with all its items, for orderly rows after the
  drawing. More blocks in one call can change their places. It refuses a wire that goes over the edge of
  a block, and a new place that is not free.
- `set_title_block` fills in the title, the revision, the date, the company and the comments, of all
  sheets, of named sheets or of the board. KiCad has no Ctrl+Z for the title block and for the page
  format: the answer has the old values.
- `set_page_format` keeps the own drawing sheet of the project. It tells which items are over the title
  block of the new page.
- `add_schematic_sheet` makes a new sheet with its file. A sheet pin connects to the hierarchical label
  with the same name in the sheet: `connect_pins` draws it. The tool refuses a file that is there
  already, because KiCad would write over it. With an open window, KiCad makes the file at the save.
- Not possible: the removal of a sheet, a second use of a sheet file, buses, a new project, and a move
  that makes the wires longer. Use the schematic editor.

## Libraries

- The tools read the libraries of the global tables and of the project. They write only to a library of
  the project, and they make a new library when the project does not have it.
- `copy_to_project_library` copies the parents of a derived symbol too. With no parent, KiCad cannot load
  the library. The tools refuse a library that has such a symbol, and they name the symbol.
- `create_symbol` draws a rectangle with the pins that the agent gives. `create_footprint` draws the
  pads that the agent gives, with the openings for the solder paste and the solder mask margin of the
  datasheet, and it adds the outline, the silkscreen, the mark of pad 1 and the
  courtyard. The sizes of the lines and the distances follow the
  [KiCad Library Convention](https://klc.kicad.org/).
- KiCad writes the library, and a new start of KiCad reads it again. When the result is not correct, the
  library is as before.
- The agent reads the pins and the dimensions from the datasheet. KiCad cannot know if they are
  correct: compare the picture and the table of the answer with the datasheet before you order a board.
- Windows of the schematic and of the board can stay open, and they load the changed library again.
  A symbol or a footprint that is open in its editor stops the change.
- The API of KiCad cannot delete or rename an item. Use the symbol editor or the footprint editor.

## Order a board

`export_fabrication` lets KiCad make the files from a copy of the board: it fills the zones again and
runs the DRC. Your window and your files do not change. When the board has DRC errors or missing
connections, the answer has a warning in place of "✅".

- The ZIP file has the copper layers, the solder mask, the solder paste, the silkscreen, the outline
  and the drill files. The plot settings of the board have no effect: they can leave out the outline
  or the solder mask. A layer with notes for the manufacturer is not in the ZIP file.
- All files have the drill and place origin of the board as their zero point.
- The CSV file leaves out the components with DNP. Some manufacturers want other names for the
  columns, or an other rotation for some parts: look at the picture of the assembly in the order.
- For the assembly you also need the BOM: `export_bom` with the same variant.

## Confirmed parts

A change of a Value or of a part number is easy to miss before an order. `check_symbol_fields`
finds it: it compares each component with its last confirmation.

| Field | Content |
|---|---|
| `Value` | The general value, for example `100nF 10V` |
| `MPN` | The orderable part numbers, the fitted part first, then the alternatives. `-` for a component that needs no part. |
| `Value_Confirmed`, `MPN_Confirmed` | Hidden: the copies of the last confirmation |

The tool changes nothing. It gives the fields that a confirmation writes, and the agent writes them
with `set_symbol_fields` after you confirmed the parts.

## With datasheet-lens

[datasheet-lens](https://github.com/turbyho/datasheet-lens) is an MCP server that gives the
content of datasheets. It is optional. Its `project_check` compares the BOM of `export_bom` with
the datasheets of the project, and it names the fields to write with `set_symbol_fields`: `MPN`,
`Value_Confirmed` and `MPN_Confirmed`. When datasheet-lens is available, use `project_check` in place
of `check_symbol_fields`.

## A project of KiCad 10 or older

The tools that read a schematic also read the older formats, and they convert nothing.
`convert_project` converts the full project to the format of KiCad 11:

- It converts the sheet files, the board, and the libraries of the project tables that are in
  the project folder. After an error, the project has its files from before.
- The old files are in a ZIP file in the project folder. To go back, unpack it into the project
  folder.
- Save the project and close it in KiCad for the conversion. The tool checks this, and it refuses
  a project that is open.
- After the conversion, fill all zones again (`fill_zones` or the key B) and run the DRC.
- KiCad 10 cannot open the converted project. When you need the two versions, convert a copy.

## Server of KiCad

The server finds `kicad-cli` in the standard folders. For an other folder, set the
environment variable `KICAD_CLI`.
