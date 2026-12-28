"""The FastMCP server of KiCad Workbench: its instructions, its middleware and its tools."""

from fastmcp import FastMCP

from .background_jobs import JOB_WAIT, BackgroundJobs
from .version_check import VersionNotes

mcp = FastMCP(
    name="kicad-workbench",
    instructions=f"""KiCad Workbench for KiCad 11. This version is in development: it has no
    tool for a KiCad project yet. For KiCad 10, the user installs "kicad-workbench<1".

    An error starts with "❌", a warning with "⚠️".

    A tool call that takes longer than {JOB_WAIT:.0f} s becomes a background job (an MCP client
    stops a call after its timeout, Claude Desktop after 60 s): the answer starts with
    "⏳" and gives the job ID. The work continues. Call job_status with the job ID for
    the result, or with no ID for the list of the jobs. A call of the tool with the same
    arguments while the job runs starts no second run: it waits for the same job.
    """,
)


# The notes about a newer release and a restart of the client (version_check). The
# outermost middleware: the client gets the notes with each answer, also with the "⏳"
# answer of a job.
mcp.add_middleware(VersionNotes())
# The tool calls that take longer than JOB_WAIT become background jobs.
mcp.add_middleware(BackgroundJobs())


# The import of a tool module registers its tools.
from .tools import jobs  # noqa: F401, E402
