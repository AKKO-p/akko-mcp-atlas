"""Server assembly: the settings checked, the hosts told, the built-in tools registered,
the plugins' tools audited, the request bound for the audit line."""

import asyncio
import json
import logging
from types import SimpleNamespace

import anyio
import pytest
from mcp.server.mcpserver import MCPServer

from akko_mcp_atlas import server as server_module
from akko_mcp_atlas import spans
from akko_mcp_atlas.audit import (
    TRACE_FROM_CLIENT,
    TRACE_FROM_EDGE,
    InMemoryAudit,
    current_mcp_client,
    current_rpc,
    current_trace,
    reset_edge_trace,
    set_edge_trace,
)
from akko_mcp_atlas.config import BUILTIN_TOOLS, Config
from akko_mcp_atlas.execution import CallGate
from akko_mcp_atlas.extensions import Extension
from akko_mcp_atlas.server import (
    _AuditedServer,
    _expose,
    _takes_tools,
    _trace_of,
    bind_mcp_client,
    build_server,
    guidance_for,
    instructions_for,
    request_binding,
)
from akko_mcp_atlas.token_exchange import TokenExchange
from akko_mcp_atlas.tools import AtlasTools
from tests.atlas_double import FakeAtlas
from tests.tool_doubles import SERVICE_ENV, FakeMCP, core_config, default_tools, settings

TRACE = "0af7651916cd43dd8448eb211c80319c"
SPAN = "b7ad6b7169203331"
TRACEPARENT = f"00-{TRACE}-{SPAN}-01"


@pytest.fixture(autouse=True)
def _quiet_http():
    """httpx logs each request at INFO: not what these tests read."""
    logging.getLogger("httpx").setLevel(logging.WARNING)


def _real(name, instructions=None):
    return MCPServer(name, instructions=instructions)


def _fake(name, **_):
    return FakeMCP()


def _build(config=None, **kw):
    kw.setdefault("mcp_factory", _fake)
    kw.setdefault("transport", FakeAtlas())
    kw.setdefault("settings", settings())
    return build_server(config or core_config(), **kw)


# instructions_for


def test_the_hosts_are_told_the_warnings_and_the_tools_exposed():
    """The configuration's warnings, the connection's, then the tools when fewer than all."""
    config = core_config(toolsets="admin")
    connection = SimpleNamespace(warnings=lambda: ["ATLAS_URL has an http address"])
    text = instructions_for(config, connection)
    assert text.startswith("WARNING, set by the administrator of this server: ")
    assert "ATLAS_IDENTITY_MODE=service" in text
    assert "; ATLAS_URL has an http address." in text
    assert text.endswith(
        " The administrator of this server exposes these tools only: get_server_info."
    )


def test_a_configuration_that_leaves_nothing_open_tells_the_guidance_only():
    """The default modes, every tool: how to read the catalogue, and no warning."""
    for config, given in (
        (Config(identity_mode="impersonation"), None),
        (Config(identity_mode="jwt"), settings()),
    ):
        assert instructions_for(config, given) == guidance_for(config) != ""


# _AuditedServer


class _Recorder:
    """An MCP server that records what is registered on it."""

    def __init__(self):
        self.tool_calls, self.added, self.removed = [], [], []
        self.extra = "seen"

    def tool(self, *args, **kwargs):
        self.tool_calls.append((args, kwargs))
        return lambda fn: fn

    def add_tool(self, fn, *args, **kwargs):
        self.added.append((fn, args, kwargs))

    def remove_tool(self, name):
        self.removed.append(name)


def test_a_plugin_tool_is_named_as_registered_and_audited():
    """By name= , by a first positional name, or by the function's name; add_tool too; any
    other attribute is the server's."""
    mcp, audit = _Recorder(), InMemoryAudit()
    view = _AuditedServer(mcp, audit, 0.0, 10, "service", CallGate(2))

    async def fn():
        return "x"

    a = view.tool(name="by_kw")(fn)
    view.tool("by_position")(fn)
    view.tool()(fn)
    view.add_tool(fn, name="added_kw")
    view.add_tool(fn, "added_position")
    view.add_tool(fn)
    assert view.names == ["by_kw", "by_position", "fn", "added_kw", "added_position", "fn"]
    assert view.extra == "seen"
    assert asyncio.run(a()) == "x"
    assert asyncio.run(mcp.added[1][0]()) == "x"
    assert [e.tool for e in audit.events] == ["by_kw", "added_position"]
    assert all(e.identity_mode == "service" for e in audit.events)


