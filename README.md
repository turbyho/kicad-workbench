<!-- mcp-name: io.github.turbyho/kicad-workbench -->
# KiCad Workbench

KiCad Workbench is an MCP server that lets an AI agent design electronics in KiCad 11. You tell the
agent what you want. The agent draws the schematic, places the components, routes the board, runs the
checks of KiCad and makes the files for the manufacturer. You see each step in KiCad, and you can
change it by hand at each time.

> **Version 1.0 supports only KiCad 11.** The support of KiCad 8, 9 and 10 ends with version 0.3. If you use
> one of them, stay with [version 0.3](https://github.com/turbyho/kicad-workbench/blob/v0.3.0/docs/installation.md).

![The 3D picture of a board that an agent made](https://raw.githubusercontent.com/turbyho/kicad-workbench/main/docs/images/board-3d.png)

An agent made this board with the tools of the server, from an empty folder. It is a practice board
with 4 layers, a Bluetooth MCU, an antenna and an accelerometer. Nobody manufactured it.

The agent also drew its schematic and routed its tracks. Click a picture to see it in full size:

<p>
<a href="https://raw.githubusercontent.com/turbyho/kicad-workbench/main/docs/images/schematic.png"><img src="https://raw.githubusercontent.com/turbyho/kicad-workbench/main/docs/images/schematic.png" width="63%" alt="The schematic of the board"></a>
<a href="https://raw.githubusercontent.com/turbyho/kicad-workbench/main/docs/images/board-layout.png"><img src="https://raw.githubusercontent.com/turbyho/kicad-workbench/main/docs/images/board-layout.png" width="33%" alt="The top copper layer of the board"></a>
</p>

> **Status: version 1.0 is in development.** You install it from this repository. KiCad 11 is a release
> candidate at this time (December 2026). Tools can change before the release. Keep your projects in
> git, and look at the result before you order a board.

## What the agent can do

- **Schematic.** Draw symbols, wires, labels, sheets, frames and notes. Set the fields and the variants.
  Replace a part by an other one. Run the ERC and make the BOM.
- **Board.** Set the outline, the stackup and the design rules. Place the footprints, route the tracks,
  add zones, keepout areas and ground vias. Run the DRC. Look at the board in 2D and 3D.
- **Libraries.** Search the libraries. Draw a new symbol or a new footprint from the data of a datasheet.
  Add a 3D model.
- **Files.** Export the Gerber and drill files, the positions of the components, the BOM, STEP and PDF.
- **Review.** Read a design that you made, explain it, find problems, and compare two states of it.

All 75 tools are in [docs/tools.md](https://github.com/turbyho/kicad-workbench/blob/main/docs/tools.md).

## How it works

- **KiCad does the work.** The server uses the official API of KiCad 11 and `kicad-cli`. KiCad reads,
  changes and saves the files, and KiCad runs the ERC and the DRC.
- **Your windows can stay open.** When the document is open in KiCad, the agent changes it in that
  window. You see the change at once, and you save it. You can undo it with Ctrl+Z, but not a change of
  the rules, the title block or the page format. Custom rules for the DRC go into their file at once. When
  no window has the document open, the server changes the file.
- **A change of the routing gets a test first.** KiCad examines new tracks, vias and zones on a copy of
  the board. A change that makes a new error does not go into your board. A connection that the change cuts
  gives a warning.
- **The agent makes the decisions.** The server has no autorouter and no automatic placement. It gives
  the agent the exact data, the pictures and the errors.

The server runs on your computer and does not send your designs to a service. But the agent sends the
answers of the tools to the model that you use, as each other text of the conversation.

## Requirements

- KiCad 11, a build from 27 December 2026 or later. The release candidate 1 is too old: its API has no
  functions for the libraries
- Python 3.12 or later, and git
- An MCP client, for example Claude Code or Claude Desktop

We use the server on Linux. We also tested it with KiCad 11 on Windows 11 and macOS 27: see
[the notes for the two systems](https://github.com/turbyho/kicad-workbench/blob/main/docs/installation.md#windows-and-macos).

## Installation

Install the server with [uv](https://docs.astral.sh/uv/) or with [pipx](https://pipx.pypa.io/):

```sh
uv tool install git+https://github.com/turbyho/kicad-workbench
# or
pipx install git+https://github.com/turbyho/kicad-workbench
```

Add it to your MCP client. For Claude Code:

```sh
claude mcp add --scope user kicad -- kicad-workbench
```

Then turn on the API in KiCad: Preferences > Preferences > Plugins > "Enable KiCad API". Without this
setting, the agent cannot use your open windows.

The full instructions are in
[docs/installation.md](https://github.com/turbyho/kicad-workbench/blob/main/docs/installation.md).

## First steps

Tell the agent the path of a project, and ask in your own words. To read a design is a good start,
because it changes nothing:

> Look at the project `~/boards/sensor`. What does the circuit do? Run the ERC and the DRC, and explain
> each error.

> Show me the board from the top, and tell me which connections have no track.

Then a change:

> Replace the voltage regulator by a type for 500 mA in the same package. Compare the pins with the
> datasheet first.

Or a new board:

> Make a new project `~/boards/blinky`: a USB-C connector, a 3.3 V regulator, an ATtiny and an LED. Show
> me the schematic before you start the board.

[docs/working-with-the-agent.md](https://github.com/turbyho/kicad-workbench/blob/main/docs/working-with-the-agent.md)
shows the way from an empty folder to the order of a board.

## KiCad 10 and older

Version 1.0 can read a project of KiCad 6 to 10, and it can convert the project to KiCad 11 when you ask for
it. It does not work with an installed KiCad 10 or older. For KiCad 8, 9 and 10, use
[version 0.3](https://github.com/turbyho/kicad-workbench/tree/v0.3.0), which has its own documentation.
It gets only repairs of serious defects.

## Documentation

| Document | Content |
|---|---|
| [Installation](https://github.com/turbyho/kicad-workbench/blob/main/docs/installation.md) | KiCad 11, the server, the MCP clients, the settings, the solution of problems |
| [Working with the agent](https://github.com/turbyho/kicad-workbench/blob/main/docs/working-with-the-agent.md) | A new board, a change of a finished design, older projects, the order of a board |
| [Tools](https://github.com/turbyho/kicad-workbench/blob/main/docs/tools.md) | All tools |
| [Guide for the agent](https://github.com/turbyho/kicad-workbench/blob/main/src/kicad_workbench/guide.md) | The details and the limits of the tools |
| [Development](https://github.com/turbyho/kicad-workbench/blob/main/docs/development.md) | The setup, the tests and the rules for the code |
| [Changelog](https://github.com/turbyho/kicad-workbench/blob/main/CHANGELOG.md) | The changes of each release |

## Related project

[datasheet-lens](https://github.com/turbyho/datasheet-lens) gives an agent the original pages of component
datasheets. The two servers work well together, but each one also works alone.

## Acknowledgments

KiCad Workbench started as a fork of
[Seeed-Studio/kicad-mcp-server](https://github.com/Seeed-Studio/kicad-mcp-server). Version 1.0 has new
code. Thanks to Seeed Studio, and to the persons who reported problems and sent repairs for the earlier
versions. Thanks to the KiCad team for KiCad and its API.

KiCad Workbench is an independent project. It is not a part of KiCad.

## License

MIT, see [LICENSE](https://github.com/turbyho/kicad-workbench/blob/main/LICENSE).
