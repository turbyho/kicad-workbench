# Schematic edits

KiCad has no Python interface for schematics in KiCad 8, 9 and 10. Thus the edit tools
write the S-expression file of the schematic themselves, with the rules of the KiCad
source code for the installed KiCad, in the format of the file version. A project with
a schematic file of an older version than the installed KiCad is an error for an edit
tool: KiCad saves an edit of the file in its own version, thus the user converts the
files in KiCad first (see the README, "File versions"). A file of a newer version is
an error too. Thus the file that an edit tool writes has the version of the installed
KiCad. Before the release of KiCad 11, a build of series 11 (a nightly build 10.99, a
release candidate) writes the versions of branch master that the server knows, or a
newer one: a file of a newer version than the server knows gives a warning, and the
tool writes it in its file version. Use the schematic editor of
KiCad for the design work, and the edit tools for well-defined changes: a symbol from
a library, a wire, a label, the fields of a symbol.

## Files that KiCad has open

KiCad does not read a change to a file that it has open, and its next save removes
the change. Thus each edit tool refuses the write when KiCad has the file open: KiCad
writes the lock file `~<file name>.lck` next to it. Close the schematic editor or the
PCB editor before the edit, and open the file again after the edit.

- After a crash of KiCad, the lock file stays and the tools refuse the write. Open
  the file in KiCad and close it again, or delete the lock file.
- The schematic editor locks the schematic that it opens: the root schematic of the
  project, or in KiCad 10 also the first top-level sheet of the project. A top-level
  sheet that KiCad opens alone has its own lock. To find the root schematic of a
  sub-sheet, the tools read the sheet hierarchy of the projects in the folder of the
  sub-sheet and in its parent folders. They cannot find the root schematic of a
  sub-sheet outside the folder tree of its project (for example
  `../common/power.kicad_sch`). Thus the tools do not see when KiCad has such a
  sub-sheet open.

## Symbols from a library

`add_component_from_library` finds the library in the library tables of the installed
KiCad and of the project, as the symbol chooser of KiCad: a library of the project
table replaces a global library with the same name. The tool gets the KiCad version
from kicad-cli, to find the global library table.

- The tool copies the symbol into the schematic. A derived symbol gets the units, the
  pins and the drawings of its parents, as in KiCad (`LIB_SYMBOL::Flatten`). When the
  schematic has the symbol already, the tool uses that copy.
- The placed symbol gets the fields of the library symbol at their library
  positions, the flags `in_bom`, `on_board`, `exclude_from_sim` and `in_pos_files` of
  the library symbol, and the reference of its sheet path, as KiCad places a symbol.
- The tool does not move the fields (KiCad: autoplace).
- `angle` (0, 90, 180 or 270, counterclockwise) and `mirror` (`"x"`: around the X axis,
  "Mirror Vertically", key Y; `"y"`: around the Y axis, "Mirror Horizontally", key X)
  are the orientation of the Symbol Properties dialog: first the rotation, then the
  mirror. The pins and the fields turn and mirror with the body around the symbol
  origin, as the keys R, X and Y of the schematic editor with no autoplace. The text
  angle and the justification of each field stay as in the library: KiCad draws them
  for the orientation of the symbol. KiCad saves one form for each orientation (for
  example 180 degrees with the mirror x is 0 degrees with the mirror y), and the file
  gets that form. Only a file of KiCad 10 or later gets an orientation.
- A sheet file that the hierarchy uses more than one time needs `sheet_path`: the
  sheet that gets the reference.

## The orientation of a placed symbol

`set_symbol_orientation` sets the orientation of one unit of a placed symbol, as the
Symbol Properties dialog of KiCad 10: the angle (counterclockwise) and the mirror from
the library orientation, not a step from the current orientation.

- The position of the symbol does not change. The pins and the fields turn and mirror
  around it; each field keeps its offset in the frame of the symbol, and its text angle
  and justification. KiCad saves one form for each orientation, and the file gets it.
- As the dialog, the tool does not move the wires, cuts no wire and adds no junction.
  The CleanUp of KiCad removes a junction that the old pins no longer need, and merges
  two collinear wires that a pin no longer separates. The output tells the pins that
  leave a connection point, that come to one, and that are in the middle of a wire (no
  connection: no junction). The keys R, X and Y of the editor also add junctions there.
