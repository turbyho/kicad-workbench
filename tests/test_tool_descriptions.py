"""Tests of the texts that the agent reads: the instructions, the tools and the guide."""

import asyncio
import re
import sys
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.utilities.types import Image

from kicad_workbench import __version__
from kicad_workbench.server import GUIDE, GUIDE_URI, mcp

CUT = 2048  # Some clients cut the instructions and the description of a tool here.
ROOT = Path(__file__).parents[1]
TOOLS = "kicad_workbench.tools."
# Names in the texts that look like tools, and are not tools of this server.
OTHER = {"project_check", "diff_pair_gap", "within_pairs"}


@pytest.fixture(scope="module")
def tools():
    return {tool.name: tool for tool in asyncio.run(mcp.list_tools())}


def named_tools(text):
    """The names in a text that have the form of a tool: a verb and an underline."""
    verbs = "add|change|check|compare|connect|convert|copy|create|export|fill|find|get|job|list|move|place|project|replace"
    verbs += "|remove|route|run|search|set|swap|update|view"
    return set(re.findall(rf"\b(?:{verbs})_[a-z0-9_]+", text)) - OTHER


def test_the_client_does_not_cut_the_texts(tools):
    # The path of the guide has a different length on each computer.
    assert len(mcp.instructions.replace(str(GUIDE), "")) < CUT - 200
    assert {n for n, tool in tools.items() if len(tool.description) > 1000} == set()


def test_each_parameter_has_a_description(tools):
    for name, tool in tools.items():
        for parameter, schema in tool.parameters["properties"].items():
            assert schema.get("description"), (name, parameter)


def test_a_wrong_key_and_a_list_with_a_wrong_length_are_refused(tools):
    """Without these limits, a tool would leave out an unknown key and tell nothing."""

    def parts(value):
        if isinstance(value, dict):
            yield value
        for child in value.values() if isinstance(value, dict) else value:
            if isinstance(child, dict | list):
                yield from parts(child)

    for name, tool in tools.items():
        for part in parts(tool.parameters):
            if isinstance(part.get("properties"), dict):
                assert part.get("additionalProperties") is False, (name, part.get("title"))
            if part.get("items") == {"type": "number"} and name != "change_stackup":
                assert part.get("maxItems"), (name, part)


def test_no_answer_goes_two_times(tools):
    """With an output schema, FastMCP sends the text again as structured content."""
    assert [name for name, tool in tools.items() if tool.output_schema is not None] == []


def test_the_pictures_have_the_class_that_fastmcp_sends():
    """FastMCP gives the agent only the name of an object of the class of the package mcp."""
    modules = [module for name, module in sys.modules.items() if name.startswith(TOOLS)]
    images = {module.__name__: module.Image for module in modules if hasattr(module, "Image")}
    assert len(images) > 5 and set(images.values()) == {Image}


def test_the_texts_name_only_tools_that_are_there(tools):
    texts = {"instructions": mcp.instructions, "guide": GUIDE.read_text(encoding="utf-8")}
    texts["docs"] = (ROOT / "docs/tools.md").read_text(encoding="utf-8")
    texts |= {name: f"{tool.description} {tool.parameters}" for name, tool in tools.items()}
    properties = {p for tool in tools.values() for p in tool.parameters["properties"]}
    for name, text in texts.items():
        assert named_tools(text) - set(tools) - properties == set(), name


def test_the_documentation_has_each_tool(tools):
    rows = re.findall(r"^\| `(\w+)` \|", (ROOT / "docs/tools.md").read_text(encoding="utf-8"), re.M)
    assert sorted(rows) == sorted(tools)


def test_the_guide_is_a_resource():
    [content] = asyncio.run(mcp.read_resource(GUIDE_URI)).contents
    assert content.content == GUIDE.read_text(encoding="utf-8")
    links = re.findall(r"\(#([\w-]+)\)", content.content)
    titles = re.findall(r"^## (.*)$", content.content, re.M)
    assert links == [re.sub(r"[^\w-]", "", title.lower().replace(" ", "-")) for title in titles]


async def test_the_client_gets_the_version_of_the_package():
    async with Client(mcp) as client:
        assert client.initialize_result.serverInfo.version == __version__
