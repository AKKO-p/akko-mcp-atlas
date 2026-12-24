"""The tools as an MCP host lists them: schemas any host reads (no anyOf, which Mistral
refuses), read-only annotations, the note on untrusted text, no output schema."""

import json
import logging

import anyio
import pytest
from mcp.server.mcpserver import MCPServer

from akko_mcp_atlas.config import BUILTIN_TOOLS
from akko_mcp_atlas.server import build_server
from akko_mcp_atlas.tooling import UNTRUSTED_NOTE
from akko_mcp_atlas.tools import TITLES
from tests.atlas_double import FakeAtlas
from tests.tool_doubles import core_config, settings


@pytest.fixture(autouse=True)
def _quiet_http():
    """httpx logs each request at INFO: not what these tests read."""
    logging.getLogger("httpx").setLevel(logging.WARNING)


@pytest.fixture(scope="module")
def listed():
    """The tools of a real MCPServer, as tools/list answers them."""
    mcp, _ = build_server(
        core_config(),
        settings=settings(),
        transport=FakeAtlas(),
        mcp_factory=lambda name, instructions=None: MCPServer(name, instructions=instructions),
    )
    return {tool.name: tool for tool in anyio.run(mcp.list_tools)}


def _keys(node):
    """Every key of a JSON document, at any depth."""
    if isinstance(node, dict):
        for key, value in node.items():
            yield key
            yield from _keys(value)
    elif isinstance(node, list):
        for item in node:
            yield from _keys(item)


def test_every_tool_is_listed_in_order(listed):
    """The eighteen built-in tools, in the order of registration."""
    assert list(listed) == list(BUILTIN_TOOLS)


def test_no_schema_holds_any_of_or_a_null(listed):
    """No anyOf, oneOf or allOf, no null type: a schema every host reads."""
    for name, tool in listed.items():
        keys = set(_keys(tool.input_schema))
        assert not keys & {"anyOf", "oneOf", "allOf", "$ref"}, name
        assert '"null"' not in json.dumps(tool.input_schema), name
        assert tool.input_schema["type"] == "object"


def test_the_schemas_name_the_arguments_and_their_types(listed):
    """Required arguments, defaults, enums of the directions and the categories."""
    lineage = listed["get_lineage"].input_schema
    assert lineage["required"] == ["guid"]
    assert lineage["properties"]["direction"]["enum"] == ["INPUT", "OUTPUT", "BOTH"]
    depth = dict(lineage["properties"]["depth"])
    depth.pop("title", None)  # the SDK writes one before 2.4, and none since: a host needs none
    assert depth == {
        "default": 0,
        "type": "integer",
        "minimum": 0,
        "description": "the hops at most; 0: the server's default",
    }
    types = listed["list_types"].input_schema["properties"]["category"]
    assert types["enum"][0] == "entity" and len(types["enum"]) == 6
    assert listed["search_entities"].input_schema.get("required") is None
    assert listed["get_entity"].input_schema["properties"]["include_relations"]["type"] == (
        "boolean"
    )
    assert listed["get_server_info"].input_schema["properties"] == {}


def test_every_tool_is_annotated_read_only_with_its_title(listed):
    """readOnlyHint true, destructiveHint false, idempotent, closed world."""
    for name, tool in listed.items():
        hints = tool.annotations
        assert hints.title == TITLES[name]
        assert hints.read_only_hint is True and hints.destructive_hint is False
        assert hints.idempotent_hint is True and hints.open_world_hint is False


def test_every_description_ends_with_the_note_on_untrusted_text(listed):
    """The tool's own words first, then the note; no output schema: answered once, as
    text."""
    for name, tool in listed.items():
        assert tool.description.rstrip().endswith(UNTRUSTED_NOTE), name
        assert not tool.description.startswith(UNTRUSTED_NOTE), name
        assert tool.output_schema is None, name