- A symbol in a sheet that the hierarchy uses more than one time has one orientation
  for all its references. KiCad autoplaces autoplaced fields after the dialog when its
  setting is on; the tool keeps the offsets and tells it.

## The placement of the fields

`set_symbol_field_placement` sets the fields of one unit of a placed symbol as KiCad
draws them: the text position on the sheet (as a move of the field), the direction of
the drawn text, the justification as KiCad shows it (as the Symbol Properties dialog
and the Properties panel), the visibility and the display of the field name.

- On a symbol at 90 or 270 degrees KiCad draws a field text turned by 90 degrees, and
  on a rotated or mirrored symbol it changes the side of the justification. The tool
  writes the file values that give the requested drawing; the file can thus have an
  other angle and justification. `spike/kicad-versions/field_placement_check.py`
  compares the result with the SVG of kicad-cli.
- A change of the position, the orientation or the justification removes the
  autoplace of the fields of the symbol, as a move of a field in KiCad.

## Delete items

`list_schematic_items` gives the items of a sheet with their UUIDs.
`delete_schematic_items` deletes items of one sheet as the Delete of the schematic
editor: each item by its UUID, or by its kind and its exact position.

- At each connection point of a deleted item, a junction that the point no longer
  needs goes, and the collinear wires there merge (`DeleteJunction`); the CleanUp of
  KiCad runs at these points. The wires of a deleted symbol stay.
- A merged wire keeps the UUID of one of its two wires. KiCad takes the first one in
  the order of its R-tree, which the file does not give: the tool takes the first one
  in the file and tells it. The geometry is the same.
- The definition of a deleted symbol leaves `lib_symbols` when no other symbol of the
  sheet uses it. A deleted item leaves its group; an empty group goes.

## Move items

`move_schematic_items` moves items of one sheet by a delta, as the key M of the
schematic editor (a move, not a drag): each item moves as one piece, and the items that
are not in the list stay. A wire to a pin of a moved symbol thus stays where it is.

- After the move, as `SCH_MOVE_TOOL::finalizeMoveOperation`: a junction where an old end
  point still needs one, the trim of a wire between two pins of a moved symbol (not of
  a moved wire: `TrimWire` skips the items of the move), the move of a junction with the end of its moved wire (`migrateHiddenJunctions`), the
  junctions that the new points need, then the CleanUp (a moved wire that touches a
  collinear wire merges with it).
- For a drag (the key G, the wire ends follow), use `drag_schematic_items`.

## Drag items

`drag_schematic_items` drags items of one sheet as the key G of the schematic editor of
KiCad 10.0.8 (`SCH_MOVE_TOOL` in the mode DRAG): the wires at the dragged points follow
them with one end.

- The result depends on the path of the cursor. Each cursor step moves first on X, then
  on Y, and the wires get their bends at each step: one step (5.08, 2.54) does not give
  the same wires as the steps (0, 2.54) then (5.08, 0). The argument `steps` gives the
  cursor steps (their sum is the delta); with no `steps`, the drag is one step. In
  KiCad, an arrow key during the drag is one step of the grid of the selection.
- With the line mode 90 or 45 degrees, a wire that follows with one end stays
  horizontal or vertical: it extends a connected wire in the direction of the step, or
  it gets a bend one wire grid from the dragged end (two grids for the second wire of
  the same step). With the free line mode, the wire end follows the step.
- The line mode and the wire grid are settings of the schematic editor, not of the
  project, thus the tool takes them as arguments (`line_mode`, `wire_grid`). The
  defaults of KiCad are 90 degrees and 1.27 mm (50 mil).
- A junction that is not dragged keeps its wires, and a new wire connects it to the
  dragged item. A pin or a label at a dragged point gets such a wire too. A dragged
  label in the middle of a wire gets a new wire, and the wire splits there with a
  junction. A label on a wire that follows with one end stays on the wire.
- After the drag: the junctions, the trim of a wire between two pins of a dragged
  symbol, then the CleanUp of KiCad. A part of a wire that a new junction breaks and
  that then dangles goes (`trimDanglingLines`).
- The tool refuses a drag whose result depends on an order that the file does not
  give (for example two wires at one point that can both follow), and sheets, sheet
  pins and bus entries at a dragged point.
- `spike/kicad-versions/drag_check.py` compares the tool with the key G of the editor
  of KiCad 10.0.8 and 10.0.7.

## Label properties

`set_label_properties` sets the text, the shape or the orientation of a label, a global
label or a hierarchical label, as the Label Properties dialog of the schematic editor of
KiCad 10.0.8 (the key E, then OK).

