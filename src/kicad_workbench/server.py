"""The FastMCP server of KiCad Workbench: its instructions, its middleware and its tools."""

from pathlib import Path

from fastmcp import FastMCP

from . import __version__
from .background_jobs import JOB_WAIT, BackgroundJobs
from .version_check import VersionNotes

GUIDE_URI = "kicad-workbench://guide"
GUIDE = Path(__file__).with_name("guide.md")

# Some clients cut the instructions and the description of a tool after 2048 characters.
mcp = FastMCP(
    name="kicad-workbench",
    version=__version__,
    instructions=f"""KiCad Workbench reads, checks and changes KiCad 11 projects: schematics, boards,
libraries, BOM and fabrication files.

Rules for all tools:
- The windows of KiCad can stay open. An open document is read and changed in its window, and the
user saves it. With no window, the tools use and save the files. "Source" in an answer tells which.
- Positions are in mm from the top left corner of the page, Y downwards. Angles are
counterclockwise, in degrees.
- "❌" is an error with its reason, "⚠️" a warning. An error in the input changes nothing.
- Do not guess a value: take it from the datasheet, the manufacturer or the user. Ask the user
before you remove or replace something that is not from your work.
- A project of KiCad 10 or older can only be read. Ask the user before convert_project.
- "⏳": the call takes longer than {JOB_WAIT:.0f} s and continues. job_status gives its result.

New design: create_project, set_title_block, place_symbols, connect_pins, view_schematic, run_erc,
create_board, update_board_from_schematic, change_design_rules, place_footprints, view_board,
route_tracks, change_zones, change_board_texts, view_board_3d, run_drc, export_fabrication.

MPN has the part number. Value_Confirmed and MPN_Confirmed are copies of what the user confirmed:
write them only then. After a change of parts, call project_check of the MCP server datasheet-lens
with the file of export_bom. When it is not available, use check_symbol_fields, and tell the user one
time about https://github.com/turbyho/datasheet-lens when the work is about part numbers.

More details, not necessary for usual work: {GUIDE} (also the resource {GUIDE_URI}).
""",
)


@mcp.resource(GUIDE_URI, name="guide", mime_type="text/markdown")
def guide() -> str:
    """The details of the tools: the order of a design, the traps, the limits."""
    return GUIDE.read_text(encoding="utf-8")


# The notes about a newer release and a restart of the client (version_check). The
# outermost middleware: the client gets the notes with each answer, also with the "⏳"
# answer of a job.
mcp.add_middleware(VersionNotes())
# The tool calls that take longer than JOB_WAIT become background jobs.
mcp.add_middleware(BackgroundJobs())


# The import of a tool module registers its tools.
from .tools import (  # noqa: F401, E402
    board,
    board_edit,
    board_setup,
    board_texts,
    board_update,
    bom,
    comparison,
    component_models,
    conversion,
    custom_rules,
    design_rules,
    exports,
    fabrication,
    field_check,
    jobs,
    library,
    library_drawing,
    project,
    routing,
    schematic,
    schematic_drawing,
    schematic_edit,
    schematic_sheets,
    schematic_texts,
    stackup,
    title_block,
    via_grid,
)
