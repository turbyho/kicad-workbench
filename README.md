<!-- mcp-name: io.github.turbyho/kicad-workbench -->
# KiCad Workbench

KiCad Workbench is an MCP server that lets an AI agent work with KiCad projects.

**This branch is version 1.0 for KiCad 11. It is in development: it reads a schematic
and a board, draws a schematic with frames and texts, changes the components, makes a board, updates the board from the
schematic, places footprints and texts, changes the outline and the stackup of a board, sets the design rules, the net classes and the custom rules of differential pairs, adds copper zones and keepout areas, routes tracks, connects the ground planes with vias, also along an RF track, makes the files to order a board, gives components a 3D model, makes a STEP file and a PDF file of the schematic, draws
library items and converts a project of an older version ([tools](docs/tools.md)).** With KiCad 10, use version 0.3:

```sh
pipx install --python /usr/bin/python3 --system-site-packages "kicad-workbench<1"
```

The documentation of version 0.3 is in the tag
[v0.3.0](https://github.com/turbyho/kicad-workbench/tree/v0.3.0).

## The plan of version 1.0

- The server reads and changes schematics and boards through the API of KiCad 11.
- When a document is open in a window of KiCad, the change goes through that window. You
  do not close it.
- kicad-cli does the checks (ERC and DRC), the fabrication outputs and the conversions.
- Version 1.0 does not support KiCad 10 and older versions.

## Development

```sh
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest tests/ -q
```

## License

MIT. See [LICENSE](LICENSE).