- To move a global label to an other pin (a swap of pins, a new GPIO), first move it
  with `move_schematic_items`. The move does not turn the label: KiCad does not save
  the flag "Auto-rotate on placement", thus it is off after the load. Then give the
  orientation `auto` to `set_label_properties`.
- The orientation `auto` is "Auto-rotate on placement" (global and hierarchical labels
  only, `SCH_SCREEN::GetLabelOrientationForPoint`). A pin of a symbol at the point of
  the label gives the direction away from the body, with the rotation and the mirror
  of the symbol (`GetPinSpinStyle`). A wire, a bus or a graphic line gives its
  direction. With no such item, the label keeps its orientation. When the orientation
  changes, each other global label of the sheet with the same text gets its fields
  placed again, as KiCad does.
- The text gets the rules of "The text of a label". With no text, the dialog saves the
  text of the label again: an escape other than `{slash}` (for example `{colon}`)
  becomes the character.
- The fields of a label that the user draws in KiCad are autoplaced
  (`fields_autoplaced`): KiCad places them again after OK
  (`SCH_LABEL_BASE::AutoplaceFields`). The intersheet references field of a global
  label goes after the end of the label body, and the body length comes from the
  width of the text in the font of KiCad. The tool measures it in the SVG that
  kicad-cli draws of the label.
- A new text or new Netclass fields change the connections: KiCad then runs its CleanUp
  at the point of the label (`SCH_COMMIT::Push`).
- The tool refuses a directive label, a change of the shape of a hierarchical label
  (KiCad also changes the sheet pins in the parent sheets), a hierarchical label when an
  other hierarchical label or a parent sheet pin with its text has an other shape (at
  each OK, KiCad gives them the shape of the label: `SetLabelShape`), two items at the point
  that give different orientations (KiCad takes the last one in the order of its
  R-tree, which is not in the file), a bus entry at the point, and the place of the
  intersheet references field of a global label with a variable in its text.
- `spike/kicad-versions/label_properties_check.py` compares the tool with the dialog of
  the editor of KiCad 10.0.8 and 10.0.7.

## The connection grid

The connection grid is `schematic.connection_grid_size` of the project file (default
50 mils, 1.27 mm). ERC finds a pin or a wire end off this grid (`endpoint_off_grid`).
`add_component_from_library`, `add_wire`, `add_label`, `add_global_label` and
`add_hierarchical_label` have the argument `snap_to_grid` (default `True`):

- `True`: the tool moves a symbol to the nearest position that puts its pins on the
  grid. It moves each wire point and each label to the nearest grid point. A point on
  a connection point of the sheet does not move, also when it is off the grid: a pin,
  a wire end, a bus entry end, a junction, a no-connect flag, a label or a sheet pin.
  For a label, also a point on a wire or a bus. Thus a new wire or label connects to
  an item off the grid. A point of `add_wire` in the middle of a wire moves only along
  that wire. A horizontal or vertical wire segment stays horizontal or vertical. A
  symbol does not move when the move to the grid takes one of its pins away from a
  connection point of the sheet: it stays at x, y, and the output tells it.
- `False`: the tool uses the positions as they are.

The output gives the position that the tool writes, and each pin or wire end off the
grid. It does not tell about these points when the project ignores the ERC check.

## The text of a label

`add_label`, `add_global_label` and `add_hierarchical_label` write the text as the label
dialog of KiCad 10 saves it (`DIALOG_LABEL_PROPERTIES`):

- "/" becomes `{slash}` (`EscapeString` with `CTX_NETNAME`). KiCad shows "/".
- A reference to a field of an other symbol, for example `${R1:VALUE}`, gets the KIID
  path of that symbol: `${/<sheet uuid>/<symbol uuid>:VALUE}`
  (`SCHEMATIC::ConvertRefsToKIIDs`). Thus the reference stays correct when the symbols
  get new references. A symbol of more than one unit has the unit letter in its
  reference (`${U1A:VALUE}`). A reference that no symbol has stays as it is. The tool
  refuses a reference that more than one symbol has (an annotation error: KiCad uses
  the first symbol of its list, and the files do not give that order), and a
  reference when it cannot read the full sheet hierarchy.
- The text size is the default text size of the schematic
  (`schematic.drawing.default_text_size` of the project, default 50 mils).

