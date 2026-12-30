# Installation

You install three things: KiCad 11, the server, and the entry in your MCP client. Then you turn on the
API in KiCad.

- [KiCad 11](#kicad-11)
- [The server](#the-server)
- [The MCP client](#the-mcp-client)
- [The API of KiCad](#the-api-of-kicad)
- [A test of the installation](#a-test-of-the-installation)
- [Windows and macOS](#windows-and-macos)
- [Settings](#settings)
- [Upgrade and removal](#upgrade-and-removal)
- [Problems](#problems)

## KiCad 11

KiCad 11 is a release candidate at this time (December 2026). The release candidate 1 is too old for the
server: its API has no functions for the library tables, thus the library tools and the conversion of a
project give an error. Install a nightly build from 27 December 2026 or later, or the next release
candidate. We use the build 11.0.0-rc1-545. The [download page of KiCad](https://www.kicad.org/download/)
has the nightly builds for each system.

CAUTION: KiCad 10 cannot open a file that KiCad 11 saved. Keep a copy of a project, or keep it in git,
before you open it in KiCad 11.

The server needs the program `kicad-cli` of KiCad 11. It looks for these programs, and uses the first
one of version 11:

1. `kicad-cli` in `PATH`
2. `kicad-cli-nightly` in `PATH`, the name in some Linux packages
3. macOS: `/Applications/KiCad/KiCad.app` and `/Applications/KiCad Nightly/KiCad.app`
4. Windows: the newest version in `C:\Program Files\KiCad`

Thus KiCad 10 can stay on the computer. On macOS, see the note about the
[name of the folder](#windows-and-macos). For a KiCad 11 in a different folder, set `KICAD_CLI` (see
[Settings](#settings)). We do not use the AppImage or the Flatpak package.

The libraries of the 3D models can be a separate package (for example on Linux). Without them, the 3D
pictures and the STEP files have no components.

## The server

You need Python 3.12 or later, and git. Install the server with one of these tools:

```sh
uv tool install git+https://github.com/turbyho/kicad-workbench
```

```sh
pipx install git+https://github.com/turbyho/kicad-workbench
```

The two make the command `kicad-workbench` in an environment of its own. Do not install it into the
Python of KiCad: this is not necessary.

Version 1.0 is not on PyPI at this time: `pipx install kicad-workbench` installs version 0.3 for KiCad 10.

The installation also gets
[kicad-python-nightly](https://pypi.org/project/kicad-python-nightly/), the development build of the
Python package for the API of KiCad. The KiCad team makes it. The server uses one exact version of it,
because its functions can change with each build.

## The MCP client

The server uses stdio, and it has no arguments. The name `kicad` is an example.

**Claude Code**

```sh
claude mcp add --scope user kicad -- kicad-workbench
```

**Claude Desktop** and other clients with a JSON file:

```json
{
  "mcpServers": {
    "kicad": {
      "command": "/home/USER/.local/bin/kicad-workbench"
    }
  }
}
```

Give the full path of the command, because such a client does not always have the `PATH` of your shell.
`which kicad-workbench` shows the path (Windows: `where.exe kicad-workbench`). Claude Desktop has the file
here:

- Windows: `%APPDATA%\Claude\claude_desktop_config.json`
- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`

Restart the client after the change.

## The API of KiCad

The API is off in a new KiCad. To let the agent use your open windows:

1. Open Preferences > Preferences > Plugins.
2. Select "Enable KiCad API".

When the API is off, the tools work with the saved files. They refuse a change of a document that a
window has open, because the next save of that window would remove the change.

## A test of the installation

Ask the agent:

> Make a KiCad project "test" in a new folder in my home folder, place a resistor and an LED, connect
> them, and show me the schematic.

The agent must show a picture of the sheet. Then open the project in KiCad, and ask for a third
component. It must come up in the open window.

## Windows and macOS

We develop and use the server on Linux. On 30 December 2026 we ran our checks with KiCad 11.0.0-rc1-687 on
Windows 11 and on macOS 27 (Apple silicon). The tools read and changed projects on the disk and in open
windows. We do not use the two systems for daily work.

**Windows:**

- Only the first KiCad program has an API. Open the schematic and the board from the project manager, then
  they are in one program. For a second program, the server tells you that the window does not answer.
- Start the client and KiCad with the same rights. When only one of them runs as administrator, the exports
  from an open window fail.

**macOS:**

- The folder of a nightly build has the name `KiCad`, as the folder of KiCad 10. To keep KiCad 10, give the
  new folder the name `KiCad Nightly` before you put it into `/Applications`.
- At its first start, KiCad asks for access to your Documents folder. It does not continue before you answer.

If something does not operate, tell us in an [issue](https://github.com/turbyho/kicad-workbench/issues).

## Settings

Set these environment variables in the configuration of the MCP client (the key `env` in a JSON file).
None of them is necessary.

| Variable | Effect |
|---|---|
| `KICAD_CLI` | The full path of the `kicad-cli` of KiCad 11 |
| `KICAD_API_SOCKET` | The address of the API of a running KiCad, when it is not the default one |
| `KICAD_WORKBENCH_NO_UPDATE_CHECK` | `1` stops the question to PyPI for a newer release |

When the server starts, it asks PyPI for a newer release of version 1. When PyPI has one, the next question
goes out after 24 hours or later. Until the first release of version 1, each start asks. The request has no
data about you or your projects. The server does not
tell about new commits in the repository.

## Upgrade and removal

```sh
uv tool upgrade kicad-workbench      # or: pipx reinstall kicad-workbench
uv tool uninstall kicad-workbench    # or: pipx uninstall kicad-workbench
```

After an upgrade, restart the MCP client: the running server keeps the old code. After a removal, also
delete the entry in the client (Claude Code: `claude mcp remove --scope user kicad`) and the cache
folder of the server:

- Linux: `~/.cache/kicad-workbench`
- macOS: `~/Library/Caches/kicad-workbench`
- Windows: `%LOCALAPPDATA%\kicad-workbench`

## Problems

| Message or problem | Solution |
|---|---|
| "no handler available for request" | KiCad is too old, for example the release candidate 1. Install a [newer build](#kicad-11) |
| "KiCad 11 is not installed" | The message lists the programs that the server found. Install KiCad 11, or set `KICAD_CLI` |
| "The Python package kicad-python for KiCad 11 is not installed" | Install the server with the commands above. Version 0.9 from PyPI is for KiCad 10 |
| The agent does not see the changes that you did not save | Turn on the [API of KiCad](#the-api-of-kicad) |
| A tool refuses a change because a window has the document open | Turn on the API, and close each open dialog in KiCad. Or close the document |
| "The schematic has the format of KiCad 10 or older" | The project is from an older KiCad. See [Older projects](working-with-the-agent.md#older-projects) |
| The client does not find the command | Give the full path of `kicad-workbench` in the configuration |
| The 3D picture has no components | Install the library of the 3D models of KiCad 11 |
| An answer starts with "⏳" | This is not an error. The work takes longer than 20 s and continues. The agent gets the result later |

For an other problem, write an [issue](https://github.com/turbyho/kicad-workbench/issues). Give the
message of the tool, your operating system and the version of KiCad (Help > About KiCad). Do not
attach a design that must stay private.
