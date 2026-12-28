# Tools

Version 1.0 is in development. It reads a schematic, and it changes the fields of the
components.

| Tool | Content |
|---|---|
| `get_schematic_info(project)` | The sheets, and the numbers of the components and the nets |
| `list_components(project, match?, start?)` | The components with their value, footprint, symbol and marks (DNP, not in BOM, not on board) |
| `get_component(project, reference)` | All fields of one component, and its pins with their nets |
| `list_nets(project, match?, start?)` | The nets with their net class and pins |
| `run_erc(project, match?, start?)` | The electrical rules check of KiCad: the numbers for each rule, and the violations with their sheet, position and items |
| `export_bom(project, output?, fields?, group_by?, exclude_dnp?, variant?, start?)` | The bill of materials that KiCad makes, as a table and as a CSV file |
| `set_component_fields(project, changes)` | Write the fields of components (Value, Footprint, MPN and all others), and give each field before and after |
| `job_status(job_id?, cancel?)` | The background jobs, the state or the result of one job, or the cancel of a job |

A tool call that takes longer than 20 s becomes a background job. The answer starts with
"⏳" and gives the job ID, and the work continues. A finished job stays 1 h (the 50 newest
finished jobs). The jobs are in the memory of the server process: a restart of the server
loses them.

## Source of the data

`project` is the project file, the schematic, the board or the project folder. The tools read
the schematic through KiCad 11:

- When a window of KiCad has the schematic open and its API is on (Preferences, Plugins), the
  result has also the changes that are not saved.
- Else the server starts `kicad-cli api-server` for the call. The result is the state of the
  files. A tool that only reads changes no file.

When a window has the schematic open, `run_erc` starts the ERC in that window, and the window
shows the new markers.

The line "Source" of the answer of a tool that reads tells which one it is.

## Changes

- When a window has the schematic open, the change goes into that window as one step of
  Ctrl+Z. It is not saved: save the schematic in KiCad.
- With no window, the tool saves the files.
- When a window has the schematic open and its API does not answer, the tool refuses the
  change.
- The tool refuses a schematic in the format of KiCad 10 or older, because a save converts it
  and KiCad 10 cannot open it after that. First save the project with KiCad 11.
- The board gets the new fields with "Update PCB from Schematic" in KiCad.

## Server of KiCad

The server finds `kicad-cli` in the
standard folders. For an other folder, set the environment variable `KICAD_CLI`.
