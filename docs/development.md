# Development

## Setup

```sh
git clone https://github.com/turbyho/kicad-workbench.git
cd kicad-workbench
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest tests/ -q
```

You need Python 3.12 or later. On Windows, the programs are in `.venv\Scripts`. The tests do not need KiCad.

To try your code with an agent, give the MCP client the command `.venv/bin/kicad-workbench` with its full
path. The server keeps the code of its start: restart the client after a change.

## Tests and format

```sh
.venv/bin/python -m pytest tests/ -q
.venv/bin/ruff check src tests
.venv/bin/ruff format --diff <changed files>
```

- CI runs the tests on Linux, Windows and macOS with Python 3.12 and 3.14.
- The version of ruff is in `requirements-dev.txt`. A different version can find different problems.
- Format only the new and the changed lines.
- The tests use a small imitation of KiCad. They cannot show that KiCad agrees. Thus also try a new or a
  changed tool with KiCad 11. Compare its result with a different source, for example the API with
  `kicad-cli`. Write in the pull request what you tried, and with which version of KiCad.

CAUTION: USE A COPY OF A PROJECT FOR YOUR TRIALS, FOR EXAMPLE OF A DEMO OF KICAD. THE TOOLS SAVE THE
FILES.

## Structure

```
src/kicad_workbench/
├── server.py            the MCP server: its instructions, and the import of the tools
├── guide.md             the details for the agent, a resource of the server
├── background_jobs.py   a call that takes longer than 20 s becomes a job
├── version_check.py     the notice about a newer release
├── errors.py            the errors that a user can correct
├── tools/               the tools, one module for each area
└── utils/               the work of the tools
```

These modules are the base of all others. Read them first:

| Module | Content |
|---|---|
| `utils/session.py` | The connection to KiCad: the window that has the document open, else a `kicad-cli api-server` for the call. Only this module starts a connection |
| `utils/documents.py` | The files of a project, the lock of a window, and `one_change`: two changes of a project cannot run at the same time |
| `utils/schematic_edit.py`, `utils/board_edit.py` | The path of each change: the refusal of an old format and of a window with no API, then the save |
| `utils/sheet_change.py` | The path of each change of a drawing: the netlist before and after, and the return to the old state |
| `utils/board_comparison.py` | The errors before and after a change of a board |
| `utils/tool_errors.py` | The answer of a tool for an error |

## Rules

### KiCad does the work

1. Use the API of KiCad 11 to read and to change a document, and `kicad-cli` for the outputs and the
   conversions. Write your own code only where the two have no function.
2. Use only documented interfaces: the `.proto` files, the docstrings of
   [kicad-python](https://gitlab.com/kicad/code/kicad-python), the
   [API pages of KiCad](https://dev-docs.kicad.org/en/apis-and-binding/ipc-api/index.html) and the help of
   `kicad-cli`. Do not use a call that they mark as internal or unstable.
3. Do not write KiCad files yourself. There are two exceptions, because the API cannot do this work at this
   time: the stackup, the new or changed symbols, and the new footprints. KiCad reads and saves their result.
4. A tool must not guess. It gives the facts, and the agent or the user decides.

### Clean room

The license of this project is MIT, and KiCad has the GPL. You can read the source of KiCad to learn how it
operates. Do not translate its code. Do not use or open the code of a GPL library, for example kiutils.

### Tools

- A tool is an `async` function with `@mcp.tool(output_schema=None)` in `tools/`. Its docstring is the
  description for the agent. Keep it short: what the tool does, when to use it, and what the agent must
  know before the call. A client can cut it after 2048 characters.
- A detail goes into `guide.md`. A rule for all tools goes into the instructions in `server.py`.
- An answer is Markdown. An error starts with "❌" and a warning with "⚠️". Use "✅" only when the tool
  checked the full item. Tell the source of the data: the window or the files.
- For an error that the user can correct, raise `InputError` or an other `WorkbenchError`. A plain
  `ValueError` is a defect of the server.
- Run file reads, requests to KiCad and other programs off the event loop (`asyncio.to_thread`).
- Add the tool to `docs/tools.md`. A test compares the list with the server.

### Text

Write all English text in ASD-STE100 Simplified Technical English: docstrings, comments, messages, commits
and documentation. A comment tells the fact and its reason.

## Pull requests

Open an [issue](https://github.com/turbyho/kicad-workbench/issues) first for a larger change. Make one change
for each pull request, with a test for it.

The version of `kicad-python-nightly` is exact in `pyproject.toml` and `requirements.txt`. A newer version is
a change of its own: run the tests, and try the tools with KiCad.
