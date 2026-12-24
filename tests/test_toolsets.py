"""The tools a server exposes: groups (MCP_TOOLSETS), tools added (MCP_TOOLS) or excluded
(MCP_EXCLUDE_TOOLS). Unknown names refuse to start; a tool left out is not listed, and a
call to it is refused as one to an unknown tool."""

import logging

import anyio
import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from akko_mcp_atlas.config import BUILTIN_TOOLS, TOOLSETS
from akko_mcp_atlas.server import build_server, instructions_for
from tests.atlas_double import FakeAtlas
from tests.tool_doubles import core_config, default_tools, settings


@pytest.fixture(autouse=True)
def _quiet_http():
    """httpx logs each request at INFO: not what these tests read."""
    logging.getLogger("httpx").setLevel(logging.WARNING)


def _real(name, instructions=None):
    return MCPServer(name, instructions=instructions)


def _server(config, fake=None):
    mcp, _ = build_server(
        config, settings=settings(), transport=fake or FakeAtlas(), mcp_factory=_real
    )
    return mcp


def _listed(mcp):
    return [tool.name for tool in anyio.run(mcp.list_tools)]


def test_seven_groups_hold_the_nineteen_tools_once_each():
    """Every built-in tool is in one group exactly."""
    assert list(TOOLSETS) == [
        "search",
        "entity",
        "lineage",
        "glossary",
        "types",
        "relationship",
        "admin",
    ]
    flat = [name for group in TOOLSETS.values() for name in group]
    assert flat == list(BUILTIN_TOOLS) and len(set(flat)) == 19


def test_the_default_exposes_every_group_but_relationship_and_says_nothing_of_it():
    """MCP_TOOLSETS unset: no tool answers the GUID get_relationship needs. The hosts are told
    nothing of the tools, nor when it is added."""
    config = core_config()
    assert config.exposed_tools() == default_tools() and not config.tools_restricted()
    assert "exposes these tools" not in instructions_for(config)
    assert _listed(_server(config)) == default_tools()
    assert set(BUILTIN_TOOLS) - set(default_tools()) == {"get_relationship"}
    whole = core_config(tools="get_relationship")
    assert whole.exposed_tools() == list(BUILTIN_TOOLS) and not whole.tools_restricted()
    assert core_config(exclude_tools="get_relationship").problems() == []


def test_groups_tools_and_exclusions_combine_in_the_servers_order():
    """Groups, plus tools, less exclusions, in the order of registration; spaces ignored."""
    config = core_config(
        toolsets=" lineage , search",
        tools="get_type",
        exclude_tools="search_dsl,get_catalog_overview",
    )
    assert config.exposed_tools() == ["search_entities", "get_lineage", "get_type"]
    assert config.tools_restricted() and config.problems() == []
    assert core_config(toolsets="").exposed_tools() == []
    assert core_config(toolsets="", tools="get_entity").exposed_tools() == ["get_entity"]


def test_a_tool_left_out_is_not_listed_and_its_call_is_refused_as_unknown():
    """Absent from tools/list; a call answers Unknown tool, and Atlas is never asked."""
    fake = FakeAtlas()
    config = core_config(toolsets="glossary", exclude_tools="get_term")
    mcp = _server(config, fake)
    assert _listed(mcp) == ["list_glossaries", "get_glossary"]
    for name in ("get_term", "get_entity", "search_dsl"):
        with pytest.raises(ToolError, match="Unknown tool"):
            anyio.run(mcp.call_tool, name, {"guid": "g", "query": "x"})
    assert fake.requests == []


def test_the_hosts_are_told_which_tools_are_exposed_when_fewer_than_all():
    """The instructions end with the list of the tools exposed."""
    config = core_config(toolsets="types")
    assert instructions_for(config).endswith(
        " The administrator of this server exposes these tools only: list_types, get_type."
    )
    mcp = _server(config)
    assert mcp.instructions.endswith("list_types, get_type.")


def test_an_unknown_group_or_tool_refuses_to_start():
    """A group or a tool that does not exist is a problem naming what exists."""
    problems = core_config(toolsets="search,nope", tools="drop_table").problems()
    assert any("MCP_TOOLSETS names 'nope'" in p and "admin" in p for p in problems)
    assert any("MCP_TOOLS names 'drop_table'" in p and "get_server_info" in p for p in problems)
    with pytest.raises(ValueError, match="MCP_TOOLSETS names 'nope'"):
        _server(core_config(toolsets="nope"))


def test_nothing_exposed_refuses_to_start_unless_a_plugin_adds_tools():
    """No built-in tool and no plugin: a problem; a plugin or an extension may serve alone."""
    assert any("leave no tool exposed" in p for p in core_config(toolsets="").problems())
    assert not any(
        "leave no tool exposed" in p
        for p in core_config(toolsets="", tool_plugins="mine").problems()
    )
    assert not any(
        "leave no tool exposed" in p for p in core_config(toolsets="", extensions="x").problems()
    )


def test_a_plugin_tool_can_be_excluded_by_name():
    """MCP_EXCLUDE_TOOLS removes a plugin's tool too; one that is no tool refuses to start."""

    def registrar(mcp, client):
        @mcp.tool()
        def extra() -> str:
            return "x"

        @mcp.tool()
        def kept() -> str:
            return "k"

    def build(config):
        mcp, _ = build_server(
            config,
            settings=settings(),
            transport=FakeAtlas(),
            mcp_factory=_real,
            extra_tool_registrars=[registrar],
        )
        return mcp

    mcp = build(core_config(toolsets="admin", exclude_tools="extra"))
    assert _listed(mcp) == ["get_server_info", "kept"]
    with pytest.raises(ValueError, match="MCP_EXCLUDE_TOOLS names 'ghost'"):
        build(core_config(exclude_tools="ghost"))
