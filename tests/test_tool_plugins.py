"""Tool plugins: other packages add tools through an entry point, chosen by name.

``MCP_TOOL_PLUGINS`` names the plugins to load, each an entry point under
``akko_mcp_atlas.tools`` whose object is a registrar ``(mcp, client)`` or
``(mcp, client, tools)``. Nothing is loaded that is not named; an unknown name refuses to
start.
"""

import json
import logging

import pytest

from akko_mcp_atlas import plugins
from akko_mcp_atlas.audit import InMemoryAudit
from akko_mcp_atlas.server import build_server
from tests.atlas_double import FakeAtlas
from tests.tool_doubles import FakeMCP, core_config, settings


@pytest.fixture(autouse=True)
def _quiet_http():
    """httpx logs each request at INFO: not what these tests read."""
    logging.getLogger("httpx").setLevel(logging.WARNING)


class _EP:
    def __init__(self, name, obj):
        self.name, self._obj = name, obj

    def load(self):
        return self._obj


def _registrar(mcp, client):
    mcp.registered = True


def test_no_plugin_named_means_no_registrar(monkeypatch):
    """Unset or blank: none, and the entry points are not even read."""
    monkeypatch.setattr(plugins, "_entry_points", lambda: pytest.fail("read"))
    assert plugins.tool_registrars({"MCP_TOOL_PLUGINS": " , "}) == []
    assert plugins.tool_registrars({}) == []


def test_named_plugins_are_loaded_in_order_from_the_entry_point_group(monkeypatch):
    """The order of MCP_TOOL_PLUGINS, spaces ignored."""

    def other(mcp, client):
        return None

    monkeypatch.setattr(
        plugins, "_entry_points", lambda: [_EP("akko-ai", _registrar), _EP("other", other)]
    )
    assert plugins.tool_registrars({"MCP_TOOL_PLUGINS": "other, akko-ai"}) == [other, _registrar]


def test_an_unknown_plugin_refuses_to_start_and_names_what_is_installed(monkeypatch):
    """The installed names, or none."""
    monkeypatch.setattr(plugins, "_entry_points", lambda: [_EP("akko-ai", _registrar)])
    with pytest.raises(ValueError, match=r"unknown tool plugin 'nope'.*akko-ai"):
        plugins.tool_registrars({"MCP_TOOL_PLUGINS": "nope"})
    monkeypatch.setattr(plugins, "_entry_points", lambda: [])
    with pytest.raises(ValueError, match=r"installed plugins: none"):
        plugins.tool_registrars({"MCP_TOOL_PLUGINS": "nope"})


def test_entry_points_are_read_from_the_tools_group():
    """No plugin is installed in the test environment: the group is empty, not absent."""
    assert plugins.ENTRY_POINT_GROUP == "akko_mcp_atlas.tools"
    assert list(plugins._entry_points()) == []


def test_a_plugin_tool_reads_atlas_as_the_call_and_is_audited(monkeypatch):
    """A three-argument registrar receives the built-in tools: its tool reads Atlas with the
    call's credentials, and its call is audited like a built-in one."""

    def registrar(mcp, client, tools):
        @mcp.tool()
        async def atlas_version() -> str:
            credentials = await tools.identity.credentials()
            doc = await client.get("/admin/version", credentials=credentials)
            return json.dumps({"version": doc["Version"], "as": credentials.user})

    monkeypatch.setattr(plugins, "_entry_points", lambda: [_EP("versions", registrar)])
    audit = InMemoryAudit()
    mcp, _ = build_server(
        core_config(tool_plugins="versions"),
        settings=settings(),
        transport=FakeAtlas(),
        mcp_factory=lambda name, **_: FakeMCP(),
        extra_tool_registrars=plugins.tool_registrars({"MCP_TOOL_PLUGINS": "versions"}),
        audit=audit,
    )
    assert json.loads(mcp.tools["atlas_version"]()) == {
        "version": "2.1.0.7.1.9.1000-1",
        "as": "svc",
    }
    assert audit.events[-1].tool == "atlas_version" and audit.events[-1].ok
    assert audit.events[-1].atlas_user == "svc"
