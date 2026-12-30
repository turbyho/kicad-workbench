# Tools

The tools of version 1.0, which is in development. A name with "?" is optional.

| Tool | Content |
|---|---|
| `get_schematic_info(project)` | The sheets with their title blocks, the numbers of the components and the nets, and the variants |
| `list_components(project, match?, start?)` | The components with their value, footprint, symbol and marks (DNP, not in BOM, not on board) |
| `get_component(project, reference)` | All fields of one component, what each variant changes, and its pins with their nets |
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
| `update_symbols_from_library(project, symbols)` | Give the placed components the changed symbols of their library. The wires, the fields and the footprints on the board stay |
| `replace_symbol(project, reference, symbol, value?, footprint?, pins?)` | Give a component an other library symbol. The new pins get the nets of the old pins, with short wires, and the component keeps its place on the board |
| `remove_schematic_items(project, references?, places?, sheet?)` | Remove components, wires, labels and no-connect flags |
| `list_schematic_texts(project, sheet?, start?)` | The free texts, the text boxes and the frames of a sheet with their places and their boxes |
| `change_schematic_texts(project, frames?, texts?, change?, remove?, sheet?)` | Add frames with titles and texts, change them and remove them |
| `list_symbol_texts(project, sheet?, match?, only_covering?, start?)` | The visible fields of the symbols with their places and boxes, and what each one covers: texts, symbols, pins, wires, labels |
| `change_symbol_texts(project, changes?, arrange?, sheet?)` | Move, turn, size, show or hide the fields of symbols, and put references and values next to their symbols |
| `move_schematic_blocks(project, blocks, sheet?)` | Move blocks (a frame or a region with all its items) to other places, with the same nets |
| `add_schematic_sheet(project, name, x, y, pins?, width?, height?, file?, sheet?)` | Add a new, empty sheet with its pins below a sheet |
| `add_sheet_pins(project, sheet, pins)` | Add pins to a sheet that is there |
| `set_title_block(project, title?, revision?, date?, company?, comments?, sheets?, document?)` | Fill in the title block of the schematic or of the board |
| `set_page_format(project, page_format, orientation?, width?, height?, sheet?)` | Give a sheet an other page format. A page that is too small for the drawing is refused |
| `check_symbol_fields(project, start?)` | The components whose Value or MPN changed after the last confirmation of the user |
| `create_project(folder, name)` | Make a new project with an empty schematic, with the default settings of KiCad |
| `convert_project(project, shared_libraries?)` | Convert a project of KiCad 10 or older to the format of KiCad 11 |
| `get_board_info(project)` | The size, the layers, the stackup, the numbers of the items, the minimum rules and the title block of the board |
| `list_footprints(project, match?, start?)` | The footprints with their side, position, rotation and marks (locked, DNP, not in BOM and others) |
| `get_footprint(project, reference)` | The fields of one footprint, and its pads with their nets and positions |
| `list_board_nets(project, match?, start?)` | The nets with their net class, pads, tracks, length, widths, layers, vias and zones |
| `run_drc(project, match?, start?)` | The design rules check of KiCad: the numbers for each rule, and the violations with their position and items |
| `compare_designs(project, before)` | What changed since an earlier state (a revision of git, a folder, a ZIP file): the components, the pins with an other net, the footprints, the tracks, the zones, the rules |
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
| `update_board_from_schematic(project, test_only?, update_footprints?, delete_extra_footprints?, reload_footprints?)` | "Update PCB from Schematic" of KiCad: the new footprints, the values, the fields and the nets, with a comparison of the board and the schematic. The other footprints of the schematic come only with `update_footprints` |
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
| `find_via_places(project, near, net?, max_distance?, via_diameter?, via_drill?)` | Places near a pad or a point where a via has room on all copper layers, and the zones of its net that it gets to. KiCad examines them |
| `add_stitching_vias(project, net?, frequency_mhz?, pitch?, region?, avoid?, via_diameter?, via_drill?, test_only?)` | Connect the ground planes with a grid of vias. The pitch comes from the highest frequency. KiCad examines the vias first |
| `add_via_fence(project, along, net?, frequency_mhz?, pitch?, via_diameter?, via_drill?, test_only?)` | Add a row of ground vias on each side of a track, for example along an RF track. The pitch comes from the frequency |
| `export_fabrication(project, output_folder?, variant?)` | The files to order a board: the Gerber and drill files as a ZIP file, and the positions of the components as a CSV file |
| `set_component_model(project, references, model, offset?, rotation?)` | A 3D model from a STEP file for components of the board. The tool finds its place on the pads and in the holes, compares it with them, and gives two pictures |
| `export_step(project, output_folder?, variant?, origin?, include_dnp?)` | A STEP file of the board with its components, for the design of an enclosure. The answer lists the components that are not in the file because their 3D model is missing |
| `export_schematic_pdf(project, output_folder?, variant?, black_and_white?)` | A PDF file of the full schematic, one page for each sheet |
| `export_board_pdf(project, output_folder?, variant?)` | PDF files of the board: an assembly drawing for each side, and the copper and the silkscreen layers |
| `search_library(project, query, kind?, library?, start?)` | The symbols or the footprints of all libraries whose name, description or keywords have all words |
| `get_library_symbol(project, lib_id, picture?)` | One symbol: its fields, its pins, a picture, and its pins against the pads of its footprint |
| `get_library_footprint(project, lib_id, picture?)` | One footprint: its pads, its 3D models and a picture |
| `list_libraries(project, kind?)` | The libraries of a project with their paths, the number of their items, and their state |
| `change_library_table(project, kind?, add?, remove?)` | Add a library to the table of a project, make a new empty library, or remove a library from the table |
| `copy_to_project_library(project, lib_id, library, kind?, name?)` | Copy a symbol (with its parents) or a footprint into a library of the project |
| `change_library_items(project, library, kind?, remove?, rename?)` | Remove items from a library of the project, or give them a new name |
| `create_symbol(project, library, name, reference, pins, description, …)` | Draw a new symbol from the datasheet of a part |
| `change_library_symbol(project, lib_id, pins?, remove_pins?, fields?, keywords?, footprint_filters?)` | Change the pins or the fields of a symbol in a library of the project |
| `create_footprint(project, library, name, pads, body, description, …)` | Draw a new footprint from the datasheet of a part |
| `change_library_footprint(project, lib_id, pads?, remove_pads?)` | Change or remove pads of a footprint in a library of the project |
| `job_status(job_id?, cancel?)` | The background jobs, the state or the result of one job, or the cancel of a job |

A tool call that takes longer than 20 s becomes a background job. The answer starts with
"⏳" and gives the job ID, and the work continues. A finished job stays 1 h (the 50 newest
finished jobs). The jobs are in the memory of the server process: a restart of the server
loses them.

## More information

The tools have short descriptions for the agent. The [guide](../src/kicad_workbench/guide.md) has the
details: the open windows, the order of a new design, the variants, the routing, the zones, the files
to order a board, and the limits. The server installs it, and the agent can read it (resource
`kicad-workbench://guide`).
