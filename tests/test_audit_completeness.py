"""Every tool call leaves exactly one audit line, whether a tool of this server ran or not.

* a ``tools/call`` the SDK answers without running a tool (a name the server does not serve,
  arguments the tool's input schema refuses) leaves a ``refused`` line, ``unknown_tool`` or
  ``invalid_arguments``, with the request as a call's line names it;
* a call that ran, or that the server's limits refused, leaves its own line and no other;
* a refused tool call names its JSON-RPC id, session, MCP client and trace, so that it joins
  the client's trace like a call that ran; the line that counts refusals names none of them;
* every Atlas request carries the request id of the call's line (``X-Request-Id``);
* every kind of line the server writes validates against ``docs/audit-schema-v2.json``.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import anyio
import jsonschema
import pytest
from mcp import Client

from akko_mcp_atlas.audit import (
    REFUSED,
    TOOL_NAME_CHARS,
    TOOL_REFUSAL_FIELDS,
    AuditEvent,
    InMemoryAudit,
    LoggingAudit,
    RefusalEvent,
    tool_label,
)
from akko_mcp_atlas.auth import Principal
from akko_mcp_atlas.identity import reset_current_principal, set_current_principal
from akko_mcp_atlas.metrics import Metrics
from akko_mcp_atlas.server import RequestBinding, build_server
from akko_mcp_atlas.tooling import CANCELLED, INVALID_ARGUMENTS, UNKNOWN_TOOL
from tests.atlas_double import TABLE_GUID, FakeAtlas, table_entity
from tests.tool_doubles import core_config, settings

TRACE_ID, SPAN_ID = "4bf92f3577b34da6a3ce929d0e0e4736", "00f067aa0ba902b7"
TRACEPARENT = f"00-{TRACE_ID}-{SPAN_ID}-01"
SCHEMA = json.loads(
    (Path(__file__).resolve().parents[1] / "docs" / "audit-schema-v2.json").read_text()
)


def _server(audit, metrics=None, **config):
    fake = FakeAtlas({f"/v2/entity/guid/{TABLE_GUID}": table_entity()})
    mcp, _ = build_server(
        core_config(**config), settings=settings(), transport=fake, audit=audit, metrics=metrics
    )
    return mcp, fake


def _calls(mcp, *calls):
    """Make ``calls`` (name, arguments) through a real MCP client, in process, each with a
    W3C trace context in its ``_meta``; their answers."""

    async def go():
        async with Client(mcp) as client:
            return [
                await client.call_tool(name, args, meta={"traceparent": TRACEPARENT})
                for name, args in calls
            ]

    return anyio.run(go)


def _value(metrics, name, **labels):
    return metrics.registry.get_sample_value(name, labels) or 0


# ---- a call the SDK answers without running a tool


def test_an_unknown_tool_and_refused_arguments_each_leave_one_refused_line():
    """Without a line, a probe of tool names or of argument shapes leaves no trace."""
    audit, metrics = InMemoryAudit(), Metrics()
    mcp, fake = _server(audit, metrics)
    answers = _calls(
        mcp,
        ("drop_everything", {}),
        ("get_entity", {}),
        ("get_entity", {"guid": 12}),
        ("get_entity", {"guid": TABLE_GUID}),
    )
    assert [a.is_error for a in answers] == [True, True, True, False]
    assert [(type(e).__name__, e.tool, getattr(e, "reason", "")) for e in audit.events] == [
        ("RefusalEvent", "drop_everything", UNKNOWN_TOOL),
        ("RefusalEvent", "get_entity", INVALID_ARGUMENTS),
        ("RefusalEvent", "get_entity", INVALID_ARGUMENTS),
        ("AuditEvent", "get_entity", ""),
    ]
    assert len(fake.requests) == 1, "nothing refused reached Atlas"
    line = audit.events[0].as_dict()
    assert line["status"] == 0 and line["identity_mode"] == "service"
    assert (line["trace_id"], line["parent_span_id"], line["trace_origin"]) == (
        TRACE_ID,
        SPAN_ID,
        "client",
    )
    assert line["rpc_id"] and line["protocol_version"] and line["mcp_client"]
    assert _value(metrics, "mcp_atlas_request_refusals_total", reason=UNKNOWN_TOOL) == 1
    assert _value(metrics, "mcp_atlas_request_refusals_total", reason=INVALID_ARGUMENTS) == 2


def test_a_call_that_ran_and_a_call_the_limits_refused_each_write_one_line_only():
    """The binding writes nothing for a call that reached its wrapper: never two lines."""
    audit = InMemoryAudit()
    mcp, _ = _server(audit, rate_limit_caller_per_minute=1, rate_limit_caller_burst=1)
    _calls(mcp, ("get_server_info", {}), ("get_server_info", {}))
    assert [(type(e).__name__, getattr(e, "reason", e.tool)) for e in audit.events] == [
        ("AuditEvent", "get_server_info"),
        ("RefusalEvent", "rate_limited"),
    ]
    refused = audit.events[1].as_dict()
    assert refused["trace_id"] == TRACE_ID and refused["rpc_id"]


def test_a_tool_name_the_client_wrote_is_kept_printable_and_bounded():
    assert tool_label("get\nentity\x1b[31m") == "get?entity?[31m"
    assert len(tool_label("x" * 1000)) == TOOL_NAME_CHARS
    assert tool_label(None) == tool_label(42) == ""


def _ctx(params, method="tools/call"):
    return SimpleNamespace(
        method=method, params=params, session=None, protocol_version="", request_id=7, meta=None
    )


def test_a_call_cancelled_before_its_tool_ran_says_cancelled():
    audit = InMemoryAudit()
    binding = RequestBinding(audit=audit, identity_mode="jwt")
    binding.tools = frozenset({"get_entity"})

    async def cancelled(_ctx):
        raise asyncio.CancelledError

    async def go():
        with pytest.raises(asyncio.CancelledError):
            await binding(_ctx({"name": "get_entity"}), cancelled)

    asyncio.run(go())
    (event,) = audit.events
    assert (event.reason, event.tool, event.identity_mode, event.rpc_id) == (
        CANCELLED,
        "get_entity",
        "jwt",
        "7",
    )


def test_params_without_a_name_and_other_methods():
    """A malformed call is an unknown tool, with no name; any other method writes nothing,
    nor does a binding without an audit."""
    audit = InMemoryAudit()
    binding = RequestBinding(audit=audit)

    async def answered(_ctx):
        return {}

    async def go():
        await binding(_ctx(None), answered)
        await binding(_ctx({"name": "x"}, method="tools/list"), answered)
        await RequestBinding()(_ctx({"name": "x"}), answered)

    asyncio.run(go())
    assert [(e.reason, e.tool) for e in audit.events] == [(UNKNOWN_TOOL, "")]
    assert "rpc_id" not in audit.events[0].as_dict(), "a line without a tool names no request"


def test_an_audit_that_fails_never_changes_the_answer(caplog):
    class Broken:
        def record(self, event):
            raise OSError("disk full")

    async def answered(_ctx):
        return {"isError": True}

    binding = RequestBinding(audit=Broken())
    with caplog.at_level(logging.ERROR, logger="akko_mcp_atlas.server"):
        assert asyncio.run(binding(_ctx({"name": "nope"}), answered)) == {"isError": True}
    assert "the audit line of a refused tool call was not written: OSError" in caplog.text


# ---- a refused tool call joins the client's trace; the count of refusals does not


def test_the_line_that_counts_refusals_names_no_request_of_its_own():
    """It stands for many requests: one rpc_id or trace would be a lie."""
    log = logging.getLogger("test.completeness.counted")
    log.handlers[:], log.propagate = [], False
    lines: list[dict] = []
    log.addHandler(_Collect(lines))
    log.setLevel(logging.INFO)
    now = [0.0]
    audit = LoggingAudit(log, refusals_per_minute=1, clock=lambda: now[0])
    for n in range(3):
        audit.record(
            RefusalEvent(
                request_id=f"r{n}",
                reason="busy",
                status=0,
                subject="alice",
                tool="get_entity",
                rpc_id=str(n),
                trace_id=TRACE_ID,
            )
        )
    now[0] = 61.0
    audit.tick()
    first, summary = lines
    assert first["rpc_id"] == "0" and first["trace_id"] == TRACE_ID
    assert summary["repeated"] == 2
    assert not {"tool", *TOOL_REFUSAL_FIELDS} & set(summary)


class _Collect(logging.Handler):
    def __init__(self, lines):
        super().__init__()
        self.lines = lines

    def emit(self, record):
        self.lines.append(json.loads(record.getMessage()))


# ---- Atlas receives the request id of the line


def test_every_atlas_request_carries_the_request_id_of_the_calls_line():
    """A proxy in front of Atlas that logs X-Request-Id joins its log to the audit line."""
    audit = InMemoryAudit()
    mcp, fake = _server(audit)
    _calls(mcp, ("get_entity", {"guid": TABLE_GUID}))
    (event,) = audit.events
    assert event.request_id
    assert [r.headers.get("x-request-id") for r in fake.requests] == [event.request_id]


def test_a_request_outside_a_call_carries_no_request_id():
    from akko_mcp_atlas.atlas.client import AtlasClient
    from akko_mcp_atlas.atlas.identity import Credentials

    fake = FakeAtlas()
    anyio.run(
        lambda: AtlasClient(settings(), transport=fake).get(
            "/admin/status", credentials=Credentials()
        )
    )
    assert "x-request-id" not in fake.requests[0].headers


# ---- the schema


def _stamped(line: dict, seq: int = 1) -> dict:
    return {
        **line,
        "audit_version": 2,
        "instance": "3c9e1f7a2b64",
        "seq": seq,
        "transport": "streamable-http",
        "server": "akko-mcp-atlas",
    }


@pytest.mark.parametrize(
    "line",
    [
        AuditEvent(request_id="r", tool="get_entity", subject="alice", ok=True).as_dict(),
        RefusalEvent(request_id="r", reason="missing_token", status=401).as_dict(),
        RefusalEvent(
            request_id="r", reason="busy", status=0, tool="get_entity", trace_id=TRACE_ID
        ).as_dict(),
        RefusalEvent(request_id="r", reason=UNKNOWN_TOOL, status=0, tool="x").as_dict(),
        {
            "ts": "2026-12-16T09:41:08.547Z",
            "event": REFUSED,
            "request_id": "",
            "reason": "busy",
            "status": 0,
            "client_ip": "",
            "subject": "alice",
            "client_id": "",
            "repeated": 2,
            "since": "2026-12-16T09:40:08.547Z",
            "client_ips": ["198.51.100.7"],
        },
    ],
    ids=["tool_call", "refused_door", "refused_tool", "refused_unknown", "refused_counted"],
)
def test_every_kind_of_line_validates_against_the_published_schema(line):
    jsonschema.validate(_stamped(line), SCHEMA)
    assert set(line) <= set(SCHEMA["properties"]), "every field written is declared"


def test_a_principal_with_a_token_id_names_it_on_a_refused_tool_call():
    """The jti joins a refusal to the identity provider's log of the token."""
    audit = InMemoryAudit()
    mcp, _ = _server(audit)
    token = set_current_principal(Principal(subject="alice", token_id="jti-7"))
    try:
        _calls(mcp, ("nope", {}))
    finally:
        reset_current_principal(token)
    (event,) = audit.events
    assert (event.subject, event.token_id) == ("alice", "jti-7")


def test_the_schema_refuses_a_refused_tool_call_without_its_request():
    line = RefusalEvent(request_id="r", reason="busy", status=0, tool="get_entity").as_dict()
    del line["rpc_id"]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(_stamped(line), SCHEMA)