The output gives the text of the file when it is not the given text. A file of KiCad 8
or 9 gets the text as it is, with the size 1.27 mm.
`spike/kicad-versions/label_text_check.py` compares the labels with the labels that the
schematic editor of KiCad 10.0.8 and 10.0.7 places.

## Rectangles and texts

`add_schematic_rectangle` and `add_schematic_text` add the graphic items of a sheet, as
the schematic editor of KiCad 10 draws them. A graphic item connects to nothing: the
commit of KiCad runs no CleanUp for it, thus no other item of the sheet changes. The
tools do not move the points to a grid.

- A rectangle has the top left corner as its start and the bottom right corner as its
  end, also when the user draws it from an other corner: the point editor of KiCad
  normalizes it after the drawing (`SCH_SHAPE::Normalize`). With no style argument it
  has the stroke and the fill of the drawing tool: width 0 (the default line width),
  the style `default`, no fill. A style argument gives the values of the Shape
  Properties dialog: the dialog has no `default` style (it shows it as "Solid"), thus
  the file gets `solid` when no style is given. `border=False` gives the width -1
  (`-0.0001` mm in the file). A fill (`solid` or a hatch) with no color has the color
  `0 0 0 0` (not specified).
- A text has the default text size of the schematic, or a size of 0.01 to 1000 mm. A
  reference to a field of an other symbol gets the KIID path of that symbol, as for a
  label (see "The text of a label"). A bold text of the KiCad font gets the pen width
  size / 5 (`EDA_TEXT::SetBold`), thus the file has `(thickness ...)`. The justification
  is at the point (center and center by default), and the angle is 0 or 90 (vertical).
  The tool has no hyperlink and no font face.

`spike/kicad-versions/graphics_check.py` compares the two tools with the schematic
editor of KiCad 10.0.8 and 10.0.7: a text of two lines with a reference, a rectangle
drawn from the bottom right corner, and the forms of the dialogs that `kicad-cli sch
upgrade --force` keeps.

## Wires and junctions

`add_wire` and `add_component_from_library` add junctions as the schematic editor of
KiCad does, with the rules of the installed KiCad:

- A junction goes where three or more wire directions meet, for example a wire end
  or a pin in the middle of a wire. The wire there splits into two wires.
- Before that, the tool merges the segments of a new wire that are on one straight
  line, and merges a new wire with a wire on the same straight line that it touches
  or overlaps.
- For a new wire, the tool removes its part between the two pins of a symbol (or
  unit) with at most two connection points (KiCad: `TrimWire`). For a new symbol, it
  removes the part of a wire between two of its pins (KiCad:
  `TrimOverLappingWires`). These steps change wires, not buses.
- A KiCad wire has two points. `add_wire` adds one wire for each segment.

The tool refuses the change in these cases:

- The rule of KiCad uses data that the file does not give (the box of a symbol with
  a hidden pin, the pen width of a bus entry from its net class), and the result
  depends on it.
- Old wires of the sheet that the schematic editor would change first (two wires on
  one straight line that `CleanUp` merges, a wire through two pins that `TrimWire`
  cuts) are at a point of the decision. The tool does these steps of `CleanUp` and
  `TrimWire` only for the new items.

A pin or a wire end does not connect in the middle of a wire: KiCad needs a junction
there. Make sure that a new connection is in the netlist: `generate_netlist` and
`trace_netlist_connection` show it.

## Fields of placed symbols

`set_symbol_fields` writes fields of placed symbols, as KiCad writes them:

- The tool writes each field into each unit of the reference: one package has one
  `Value` and one `MPN`.
- A field that the symbol does not have becomes a new field, hidden as KiCad 9 and 10
  make it. In a file of KiCad 8 a new field is visible. `Value_Confirmed` and
  `MPN_Confirmed` are always hidden.
- With a variant (KiCad 10), the tool writes the fields of that variant into each
  unit. A value equal to the field of the symbol removes the field from the variant.
- The tool checks all changes and all files first, and writes no file when a check
  fails. A schematic file of the project with an older version than the installed
  KiCad is an error (see the README, "File versions").
- A symbol in a sheet that the hierarchy uses more than one time has one set of
  fields for all its references (`U201` and `U301`). Give the same fields for each
  of these references, or write different fields through a variant. Else the tool
  refuses the change.
