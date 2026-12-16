"""Prometheus metrics, injectable with an isolated registry so they are testable.

Counts the requests sent to Atlas, by outcome, and their latency, and those another
address took over; the tokens for Atlas the jwt mode had; the tool answers cut; the requests refused
before any tool ran (by the door, or by the server's limits on tool calls), the tool calls
in flight and the readiness probes; the tool calls by tool and outcome, their duration and
rows, and the audit's lines and write failures, read from the audit lines themselves
(`Metrics.audited`); exposed on /metrics by the health app.
A label names a source, a status, a cache result, a refusal reason, a readiness code, a tool
known at start, an outcome or an audit event, from a bounded set, never an object, a caller,
an application, an entity or a value. The readiness probe's own requests are not
counted.
A dedicated `CollectorRegistry` avoids global state shared across instances and tests.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

from .audit import REFUSED, SERVER_START, SERVER_STOP, TOOL_CALL, CallTimeout

# The buckets of a tool call's duration: those the OpenTelemetry semantic conventions for MCP
# advise for the server's operations, in seconds.
TOOL_CALL_SECONDS_BUCKETS = (0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 30, 60, 120, 300)
ROW_BUCKETS = (1, 10, 100, 1000, 10000)
# How a tool call ended: answered, failed, out of its time budget, cancelled by its client,
# refused by the server's limits.
OUTCOMES = ("ok", "error", "timeout", "cancelled", "refused")
AUDIT_EVENTS = (TOOL_CALL, REFUSED, SERVER_START, SERVER_STOP)
# The error the audit line of a call cancelled by its client names (tools.CANCELLED).
_CANCELLED = "cancelled"
# The label of a tool the server did not expose at start.
OTHER_TOOL = "other"


def outcome(line: Mapping[str, Any]) -> str:
    """How the call of an audit line ended, one of `OUTCOMES`."""
    if line.get("event") == REFUSED:
        return "refused"
    error = line.get("error") or ""
    if not error and line.get("ok", True):
        return "ok"
    if error == CallTimeout.__name__:
        return "timeout"
    return "cancelled" if error == _CANCELLED else "error"


class Metrics:
    """Counters, latency histograms and gauges on an isolated registry."""

    def __init__(self, registry: CollectorRegistry | None = None) -> None:
        """Create the collectors on ``registry``, or on a fresh one."""
        self.registry = registry or CollectorRegistry()
        self.atlas_requests = Counter(
            "mcp_atlas_requests_total",
            "Requests sent to Atlas for the tools, by outcome (ok, not_found, bad_request, "
            "refused, too_large, unavailable)",
            ["outcome"],
            registry=self.registry,
        )
        self.atlas_failovers = Counter(
            "mcp_atlas_failovers_total",
            "Requests to Atlas another address of ATLAS_URL took over",
            registry=self.registry,
        )
        self.token_exchanges = Counter(
            "mcp_atlas_token_exchanges_total",
            "Tokens for Atlas the jwt mode had, by result (cached, exchanged, refused, failed)",
            ["result"],
            registry=self.registry,
        )
        self.truncations = Counter(
            "mcp_atlas_tool_answers_truncated_total",
            "Tool answers cut, by tool and reason (limit: a bound of the tool; bytes: its size)",
            ["tool", "reason"],
            registry=self.registry,
        )
        self.atlas_duration = Histogram(
            "mcp_atlas_request_duration_seconds",
            "Latency of a request to Atlas, every address tried included",
            registry=self.registry,
        )

        self.jwks_fetches = Counter(
            "mcp_atlas_jwks_fetches_total",
            "Reads of the identity provider's JWKS, by result (ok or failed)",
            ["result"],
            registry=self.registry,
        )
        self.jwks_up = Gauge(
            "mcp_atlas_jwks_up",
            "1 when the last read of the identity provider's JWKS succeeded, 0 when it failed",
            registry=self.registry,
        )
        self.refusals = Counter(
            "mcp_atlas_request_refusals_total",
            "Requests refused before any tool ran, by reason (the audit line's reason: "
            "missing_token, invalid_token, wrong_audience, client_not_allowed, "
            "insufficient_scope, host_not_allowed, payload_too_large, session_invalid...; "
            "request_header_timeout for a connection closed without a complete request; "
            "busy, caller_busy and rate_limited for a tool call the server's limits refused)",
            ["reason"],
            registry=self.registry,
        )
        self.calls_in_flight = Gauge(
            "mcp_atlas_tool_calls_in_flight",
            "Tool calls running in this process (MCP_MAX_CONCURRENT_CALLS at most), threads "
            "still ending after their answer included",
            registry=self.registry,
        )
        self.trace_context_invalid = Counter(
            "mcp_atlas_trace_context_invalid_total",
            "W3C traceparent values ignored because they are not valid (in a request's _meta, "
            "or in the header of a trusted proxy)",
            registry=self.registry,
        )
        self.account_held = Gauge(
            "mcp_atlas_account_held",
            "1 while Atlas refused the server's own account (401) and the server sends nothing "
            "with it, until the hold ends or its secret file changes; 0 otherwise",
            registry=self.registry,
        )
        self.ready_checks = Counter(
            "mcp_atlas_ready_checks_total",
            "Readiness probes (/ready), by result: ready, or the code of the reason",
            ["result"],
            registry=self.registry,
        )

        self.tool_calls = Counter(
            "mcp_atlas_tool_calls_total",
            "Tool calls, by tool (other for a tool not exposed at start) and outcome (ok, error, "
            "timeout, cancelled, refused by the server's limits)",
            ["tool", "outcome"],
            registry=self.registry,
        )
        self.tool_call_duration = Histogram(
            "mcp_atlas_tool_call_duration_seconds",
            "Duration of a tool call, by tool",
            ["tool"],
            buckets=TOOL_CALL_SECONDS_BUCKETS,
            registry=self.registry,
        )
        self.tool_call_rows = Histogram(
            "mcp_atlas_tool_call_rows",
            "Rows a tool call returned, by tool, when it returned rows",
            ["tool"],
            buckets=ROW_BUCKETS,
            registry=self.registry,
        )
        self.audit_lines = Counter(
            "mcp_atlas_audit_lines_total",
            "Audit lines written, by event (tool_call, refused, server_start, server_stop)",
            ["event"],
            registry=self.registry,
        )
        self.audit_write_failures = Counter(
            "mcp_atlas_audit_write_failures_total",
            "Audit lines whose first write to stderr failed (tried again until written)",
            registry=self.registry,
        )
        self.audit_lines_dropped = Counter(
            "mcp_atlas_audit_lines_dropped_total",
            "Audit lines lost because stderr was not read and the queue of lines was full",
            registry=self.registry,
        )
        self.audit_stalled = Gauge(
            "mcp_atlas_audit_stalled",
            "1 while the audit cannot be written to stderr (a write fails or waits), else 0",
            registry=self.registry,
        )
        self.build_info = Gauge(
            "mcp_atlas_build_info",
            "1, labelled with the server's version, identity mode and transport",
            ["version", "identity_mode", "transport"],
            registry=self.registry,
        )
        self._tools: frozenset[str] = frozenset()

    def known_tools(self, names: Iterable[str]) -> None:
        """The tools the server exposes: the only values of the ``tool`` label besides
        ``other``."""
        self._tools = frozenset(names)

    def built(self, version: str, identity_mode: str, transport: str) -> None:
        """Set ``mcp_atlas_build_info`` for this process."""
        self.build_info.labels(
            version=version, identity_mode=identity_mode, transport=transport
        ).set(1)

    def audited(self, line: Mapping[str, Any]) -> None:
        """Count an audit line the server wrote and, for a tool call, a call refused by the
        limits included, its tool, outcome, duration and rows."""
        event = line.get("event")
        if event not in AUDIT_EVENTS:
            return
        self.audit_lines.labels(event=event).inc()
        self._called(line)

    def held(self, line: Mapping[str, Any]) -> None:
        """Count the tool call of a refusal the audit counts without writing its line."""
        self._called(line)

    def _called(self, line: Mapping[str, Any]) -> None:
        event, tool = line.get("event"), line.get("tool")
        if event not in (TOOL_CALL, REFUSED) or not tool:
            return
        label = tool if tool in self._tools else OTHER_TOOL
        self.tool_calls.labels(tool=label, outcome=outcome(line)).inc()
        if event != TOOL_CALL:
            return
        if line.get("truncated") is True:
            reason = line.get("truncated_reason")
            self.truncations.labels(
                tool=label, reason=reason if reason in ("limit", "bytes") else "limit"
            ).inc()
        duration = line.get("duration_ms")
        if isinstance(duration, int):
            self.tool_call_duration.labels(tool=label).observe(duration / 1000)
        rows = line.get("rows")
        if isinstance(rows, int) and not isinstance(rows, bool):
            self.tool_call_rows.labels(tool=label).observe(rows)

    def atlas_request(self, outcome: str, seconds: float) -> None:
        """Count one request sent to Atlas, by ``outcome``, and its latency."""
        self.atlas_requests.labels(outcome=outcome).inc()
        self.atlas_duration.observe(seconds)

    def failed_over(self) -> None:
        """Count one request another address of ``ATLAS_URL`` took over."""
        self.atlas_failovers.inc()

    def token_exchanged(self, result: str) -> None:
        """Count one token for Atlas, by how it was had."""
        self.token_exchanges.labels(result=result).inc()

    def jwks_fetched(self, ok: bool) -> None:
        """Count one read of the JWKS and record whether it succeeded."""
        self.jwks_fetches.labels(result="ok" if ok else "failed").inc()
        self.jwks_up.set(1 if ok else 0)

    def render(self) -> tuple[bytes, str]:
        """Return (Prometheus exposition body, content-type)."""
        return generate_latest(self.registry), CONTENT_TYPE_LATEST
