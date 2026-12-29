"""Every error a tool answers is an MCP tool error (``isError: true``), as the specification of
MCP asks: a tool execution error is reported in the tool's result with ``isError: true``. The
text is the JSON the tools always answered, ``{"error", "kind", …}``; the flag is the only
change. One path makes the error (`akko_mcp_atlas.errors.tool_error`), for the built-in tools,
the tools a plugin adds and the gate's refusals alike."""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any

import anyio
import pydantic_core
import pytest
import uvicorn
from mcp import Client
from mcp.types import CallToolResult

from akko_mcp_atlas.app import build_asgi_app
from akko_mcp_atlas.audit import InMemoryAudit, LoggingAudit
from akko_mcp_atlas.errors import tool_error
from akko_mcp_atlas.execution import Refusal
from akko_mcp_atlas.metrics import Metrics
from akko_mcp_atlas.server import build_server
from akko_mcp_atlas.tooling import audited
from tests.atlas_double import FakeAtlas, error
from tests.tool_doubles import core_config, settings

ERROR = {"error": "no such thing", "kind": "invalid_argument"}
# The revisions of a client: 2025-11-25 (declares itself once) and 2026-07-28 (in each request).
LEGACY, MODERN = "legacy", "2026-07-28"


def _served(calls, registrars=(), atlas=None, audit=None, metrics=None):
    """``calls`` made by a real MCP client, which checks each answer against the tool's
    output schema, to a real server in memory."""
    server, _ = build_server(
        core_config(),
        settings=settings(),
        transport=atlas if atlas is not None else FakeAtlas(),
        audit=audit,
        metrics=metrics,
        extra_tool_registrars=registrars,
    )
    answers = []

    async def run():
        async with Client(server) as client:
            for name, arguments in calls:
                answers.append(await client.call_tool(name, arguments))

    anyio.run(run)
    return answers


def _error(answer) -> dict:
    assert isinstance(answer, CallToolResult) and answer.is_error is True
    assert answer.structured_content is None, "an error is text only"
    (block,) = answer.content
    return json.loads(block.text)


def test_one_path_makes_every_tool_error():
    out = tool_error('{"error":"x","kind":"other"}')
    assert out.is_error is True and out.structured_content is None
    assert out.content[0].text == '{"error":"x","kind":"other"}'
    refusal = Refusal("busy", "full", "later").result()
    assert refusal.is_error and json.loads(refusal.content[0].text)["kind"] == "busy"


def test_an_error_as_a_dict_keeps_the_text_the_sdk_gave_it():
    out = tool_error(ERROR)
    assert out.content[0].text == pydantic_core.to_json(ERROR, indent=2).decode()


def test_a_built_in_tool_error_is_a_tool_error_with_the_same_json():
    bad, missing = _served(
        [
            ("get_entity", {"guid": "not a guid!"}),
            ("get_entity", {"guid": "0000"}),
        ]
    )
    assert _error(bad)["kind"] == "invalid_argument"
    assert _error(missing)["kind"] == "not_found"


def test_atlas_refusing_the_caller_is_a_tool_error_and_its_line_and_metric_say_error():
    atlas = FakeAtlas({"/admin/version": error(403, "ATLAS-403-00-001", "refused")})
    metrics = Metrics()
    metrics.known_tools(["get_server_info"])
    log = logging.getLogger("tool-errors-test")
    log.propagate = False
    sink = InMemoryAudit()

    class _Both:
        def record(self, event):
            sink.record(event)
            LoggingAudit(log, metrics=metrics).record(event)

    (answer,) = _served([("get_server_info", {})], atlas=atlas, audit=_Both(), metrics=metrics)
    assert _error(answer)["kind"] == "permission"
    (line,) = [event.as_dict() for event in sink.events]
    assert line["event"] == "tool_call" and line["ok"] is False
    assert line["error"] == "ATLAS-403-00-001"
    calls = "mcp_atlas_tool_calls_total"
    assert (
        metrics.registry.get_sample_value(calls, {"tool": "get_server_info", "outcome": "error"})
        == 1
    )
    assert not metrics.registry.get_sample_value(
        calls, {"tool": "get_server_info", "outcome": "refused"}
    )