# request_binding


class _Counter:
    def __init__(self):
        self.count = 0

    def inc(self):
        self.count += 1


def test_the_binding_sets_the_client_the_rpc_and_the_trace_while_a_message_is_handled():
    """What the client declared and the trace of its _meta, then nothing once handled."""
    seen = []

    async def call_next(ctx):
        seen.append((current_mcp_client(), current_rpc(), current_trace()))
        return "answer"

    ctx = SimpleNamespace(
        session=SimpleNamespace(
            client_params=SimpleNamespace(client_info=SimpleNamespace(name="claude", version="1"))
        ),
        protocol_version="2025-06-18",
        request_id=7,
        meta={"traceparent": TRACEPARENT},
    )
    assert asyncio.run(bind_mcp_client(ctx, call_next)) == "answer"
    client, rpc, trace = seen[0]
    assert "claude" in client and rpc == ("2025-06-18", "7")
    assert trace == (TRACE, SPAN, TRACE_FROM_CLIENT)
    assert current_trace() == ("", "", "") and current_mcp_client() == ""
    asyncio.run(request_binding()(SimpleNamespace(), call_next))
    assert seen[1][2] == ("", "", "")


def test_an_invalid_traceparent_is_ignored_and_counted():
    """Counted when metrics are given; the edge's trace, when a proxy set one, is used."""
    metrics = SimpleNamespace(trace_context_invalid=_Counter())
    assert _trace_of({"traceparent": "junk"}, metrics) == ("", "", "")
    assert metrics.trace_context_invalid.count == 1
    assert _trace_of({"traceparent": "junk"}, None) == ("", "", "")
    token = set_edge_trace((TRACE, SPAN))
    try:
        assert _trace_of("not a mapping", metrics) == (TRACE, SPAN, TRACE_FROM_EDGE)
        assert _trace_of({"traceparent": TRACEPARENT}, None)[2] == TRACE_FROM_CLIENT
    finally:
        reset_edge_trace(token)
    assert metrics.trace_context_invalid.count == 1


# _takes_tools and _expose


def test_a_registrar_of_three_arguments_receives_the_tools():
    """Two arguments: no; three, or *args: yes; a callable without a signature: no."""
    assert not _takes_tools(lambda mcp, client: None)
    assert _takes_tools(lambda mcp, client, tools: None)
    assert _takes_tools(lambda *args: None)
    assert not _takes_tools(min)
    assert not _takes_tools(5)


def test_exposing_removes_the_tools_left_out_and_names_the_others():
    """Built-in tools out of the toolsets, added tools excluded; the order kept."""
    mcp = _Recorder()
    config = core_config(toolsets="admin", exclude_tools="mine")
    assert _expose(config, mcp, ["mine", "other"]) == ["get_server_info", "other"]
    assert mcp.removed == [n for n in BUILTIN_TOOLS if n != "get_server_info"] + ["mine"]


def test_an_exclusion_of_no_tool_or_of_every_tool_refuses_to_start():
    """A name that is no tool; nothing left."""
    with pytest.raises(ValueError, match="MCP_EXCLUDE_TOOLS names 'nope'.*get_server_info, a"):
        _expose(core_config(exclude_tools="nope"), _Recorder(), ["a"])
    with pytest.raises(ValueError, match="leave no tool exposed"):
        _expose(core_config(toolsets="", tool_plugins="p", exclude_tools="a"), _Recorder(), ["a"])
    assert _expose(core_config(toolsets=""), _Recorder(), ["a"]) == ["a"]


# build_server


def test_the_server_exposes_the_default_tools_over_the_atlas_given():
    """The default tools, answering from the transport given, exposed in order."""
    exposed = []
    mcp, client = _build(tools_exposed=exposed.extend)
    assert list(mcp.tools) == default_tools() and exposed == default_tools()
    assert client.settings.identity_mode == "service"
    out = json.loads(mcp.tools["get_server_info"]())
    assert out["atlas_version"] == "2.1.0"


def test_a_configuration_with_a_problem_refuses_to_start():
    """Config.problems: ValueError naming each."""
    with pytest.raises(ValueError, match="MCP_READ_ONLY=false"):
        _build(core_config(read_only=False))


def test_the_settings_are_read_from_the_environment_when_not_given(monkeypatch):
    """No settings: read_settings(os.environ)."""
    for name, value in SERVICE_ENV.items():
        monkeypatch.setenv(name, value)
    mcp, client = build_server(core_config(), mcp_factory=_fake, transport=FakeAtlas())
    assert client.settings.clusters == {"hive": "cm"}


