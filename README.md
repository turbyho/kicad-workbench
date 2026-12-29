<!-- mcp-name: io.github.turbyho/kicad-workbench -->
# KiCad Workbench

KiCad Workbench is an MCP server that lets an AI agent work with KiCad projects.

**This branch is version 1.0 for KiCad 11. It is in development.** An agent can do the full way from an
empty folder to the files for the manufacturer:

- **Schematic:** symbols, wires, labels, sheets, frames and texts, the ERC, the BOM, variants.
- **Board:** the outline, the stackup, the design rules, the placement, the routing, the zones, the
  ground vias, the texts, the DRC, pictures in 2D and 3D.
- **Libraries:** the search, new symbols and footprints from a datasheet, 3D models.
- **Files:** Gerber and drill files, positions, BOM, STEP, PDF.
- **Older projects:** the conversion to KiCad 11.

See the [list of the tools](docs/tools.md) and the [guide](src/kicad_workbench/guide.md).

With KiCad 10, use version 0.3:

```sh
pipx install --python /usr/bin/python3 --system-site-packages "kicad-workbench<1"
```

The documentation of version 0.3 is in the tag
[v0.3.0](https://github.com/turbyho/kicad-workbench/tree/v0.3.0).

## The plan of version 1.0

- The server reads and changes schematics and boards through the API of KiCad 11.
- When a document is open in a window of KiCad, the change goes through that window. You
  do not close it.
- When no window has the document open, the server starts kicad-cli for the call. KiCad does
  the checks (ERC and DRC), the fabrication files and the conversions.
- Version 1.0 does not support KiCad 10 and older versions.

## Development

```sh
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest tests/ -q
```

## License

MIT. See [LICENSE](LICENSE).
