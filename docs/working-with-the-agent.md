# Working with the agent

This document is for the person who works with the agent. It shows the usual work and tells what you must
do yourself. You do not have to know the names of the tools: the agent selects them.

- [Good habits](#good-habits)
- [The windows of KiCad](#the-windows-of-kicad)
- [A new board](#a-new-board)
- [A change of a finished design](#a-change-of-a-finished-design)
- [A review of a design](#a-review-of-a-design)
- [Parts and datasheets](#parts-and-datasheets)
- [Older projects](#older-projects)
- [Before you order a board](#before-you-order-a-board)
- [Limits](#limits)

## Good habits

- **Keep the project in git,** and make a commit after each larger step. Then you can always go back, and
  the agent can compare two states.
- **Go in steps.** First the schematic, then the placement, then the tracks. Look at each result before
  you continue. A wrong connection in the schematic costs little. The same error on a routed board
  costs much.
- **Give the facts that the agent cannot know,** for example the size of the board, the supply voltage and
  the manufacturer.
- **Ask for pictures.** The agent can show a sheet, a part of the board and the board in 3D.
- **Ask why.** The agent must have a source for each value: a datasheet, a reference circuit or you.

## The windows of KiCad

You can keep KiCad open during the work. For this, [turn on its API](installation.md#the-api-of-kicad).

| State of the document | What a change does |
|---|---|
| Open in KiCad, the API is on | The change comes up in your window. You save it, or undo it with Ctrl+Z |
| Open in KiCad, the API is off | The agent cannot change it. It asks you to turn on the API or to close the document |
| Not open | The server changes the file and saves it |

- An open document also gives the agent your changes that you did not save.
- Some changes have more than one step of Ctrl+Z. KiCad has no Ctrl+Z for the design rules, the custom
  rules, the title block and the page format.
- Custom rules for the DRC go into their file at once, not at your save.
- The DRC of KiCad removes an exclusion that finds no violation. When the agent runs the DRC in your open
  window, your next save writes this, as after a DRC that you start yourself.
- The design rules are in the project file. When only the schematic is open, the agent asks you to open
  the board too, or to close the schematic.
- A change of the stackup needs a closed board.
- When KiCad shows a dialog, it does not answer the server. Close the dialog.

## A new board

Start with the function, not with the parts:

> I want to make a small Bluetooth tag with an accelerometer and a CR2032 battery. The board must not be
> larger than 30 x 42 mm. Make the project in `~/boards/tag`. Start with the schematic. Use the reference
> circuit of the manufacturer, and tell me where each value comes from.

![The schematic of the practice board](images/schematic.png)

Look at the schematic and tell the agent what is wrong. Then continue:

> The schematic is good. Make the board: 4 layers, corners with a radius of 3 mm. Use the stackup and the
> limits of my manufacturer: …

> Place the components. The antenna goes to the top right corner, the connector near the edge. Show me
> the board before you route it.

> Route the board. Start with the antenna and the supplies.

The agent sees the board with a grid, the numbers of the pads and the names of the nets:

![The board as the agent sees it](images/board.png)

The agent routes some nets, looks at the picture, and corrects them. This is slower than an autorouter,
but you can tell it what you want, for example "keep the clock away from the antenna". You can also move
a component or draw a track yourself at each time: the agent continues with your version.

At the end, ask for the check:

> Run the ERC and the DRC. Explain each error and each warning that stays.

## A change of a finished design

> Replace the regulator U3 by the TLV75533 in the same package. First compare the pins of the two
> datasheets. Then change the schematic and the board, and show me what changed.

- The agent runs the ERC and the DRC before the change. Thus it can tell which errors are from its work.
- Two parts in the same package can have their pins in a different order. No check of KiCad finds this
  error, thus the comparison of the datasheets is important.
- At the end, ask for a comparison with the state before the change. The agent can compare with a commit
  of git, a folder or a ZIP file. The answer has the components, the connections, the footprints and the
  rules that changed, and for each net the numbers of its new and removed tracks. Of a large change, it
  shows only the first rows and the number of the others.

## A review of a design

The agent changes nothing when you only ask questions:

> Read the project `~/boards/sensor`. Explain the supply, and tell me what you would do differently.

> Does each supply pin of U1 have a capacitor, and is it near the pin?

> Which nets have the longest tracks? Do the two tracks of the USB pair have the same length?

## Parts and datasheets

The agent uses these fields of a component:

| Field | Content |
|---|---|
| `Value` | The general value, for example `100nF 10V` |
| `MPN` | The part numbers that you can order, the fitted part first. `-` tells that the component needs no part |
| `Value_Confirmed`, `MPN_Confirmed` | Hidden copies of the two fields at the time when you confirmed the part |

When a value or a part number changes after your confirmation, the agent can tell you. This finds the
usual error that somebody changed the value and not the part number.

[datasheet-lens](https://github.com/turbyho/datasheet-lens) is a different MCP server, for the datasheets.
With it, the agent reads the values from the original pages, and compares the parts of the BOM with the
datasheets of the project.

## Older projects

KiCad 10 cannot open a file that KiCad 11 saved. Thus the agent does not convert a project that you did
not tell it to convert:

- The agent can read a project of KiCad 6 to 10. Nothing changes. Save a project of KiCad 5 with one of these
  versions first.
- When you ask for a change, the agent asks first if it can convert the project.
- The conversion does the schematic, the board and the libraries in the project folder, or nothing. It
  keeps the old files in a ZIP file in the project folder. To go back, unpack this file.
- A library in a git submodule or outside of the project folder does not change, because other projects can
  use it. The agent converts the library of a submodule only when you ask for it.

To continue in KiCad 10, use [version 0.3](https://github.com/turbyho/kicad-workbench/tree/v0.3.0) of the
server.

## Before you order a board

> Make the files for the manufacturer, the BOM and the drawings.

The agent exports the Gerber and drill files as a ZIP file, the positions of the components, the BOM, a
STEP file and PDF drawings. A DRC runs before the export.

WARNING: LOOK AT THE FILES YOURSELF BEFORE YOU ORDER. AN AGENT CAN MAKE AN ERROR THAT NO CHECK FINDS, AND
YOU PAY FOR THE BOARDS.

1. Read the schematic one time from the start to the end.
2. Compare the pins of each new symbol and the pads of each new footprint with the datasheet.
3. Open the Gerber files in a viewer. Look at the outline, the holes and the solder mask.
4. Look at the rotation of the components in the preview of the manufacturer. Some manufacturers use a
   different zero direction than KiCad.
5. Save the open windows of KiCad before the export.

## Limits

- The server has no autorouter, no simulation and no calculation of an impedance. Take the width of an
  impedance track from the calculator of your manufacturer.
- The agent cannot see electromagnetic problems. A person must examine an antenna, a fast bus or a
  switching regulator.
- A large board takes time. Ask for one block after the other.
- The API of KiCad 11 does not have all functions of the windows. The
  [guide for the agent](../src/kicad_workbench/guide.md) has the exact limits.