def test_an_identity_mode_read_differently_refuses_to_start():
    """The server for jwt, the connection for service."""
    with pytest.raises(ValueError, match="ATLAS_IDENTITY_MODE=service, the server for jwt"):
        _build(Config(identity_mode="jwt"))


def _jwt_settings():
    return settings(
        ATLAS_IDENTITY_MODE="jwt", ATLAS_USER=None, ATLAS_PASSWORD=None, ATLAS_CLUSTERS=None
    )


def test_the_jwt_mode_needs_a_token_exchange_it_can_work_with():
    """Without the exchange settings it refuses to start; with them, or an exchange given,
    it starts and warns the hosts of nothing."""
    config = Config(identity_mode="jwt")
    with pytest.raises(ValueError, match="ATLAS_TOKEN_EXCHANGE_URL"):
        _build(config, settings=_jwt_settings())
    configured = Config(
        identity_mode="jwt",
        token_exchange_url="https://idp.example/token",
        token_exchange_client_id="mcp",
        token_exchange_client_secret="s",
        token_exchange_audience="atlas",
    )
    names = []

    def factory(name, **kw):
        names.append((name, kw))
        return FakeMCP()

    _build(configured, settings=_jwt_settings(), mcp_factory=factory)
    assert names == [("atlas-mcp", {"instructions": guidance_for(configured)})]
    _build(configured, settings=_jwt_settings(), exchange=TokenExchange(configured))


def test_the_hosts_receive_the_instructions_of_the_configuration():
    """The warnings go to the factory as instructions."""
    seen = {}

    def factory(name, instructions=None):
        seen["instructions"] = instructions
        return FakeMCP()

    _build(mcp_factory=factory)
    assert seen["instructions"].startswith("WARNING, set by the administrator")


class _Wrapping(Extension):
    """An extension that wraps the audit and adds a tool."""

    name = "wrapping"

    def __init__(self, seen):
        self.seen = seen

    def wrap_audit(self, audit):
        self.seen.append(audit)
        return audit

    def tool_registrars(self):
        def registrar(mcp, client, tools):
            self.seen.append(isinstance(tools, AtlasTools))

            @mcp.tool()
            def ext_tool():
                return "ext"

        return [registrar]


def test_extensions_wrap_the_audit_and_their_registrars_run_before_the_plugins():
    """The extensions' registrars then the plugins'; each plugin of two or three arguments
    receives what it takes; every added tool is audited."""
    seen, order = [], []
    audit = InMemoryAudit()

    def two(mcp, client):
        order.append(("two", client is not None))

        @mcp.tool()
        def plugin_tool():
            return "p"

    def three(mcp, client, tools):
        order.append(("three", isinstance(tools, AtlasTools)))

    mcp, _ = _build(
        audit=audit,
        extensions=[_Wrapping(seen)],
        extra_tool_registrars=[two, three],
    )
    assert seen == [audit, True]
    assert order == [("two", True), ("three", True)]
    assert list(mcp.tools)[-2:] == ["ext_tool", "plugin_tool"]
    assert mcp.tools["plugin_tool"]() == "p"
    assert audit.events[-1].tool == "plugin_tool"


def test_the_binding_and_the_spans_are_added_to_the_sdk_middleware(monkeypatch):
    """A server with a middleware list gets the binding, and the server's spans with
    MCP_OTEL=on; the client counts its requests in the metrics given."""
    monkeypatch.setattr(spans, "problems", lambda config: [])
    marker = object()
    monkeypatch.setattr(spans, "server_spans", lambda mode, transport: marker)
    observed = []
    metrics = SimpleNamespace(
        atlas_request=lambda outcome, seconds: observed.append(outcome),
        failed_over=lambda: observed.append("failover"),
        account_held=SimpleNamespace(set=lambda value: observed.append(value)),
    )
    gate = CallGate(4)
    mcp, _ = _build(core_config(otel="on"), mcp_factory=_real, metrics=metrics, gate=gate)
    assert mcp.middleware[-1] is marker and callable(mcp.middleware[-2])
    anyio.run(mcp.call_tool, "get_server_info", {})
    assert observed == ["ok"]
    plain, _ = _build(mcp_factory=_real)
    assert marker not in plain.middleware


def test_the_module_keeps_the_binding_without_metrics():
    """bind_mcp_client is request_binding() without metrics."""
    assert callable(server_module.bind_mcp_client)
