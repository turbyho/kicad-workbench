# Tools

The server has 75 tools. This list shows what an agent can do. You do not have to know the names: the agent
selects the tools. Your MCP client shows the arguments of each tool.

## Projects

Start a project, bring an older one to KiCad 11, or compare two states.

| Tool | What it does |
|---|---|
| `create_project` | Make a new project with an empty schematic, with the default settings of KiCad |
| `convert_project` | Convert a project of KiCad 6 to 10 to the format of KiCad 11 |
| `compare_designs` | Show what changed since an earlier state (a revision of git, a folder, a ZIP file): the components, the pins with an other net, the footprints, the tracks, the zones, the rules |
| `set_title_block` | Fill in the title block of the schematic or of the board |
| `set_page_format` | Give a sheet an other page format. A page that is too small for the drawing is refused |

## Schematic: read and check

These tools do not change the design. `run_erc` shows its markers in an open window.

| Tool | What it does |
|---|---|
| `get_schematic_info` | Show the sheets with their title blocks, the numbers of the components and the nets, and the variants |
| `list_components` | Show the components with their value, footprint, symbol and marks (DNP, not in BOM, not on board) |
| `get_component` | Show all fields of one component, what each variant changes, and its pins with their nets |
| `list_nets` | Show the nets with their net class and pins |
| `view_schematic` | Show a picture (PNG) of a sheet or of a part of it, with the positions of the symbols and of the pins |
| `run_erc` | Do the electrical rules check of KiCad: the numbers for each rule, and the violations with their sheet, position and items |
| `export_bom` | Make the bill of materials that KiCad makes, as a table or as a CSV file |
| `check_symbol_fields` | Show the components whose Value or MPN changed after the last confirmation of the user |

## Schematic: change

The tools that draw compare the netlist before and after the change. When a connection is not as the agent
named it, the old state comes back.

| Tool | What it does |
|---|---|
| `place_symbols` | Place components, power symbols and flags from the libraries |
| `connect_pins` | Draw wires, labels and no-connect flags, and give the nets that changed |
| `remove_schematic_items` | Remove components, wires, labels and no-connect flags |
| `replace_symbol` | Give a component an other library symbol. The new pins get the nets of the old pins, with short wires, and the component keeps its place on the board |
| `update_symbols_from_library` | Give the placed components the changed symbols of their library. The wires, the fields and the footprints on the board stay |
| `swap_pins` | Swap the nets of two pins of a component, for a board with fewer crossings |
| `set_symbol_fields` | Write the fields of components (Value, Footprint, MPN and all others), and give each field before and after |
| `set_symbol_attributes` | Write the attributes of components: do not populate, not in the BOM, not on the board, not in the position files, not in the simulation |
| `add_variant` | Add a variant to the design |
| `add_schematic_sheet` | Add a new, empty sheet with its pins below a sheet |
| `add_sheet_pins` | Add pins to a sheet that is there |

## Schematic: arrange

For a schematic that a person can read.

| Tool | What it does |
|---|---|
| `list_schematic_texts` | Show the free texts, the text boxes and the frames of a sheet with their places and their boxes |
| `change_schematic_texts` | Add frames with titles and texts, change them and remove them |
| `list_symbol_texts` | Show the visible fields of the symbols with their places and boxes, and what each one covers: texts, symbols, pins, wires, labels |
| `change_symbol_texts` | Move, turn, size, show or hide the fields of symbols, and put references and values next to their symbols |
| `move_schematic_blocks` | Move blocks (a frame or a region with all its items) to other places, with the same nets |

## Board: read and check

These tools do not change the design. `run_drc` shows its markers in an open window. As the DRC of the
editor, it then also removes an exclusion that finds no violation.

| Tool | What it does |
|---|---|
| `get_board_info` | Show the size, the layers, the stackup, the numbers of the items, the minimum rules and the title block of the board |
| `list_footprints` | Show the footprints with their side, position, rotation and marks (locked, DNP, not in BOM and others) |
| `get_footprint` | Show the fields of one footprint, and its pads with their nets and positions |
| `list_board_nets` | Show the nets with their net class, pads, tracks, length, widths, layers, vias and zones |
| `list_copper` | Show the pads, the tracks and the vias of a region with their exact places |
| `list_zones` | Show the copper zones with their net, their copper area and their separate parts, and the keepout areas |
| `get_ratsnest` | Show the connections that have no copper, with their ends, their length and the nets that they cross |
| `get_design_rules` | Show the minimum rules of the board, the net classes with their sizes and nets, and the custom rules |
| `view_board` | Show a picture (PNG) of the board or of a part of it, with the ratsnest, a grid in mm, the numbers of the pads and the names of the nets |
| `view_board_3d` | Show a 3D picture (PNG) of the board or of a part of it with its components, from each direction |
| `run_drc` | Do the design rules check of KiCad: the numbers for each rule, and the violations with their position and items |

## Board: setup

The outline, the layers and the rules.