def test_an_answer_is_unchanged():
    (answer,) = _served([("get_server_info", {})])
    assert answer.is_error is False and "error" not in json.loads(answer.content[0].text)


def _plugin(mcp, client):
    """A plugin's tools with the SDK's default structured output, so an output schema."""

    @mcp.tool()
    def text_error() -> str:
        return json.dumps(ERROR)

    @mcp.tool()
    def dict_error() -> dict[str, Any]:
        return dict(ERROR)

    @mcp.tool()
    def dict_answer() -> dict[str, int]:
        return {"rows": 1}

    @mcp.tool()
    def own_result() -> CallToolResult:
        return CallToolResult(content=[], is_error=False)


def test_a_plugins_error_with_an_output_schema_is_a_tool_error_without_structured_content():
    server, _ = build_server(
        core_config(), settings=settings(), transport=FakeAtlas(), extra_tool_registrars=[_plugin]
    )
    schemas = {t.name: t.output_schema for t in anyio.run(server.list_tools)}
    assert schemas["text_error"] and schemas["dict_error"], "the case of an output schema"
    text, as_dict, answer, own = _served(
        [("text_error", {}), ("dict_error", {}), ("dict_answer", {}), ("own_result", {})],
        registrars=[_plugin],
    )
    assert _error(text) == ERROR
    assert _error(as_dict) == ERROR
    assert as_dict.content[0].text == pydantic_core.to_json(ERROR, indent=2).decode()
    assert answer.is_error is False and answer.structured_content == {"rows": 1}
    assert own.is_error is False and own.content == []


def test_a_call_past_its_budget_is_a_tool_error():
    tool = audited(None, lambda: time.sleep(0.3) or "{}", budget_seconds=0.05)
    out = anyio.run(tool)
    assert isinstance(out, CallToolResult) and out.is_error is True
    assert json.loads(out.content[0].text)["kind"] == "time_budget"


# ---- what a refusal's line names over streamable HTTP without a session (the default)


def _free_port() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.parametrize("mode", [LEGACY, MODERN])
def test_without_a_session_a_refusal_names_no_session_and_a_legacy_client_no_mcp_client(mode):
    """Over streamable HTTP without a session (``MCP_STATELESS_HTTP=true``, the default),
    the ``refused`` line of a call the gate refuses has an empty ``mcp_session``; its
    ``mcp_client`` is empty for a client of the 2025-11-25 revision, which declares itself
    in the initialization only, and kept for one of the 2026-07-28 revision, which declares
    itself in every request. The line of the call that ran says the same."""
    from mcp.client.client import Client as ModeClient
    from mcp.client.streamable_http import streamable_http_client

    port = _free_port()
    cfg = core_config(
        mcp_port=port,
        health_port=port + 1,
        rate_limit_caller_burst=1,
        rate_limit_caller_per_minute=1,  # no slow machine earns a second call meanwhile
    )
    assert cfg.stateless_http, "the default"
    sink = InMemoryAudit()
    mcp, _ = build_server(cfg, settings=settings(), transport=FakeAtlas(), audit=sink)
    app = build_asgi_app(cfg, mcp, auth_provider=None, audit=sink)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)

    async def two_calls():
        transport = streamable_http_client(f"http://127.0.0.1:{port}/mcp")
        async with ModeClient(transport, mode=mode) as client:
            return [await client.call_tool("get_server_info", {}) for _ in range(2)]

    try:
        ran, refused = anyio.run(two_calls)
    finally:
        server.should_exit = True
    assert ran.is_error is False and _error(refused)["kind"] == "rate_limited"
    call, refusal = [e.as_dict() for e in sink.events if e.as_dict().get("tool")]
    assert (call["event"], refusal["event"]) == ("tool_call", "refused")
    for line in (call, refusal):
        assert line["mcp_session"] == ""
        assert bool(line["mcp_client"]) is (mode == MODERN)