- References to other symbols (KiCad 10): `set_symbol_fields`, `set_symbol_attributes`
  and `set_symbol_orientation` save each reference to a field of an other symbol
  (`${R1:VALUE}`) as the KIID path of that symbol (`${/<uuid>/<uuid>:VALUE}`), in the
  fields of the symbol and of the variant (`ConvertRefsToKIIDs`). Thus the reference
  stays correct when the symbols get new references. KiCad 9 and the Symbol Properties
  dialog of KiCad 10 with a variant save the texts so. The dialog of KiCad 10.0.8 with
  no variant saves the reference text, and after a new annotation that text finds an
  other symbol or no symbol. This is a defect of KiCad 10, and the tools do not copy it
  (user decision). The output gives each changed field and a warning.
  `spike/kicad-versions/symbol_dialog_check.py` compares the KIID paths with the
  dialog of KiCad 10.0.8 and 10.0.7.

## Projects and boards

- `create_kicad_project` makes a project as the project manager of the installed
  KiCad makes it, with the rules of its release (8.0.0 to 10.0.7, from the KiCad
  source). See "New projects" below.
- `setup_pcb_layout` makes a new board with an outline, through `pcbnew` of the
  installed KiCad. The board has the file format of the installed KiCad. When that is
  newer than the KiCad of the schematic, the output has a warning: the older KiCad
  cannot open the board. The tool does not replace an existing board without
  `overwrite=True`: a new board removes all footprints, tracks and zones.

## New projects

`create_kicad_project` makes the files that KiCad makes. With no template, they are
the files of "New Project":

- KiCad 8 and 9: a copy of the project file `kicad.kicad_pro` of KiCad (the first one
  in `KICAD_USER_TEMPLATE_DIR`, the user templates folder, `KICAD<version>_TEMPLATE_DIR`
  and the data folder of KiCad), and an empty schematic and board as KiCad writes them.
- KiCad 10: the files of the template "default" in the user templates folder (from
  10.0.5; before it, in `KICAD_USER_TEMPLATE_DIR`), then the empty schematic and board.
  KiCad makes this template when it is not there, and the tool does the same.

With a template (`template="Arduino_Uno"`, or the path of a template folder), they
are the files of "New Project from Template":

- The files of the template, with the project name in the place of the template name.
  A drawing sheet (`.kicad_wks`), a legacy symbol library (`.lib`, `.dcm`) and the files
  of a footprint library (`.pretty`) keep their names, as in KiCad. KiCad 10 also
  renames the folders with the template name.
- KiCad does not copy the folder `meta`, the folders that end with `-backups`, hidden
  files, `fp-info-cache` and lock files. KiCad 8 and 9 also skip the autosave files.
  KiCad 10 skips the items that the `.gitignore` of their folder names.
- Then the files that are missing: the project file, the schematic and the board.
- KiCad does not change the files of the template: the UUIDs, the project file and
  the schematic stay as they are.

The tool then writes the title, the company and the date into the title block of the
root schematic that it wrote. KiCad does not do this.

Before KiCad uses a folder that is not empty (no template), or replaces files of the
template, it asks the user. The tool then gives an error with the files. Ask the user,
then call the tool again with `overwrite=True`. With no template, the files of the
folder stay, as in KiCad. With a template, the files of the template replace them.
The tool refuses to replace the files of a project, a schematic or a board that KiCad
has open.

When KiCad cannot make an item, the tool does what KiCad does: a folder that KiCad
cannot make is skipped with the items in it; a file of a template that KiCad cannot
copy stops the project after the other copies (no project file, schematic or board
is added); a `kicad.kicad_pro` that KiCad cannot copy gives the empty project file.
The output gives each of these events. KiCad 10 makes the template "default" first;
when it cannot, KiCad 10.0.0 to 10.0.4 make only an empty project with no template,
and KiCad 10.0.5 and later offer only the other templates.

A template is a name on the template pages of KiCad (KiCad 10.0.1 and later: only the
folders with a `meta` folder), or the path of a folder with a `meta` folder or a
project file.

Two points differ from KiCad on purpose:

- KiCad 10 replaces the template name in the full path of a folder, also in the
  folders above the project folder. Thus KiCad can write the files outside the
  project folder. The tool renames only the folders in the project folder.
- KiCad shows the files that it replaces with names that do not agree with the copy in
  some cases (`GetDestinationFiles`). The tool shows the files that the copy replaces.

A release with no rules (KiCad 7, a development build, a release after 10.0.7) and a
template with only a legacy project file (`.pro`) give an error.