| Tool | What it does |
|---|---|
| `create_board` | Make a new board for a project that has only a schematic: the layers and a rectangular outline |
| `update_board_from_schematic` | Do "Update PCB from Schematic" of KiCad: the new footprints, the values, the fields and the nets, with a comparison of the board and the schematic. The other footprints of the schematic come only with `update_footprints` |
| `change_board_outline` | Change the size, the place or the corners of a rectangular outline. A zone over the full board follows it |
| `change_board_shape` | Set an outline of any form (corners with a radius, notches, a circle), and cutouts in the board. A mounting hole is a component of the schematic, not a cutout |
| `change_stackup` | Set the thickness of the copper and the layers between the copper. The board must be closed: the API of KiCad 11 cannot change a stackup |
| `change_design_rules` | Set the minimum rules, add or change net classes, and give the nets their class. The answer gives the violations that the new rules find |
| `change_custom_rules` | Set custom rules for the DRC: the gap, the uncoupled length and the skew of a differential pair, or a length, a track width or a clearance for selected items. The tool warns when a rule finds nothing on the board |

## Board: placement and texts

| Tool | What it does |
|---|---|
| `place_footprints` | Set the position, the rotation, the side and the lock of footprints |
| `move_footprints` | Move and turn a group of footprints as one part |
| `list_board_texts` | Show the references, the values and the free texts of a board with their places and their boxes |
| `change_board_texts` | Place, turn, size and hide the references, and add, change or remove free texts |
| `set_component_model` | Add a 3D model from a STEP file for components of the board. The tool finds its place on the pads and in the holes, compares it with them, and gives two pictures |

## Board: routing

KiCad examines new tracks, vias, zones and areas on a copy of the board first. A change that makes a new
error does not go into the board. A connection that the change cuts gives a warning.

| Tool | What it does |
|---|---|
| `route_tracks` | Add tracks and vias along the paths of the agent, and remove tracks |
| `find_via_places` | Find places near a pad or a point where a via has room on all copper layers, and the zones of its net that it gets to |
| `change_zones` | Add copper zones, for example a ground plane, and remove zones |
| `fill_zones` | Fill all copper zones again (key B of the board editor), and tell how many zones changed |
| `change_keepouts` | Add and remove keepout areas: no tracks, no vias, no copper of the zones, no pads or no footprints in them, for example below an antenna |
| `add_stitching_vias` | Connect the ground planes with a grid of vias. The pitch comes from the highest frequency |
| `add_via_fence` | Add a row of ground vias on each side of a track, for example along an RF track. The pitch comes from the frequency |

## Libraries

A change goes only into a library that the library table of the project has. This library can be in a
different folder, and other projects can use it too. The libraries of KiCad do not change.

| Tool | What it does |
|---|---|
| `search_library` | Find the symbols or the footprints of all libraries whose name, description or keywords have all words |
| `get_library_symbol` | Show one symbol: its fields, its pins, a picture, and its pins against the pads of its footprint |
| `get_library_footprint` | Show one footprint: its pads, its 3D models and a picture |
| `list_libraries` | Show the libraries of a project with their paths, the number of their items, and their state |
| `change_library_table` | Add a library to the table of a project, make a new empty library, or remove a library from the table |
| `copy_to_project_library` | Copy a symbol (with its parents) or a footprint into a library of the project |
| `create_symbol` | Draw a new symbol from the datasheet of a part |
| `create_footprint` | Draw a new footprint from the datasheet of a part |
| `change_library_symbol` | Change the pins or the fields of a symbol in a library of the project |
| `change_library_footprint` | Change or remove pads of a footprint in a library of the project |
| `change_library_items` | Remove items from a library of the project, or give them a new name |

## Files

For the manufacturer, the enclosure and the documentation. `export_bom` is in the group of the schematic.

| Tool | What it does |
|---|---|
| `export_fabrication` | Make the files to order a board: the Gerber and drill files as a ZIP file, and the positions of the components as a CSV file |
| `export_step` | Make a STEP file of the board with its components, for the design of an enclosure. The answer lists the components that are not in the file because their 3D model is missing |
| `export_schematic_pdf` | Make a PDF file of the full schematic, one page for each sheet |
| `export_board_pdf` | Make PDF files of the board: an assembly drawing for each side with components, and the copper and the silkscreen layers |

## Long work

| Tool | What it does |
|---|---|
| `job_status` | Show the background jobs, or the state or the result of one job. Stop a job |

A call that takes longer than 20 s becomes a background job, because many MCP clients stop a call after
some time. The answer starts with "⏳" and gives the ID of the job, and the work continues. The server
keeps a finished job for 1 h, and not more than the 50 newest ones. A restart of the server removes the
jobs.

## Rules for all tools

- An answer tells its source: the open window, or the files.
- "❌" is an error with its reason, and "⚠️" is a warning. An error in the input changes nothing.
- Positions are in mm from the top left corner of the page, and Y goes downwards.
- Many tools that change a board have the argument `test_only`: KiCad examines the change, and the board
  stays as it is.
- One answer has up to 200 rows of a table, and the library search up to 50. The agent can get the next
  rows. The answer about a change or a comparison has only the first rows and the number of the others.

The [guide for the agent](../src/kicad_workbench/guide.md) has the details and the limits. The agent can
read it as the resource `kicad-workbench://guide`.
