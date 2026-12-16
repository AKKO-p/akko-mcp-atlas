"""akko_mcp_atlas.metrics: an isolated registry, the requests sent to Atlas counted by
outcome, the tool calls counted from the audit lines, the /metrics route."""

import asyncio

import httpx
import pytest
from prometheus_client import CollectorRegistry
from starlette.testclient import TestClient

from akko_mcp_atlas.atlas.client import AtlasClient, Credentials
from akko_mcp_atlas.atlas.errors import AtlasError
from akko_mcp_atlas.health import build_health_app
from akko_mcp_atlas.metrics import OTHER_TOOL, Metrics, outcome
from tests.atlas_double import TABLE_GUID, FakeAtlas, error
from tests.tool_doubles import settings


def _val(metrics, name, **labels):
    return metrics.registry.get_sample_value(name, labels or None) or 0.0


def _ping(timeout):
    return None


def _get(client, path):
    return asyncio.run(client.get(path, credentials=Credentials()))


def test_render_exposes_metric_names():
    body, ctype = Metrics().render()
    assert b"mcp_atlas_requests_total" in body and b"mcp_atlas_request_duration_seconds" in body
    assert "text/plain" in ctype


def test_two_instances_never_share_a_registry():
    """Each server and each test has its own registry: no metric is registered twice."""
    one, two = Metrics(), Metrics(CollectorRegistry())
    one.atlas_request("ok", 0.1)
    assert _val(one, "mcp_atlas_requests_total", outcome="ok") == 1
    assert _val(two, "mcp_atlas_requests_total", outcome="ok") == 0


def test_a_request_to_atlas_is_counted_with_its_latency():
    m = Metrics()
    client = AtlasClient(settings(), transport=FakeAtlas(), observe=m.atlas_request)
    _get(client, f"/v2/entity/guid/{TABLE_GUID}")
    assert _val(m, "mcp_atlas_requests_total", outcome="ok") == 1
    assert _val(m, "mcp_atlas_request_duration_seconds_count") == 1


@pytest.mark.parametrize(
    ("answer", "counted"),
    [
        (error(404, "ATLAS-404-00-005"), "not_found"),
        (error(400, "ATLAS-400-00-01A"), "bad_request"),
        (error(403, "ATLAS-403-00-001"), "refused"),
        (httpx.Response(503), "unavailable"),
    ],
)
def test_a_failed_request_is_counted_by_its_outcome(answer, counted):
    m = Metrics()
    atlas = FakeAtlas({"/v2/types/typedefs/headers": answer})
    client = AtlasClient(settings(), transport=atlas, observe=m.atlas_request)
    with pytest.raises(AtlasError):
        _get(client, "/v2/types/typedefs/headers")
    assert _val(m, "mcp_atlas_requests_total", outcome=counted) == 1
    assert _val(m, "mcp_atlas_request_duration_seconds_count") == 1


def test_a_client_without_metrics_does_not_instrument():
    out = _get(AtlasClient(settings(), transport=FakeAtlas()), "/admin/version")
    assert out["Name"] == "apache-atlas"


def test_the_tool_calls_are_counted_from_the_audit_lines():
    m = Metrics()
    m.known_tools(["get_entity"])
    m.audited(
        {"event": "tool_call", "tool": "get_entity", "ok": True, "duration_ms": 250, "rows": 3}
    )
    m.audited({"event": "tool_call", "tool": "plugin", "ok": False, "error": "ATLAS-404-00-005"})
    m.audited({"event": "tool_call", "tool": "get_entity", "ok": False, "error": "CallTimeout"})
    m.audited({"event": "tool_call", "tool": "get_entity", "ok": False, "error": "cancelled"})
    m.audited({"event": "refused", "tool": "get_entity", "reason": "busy", "duration_ms": 1})
    m.audited({"event": "refused", "reason": "missing_token"})  # no tool: a line, no call
    m.audited({"event": "server_start"})
    m.audited({"event": "unknown"})  # not an audit event: nothing
    m.audited({"event": "tool_call", "tool": "get_entity", "rows": True, "duration_ms": "x"})
    assert _val(m, "mcp_atlas_tool_calls_total", tool="get_entity", outcome="ok") == 2
    assert _val(m, "mcp_atlas_tool_calls_total", tool=OTHER_TOOL, outcome="error") == 1
    assert _val(m, "mcp_atlas_tool_calls_total", tool="get_entity", outcome="timeout") == 1
    assert _val(m, "mcp_atlas_tool_calls_total", tool="get_entity", outcome="cancelled") == 1
    assert _val(m, "mcp_atlas_tool_calls_total", tool="get_entity", outcome="refused") == 1
    assert _val(m, "mcp_atlas_tool_call_duration_seconds_sum", tool="get_entity") == 0.25
    assert _val(m, "mcp_atlas_tool_call_duration_seconds_count", tool="get_entity") == 1
    assert _val(m, "mcp_atlas_tool_call_rows_sum", tool="get_entity") == 3
    assert _val(m, "mcp_atlas_tool_call_rows_count", tool="get_entity") == 1, "a bool is no rows"
    assert _val(m, "mcp_atlas_audit_lines_total", event="tool_call") == 5
    assert _val(m, "mcp_atlas_audit_lines_total", event="refused") == 2
    assert _val(m, "mcp_atlas_audit_lines_total", event="server_start") == 1


def test_a_refusal_held_without_its_line_still_counts_its_call():
    m = Metrics()
    m.held({"event": "refused", "tool": "get_entity", "reason": "rate_limited"})
    assert _val(m, "mcp_atlas_tool_calls_total", tool=OTHER_TOOL, outcome="refused") == 1
    assert _val(m, "mcp_atlas_audit_lines_total", event="refused") == 0


def test_the_outcome_of_an_audit_line():
    assert outcome({"event": "refused"}) == "refused"
    assert outcome({"event": "tool_call"}) == "ok"
    assert outcome({"event": "tool_call", "ok": False}) == "error"
    assert outcome({"event": "tool_call", "error": "CallTimeout"}) == "timeout"
    assert outcome({"event": "tool_call", "error": "cancelled"}) == "cancelled"


def test_the_build_and_the_reads_of_the_jwks():
    m = Metrics()
    m.built("1.0.0", "service", "stdio")
    labels = {"version": "1.0.0", "identity_mode": "service", "transport": "stdio"}
    assert _val(m, "mcp_atlas_build_info", **labels) == 1
    m.jwks_fetched(True)
    assert _val(m, "mcp_atlas_jwks_up") == 1
    m.jwks_fetched(False)
    assert _val(m, "mcp_atlas_jwks_up") == 0
    assert _val(m, "mcp_atlas_jwks_fetches_total", result="ok") == 1
    assert _val(m, "mcp_atlas_jwks_fetches_total", result="failed") == 1


def test_metrics_route_present_when_metrics_provided():
    m = Metrics(CollectorRegistry())
    m.atlas_request("ok", 0.01)
    r = TestClient(build_health_app(_ping, metrics=m)).get("/metrics")
    assert r.status_code == 200
    assert 'mcp_atlas_requests_total{outcome="ok"} 1.0' in r.text


def test_metrics_route_absent_without_metrics():
    assert TestClient(build_health_app(_ping)).get("/metrics").status_code == 404
