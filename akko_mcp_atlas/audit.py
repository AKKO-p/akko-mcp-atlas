"""Audit: one line per tool call, keyed by the request id, never the token.

The edge (a gateway, an ingress listed in ``MCP_TRUSTED_PROXIES``) assigns `X-Request-Id`;
when it does not, or when the peer is no trusted proxy, the middleware generates one and echoes
it. Every tool call then leaves one line:
the request id, the tool, the user subject, the outcome and the duration. The
bearer has no field to live in, and neither has the text of a search or of a DSL
query: a leaked audit log must not become a leaked credential or a leaked question.
``error`` is a code, never a message: a message from Atlas may quote what it holds.
An error is kept as its class, and a tool names its own refusals with
``note(error=...)``.

While it runs, a call keeps a record of what it did (``ToolCall``): the SHA-256 of
the query it sent for the caller (``query_sha256``, a search or a DSL query), the
entities it served (their GUIDs, ``entities``), the items returned and whether they
were cut. A tool, a plugin's included, says so with ``note(...)``. The line writes
that record, with the token id (``jti``): what a call did, never the data it read.

The line is version 2 of the format of the AKKO MCP servers (``audit_version``).
``LoggingAudit`` numbers its lines (``seq``, from 1, every line of the process counted)
under an id drawn when it is made (``instance``): a gap in ``seq`` within one
``instance`` is a line lost between the server and the store. A call's line also says
what the MCP client declared of the request (``protocol_version``, ``rpc_id``, the
JSON-RPC id), and the first 16 hexadecimal digits of the SHA-256 of its MCP session id
(``mcp_session``), never the id. A serialized line never exceeds ``MAX_LINE_BYTES``:
past it, the names of ``entities`` are dropped from the end, counted in
``entities_cut``, and ``line_cut`` says so; a value is never cut in two.

A call's line links to the trace of whoever traced the request, when a valid W3C context
exists, and never makes one up: ``trace_id`` and ``parent_span_id`` come from the
``traceparent`` of the request's ``_meta`` (``trace_origin`` ``client``), else from the HTTP
``traceparent`` header a trusted proxy set (``edge``). Declared, never verified, like
``mcp_client``. ``tracestate`` and ``baggage`` are never read.

A call may have a time budget (``bind_call(tool, budget_seconds)``): past its deadline,
the Atlas client sends no request for it, and the tool layer answers with an error rather
than with what the call had gathered. A plugin that waits on its own backend bounds that
wait with ``time_allowed(timeout)``: its own timeout, or what is left of the call's budget
when that is shorter.

Each line says when it was written (``ts``, UTC, ISO 8601 with milliseconds) and what it
is (``event``): ``tool_call`` for a call, ``refused`` for a request turned away before any
tool ran (``RefusalEvent``, with a stable ``reason`` code, never the token nor a claim of a
token the server could not verify): by the door, by the server's limits, or by the MCP SDK
(a tool it does not serve, arguments its input schema refuses). A call's line also says
who Atlas saw (``atlas_user``), under which identity mode, which application asked for the
token (``client_id``, a verified claim), which MCP client says it is calling
(``mcp_client``, declared by the client at initialization, never verified) and from which
address (``client_ip``). An extension's field never takes the place of one of these.

`AuditSink` is the contract. `LoggingAudit` writes one JSON line per record to
a logger, which is what a container runtime collects. `InMemoryAudit` is for
tests and for a product that wants to read the lines back.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
import secrets
import threading
import time
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping, Optional, Protocol

REQUEST_ID_HEADER = "x-request-id"
# The names a record keeps in each of its lists (``MCP_AUDIT_MAX_NAMES``): past them, it counts
# the others, once each, so that a line is never without a bound.
DEFAULT_AUDIT_MAX_NAMES = 200

# The refusals of one reason and caller written a minute (``MCP_AUDIT_REFUSALS_PER_MINUTE``):
# past them, one line counts the others.
DEFAULT_REFUSALS_PER_MINUTE = 600
REFUSALS_WINDOW_SECONDS = 60.0
# The addresses the line that counts refusals names; the others are counted.
REPEATED_ADDRESSES = 20

# What a line says it is.
TOOL_CALL = "tool_call"
REFUSED = "refused"
SERVER_START = "server_start"
SERVER_STOP = "server_stop"
# The longest name and version of the MCP client a line keeps; the client declares them.
MCP_CLIENT_NAME_CHARS = 64
MCP_CLIENT_VERSION_CHARS = 32
# The longest protocol revision and JSON-RPC id a line keeps; the client declares them too.
PROTOCOL_VERSION_CHARS = 16
RPC_ID_CHARS = 64
# The longest tool name a line keeps, for a call refused before its tool was found.
TOOL_NAME_CHARS = 128
# The version of the line's format, shared with akko-mcp-trino (whose 0.9 lines are version
# 1, implicit): the same SIEM parsers read both servers' lines.
AUDIT_VERSION = 2
# The server every line comes from: a store that keeps the trails of several MCP servers (this
# one and akko-mcp-trino, say) tells them apart by it.
SERVER = "akko-mcp-atlas"
# The most bytes a serialized line may take. Container runtimes split a log line past 16 KiB
# (CRI, Docker's json-file), and a collector that is not told to join them keeps two halves.
MAX_LINE_BYTES = 15000
# The lists a line too long loses first, from the end of each, in this order.
CUT_ORDER = ("entities",)
# The hexadecimal digits of the SHA-256 of an MCP session id that a line keeps.
SESSION_DIGEST_CHARS = 16

_current_request_id: ContextVar[str | None] = ContextVar("mcp_current_request_id", default=None)
_current_client_ip: ContextVar[str] = ContextVar("mcp_current_client_ip", default="")
_current_mcp_client: ContextVar[str] = ContextVar("mcp_current_mcp_client", default="")
# The protocol revision and the JSON-RPC id of the MCP request being handled.
_current_rpc: ContextVar[tuple[str, str]] = ContextVar("mcp_current_rpc", default=("", ""))
_current_mcp_session: ContextVar[str] = ContextVar("mcp_current_mcp_session", default="")
_current_trace: ContextVar[tuple[str, str, str]] = ContextVar(
    "mcp_current_trace", default=("", "", "")
)
_edge_trace: ContextVar[tuple[str, str]] = ContextVar("mcp_edge_trace", default=("", ""))
# Where a call's trace context came from.
TRACE_FROM_CLIENT = "client"
TRACE_FROM_EDGE = "edge"
TRACE_FROM_SERVER = "server"
# A W3C traceparent of version 00: trace id, parent span id, flags; lower-case hexadecimal.
_TRACEPARENT = re.compile(r"00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}")


def utc_now() -> str:
    """Now, in UTC, as ISO 8601 with milliseconds and a ``Z``: the ``ts`` of a line."""
    return utc_iso(time.time())


def utc_iso(seconds: float) -> str:
    """``seconds`` since the epoch, in UTC, as ISO 8601 with milliseconds and a ``Z``."""
    moment = dt.datetime.fromtimestamp(seconds, tz=dt.timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def current_client_ip() -> str:
    """The address of the client of the current request (see ``MCP_TRUSTED_PROXIES``), or
    empty outside an HTTP request."""
    return _current_client_ip.get()


def set_current_client_ip(address: str) -> Token:
    """Bind the client's address to the current request; returns the token for reset."""
    return _current_client_ip.set(address)


def reset_current_client_ip(token: Token) -> None:
    """Clear the address bound by ``set_current_client_ip``."""
    _current_client_ip.reset(token)


def _declared(text: Any, limit: int) -> str:
    """A name the client declares, as a line may keep it: printable ASCII only (any other
    character becomes ``?``), at most ``limit`` characters; anything but text is nothing."""
    if not isinstance(text, str):
        return ""
    kept = "".join(ch if 32 <= ord(ch) < 127 else "?" for ch in text[:limit])
    return kept.strip()


def mcp_client_label(name: Any, version: Any) -> str:
    """``name/version`` of the MCP client, as it declared them at initialization, each
    bounded and kept to printable ASCII; empty when it declared no name."""
    kept = _declared(name, MCP_CLIENT_NAME_CHARS)
    if not kept:
        return ""
    release = _declared(version, MCP_CLIENT_VERSION_CHARS)
    return f"{kept}/{release}" if release else kept


def current_mcp_client() -> str:
    """The MCP client of the current request, as it declared itself, or empty."""
    return _current_mcp_client.get()


def set_current_mcp_client(label: str) -> Token:
    """Bind the declared MCP client to the current request; returns the token for reset."""
    return _current_mcp_client.set(label)


def reset_current_mcp_client(token: Token) -> None:
    """Clear the client bound by ``set_current_mcp_client``."""
    _current_mcp_client.reset(token)


def tool_label(name: Any) -> str:
    """A tool name the client asked for, as a line keeps it: printable ASCII only, at most
    ``TOOL_NAME_CHARS`` characters. A name the server does not serve is the client's text."""
    return _declared(name, TOOL_NAME_CHARS)


def rpc_label(value: Any) -> str:
    """A JSON-RPC id as a line keeps it: its text (an id is a string or a number), printable
    ASCII only, at most ``RPC_ID_CHARS`` characters; nothing for no id (a notification)."""
    if value is None or isinstance(value, bool):
        return ""
    return _declared(value if isinstance(value, str) else str(value), RPC_ID_CHARS)


def current_rpc() -> tuple[str, str]:
    """The protocol revision and the JSON-RPC id of the current MCP request, as the client
    declared them and a line keeps them; empty outside one."""
    return _current_rpc.get()


def set_current_rpc(protocol_version: Any, rpc_id: Any) -> Token:
    """Bind the revision and the id of the MCP request being handled; returns the token."""
    return _current_rpc.set(
        (_declared(protocol_version, PROTOCOL_VERSION_CHARS), rpc_label(rpc_id))
    )


def reset_current_rpc(token: Token) -> None:
    """Clear what ``set_current_rpc`` bound."""
    _current_rpc.reset(token)


def session_digest(session_id: str) -> str:
    """What a line keeps of an MCP session id: the first ``SESSION_DIGEST_CHARS`` hexadecimal
    digits of its SHA-256, never the id, which joins a request to a session; nothing for
    none."""
    if not session_id:
        return ""
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:SESSION_DIGEST_CHARS]


def current_mcp_session() -> str:
    """The digest of the MCP session of the current HTTP request (``session_digest``), or
    empty: over stdio, and over streamable HTTP without a session."""
    return _current_mcp_session.get()


def set_current_mcp_session(session_id: str) -> Token:
    """Bind the digest of the request's MCP session id; returns the token for reset."""
    return _current_mcp_session.set(session_digest(session_id))


def reset_current_mcp_session(token: Token) -> None:
    """Clear what ``set_current_mcp_session`` bound."""
    _current_mcp_session.reset(token)


def parse_traceparent(value: Any) -> tuple[str, str] | None:
    """The trace id and the parent span id of a W3C ``traceparent`` of version 00, or None
    for anything else: another version, upper case, an id of zeros, a value not a string."""
    match = _TRACEPARENT.fullmatch(value) if isinstance(value, str) else None
    if match is None or set(match[1]) == {"0"} or set(match[2]) == {"0"}:
        return None
    return match[1], match[2]


def current_trace() -> tuple[str, str, str]:
    """The trace id, parent span id and origin of the call being handled; empty without a
    valid context."""
    return _current_trace.get()


def set_current_trace(trace_id: str, parent_span_id: str, origin: str) -> Token:
    """Bind the trace context of the request being handled; returns the token for reset."""
    return _current_trace.set((trace_id, parent_span_id, origin))


def reset_current_trace(token: Token) -> None:
    """Clear what ``set_current_trace`` bound."""
    _current_trace.reset(token)


def edge_trace() -> tuple[str, str]:
    """The trace id and parent span id of the ``traceparent`` header a trusted proxy set on
    the HTTP request being handled; empty without one."""
    return _edge_trace.get()


def set_edge_trace(ids: tuple[str, str]) -> Token:
    """Bind the trace context a trusted proxy set; returns the token for reset."""
    return _edge_trace.set(ids)


def reset_edge_trace(token: Token) -> None:
    """Clear what ``set_edge_trace`` bound."""
    _edge_trace.reset(token)


def current_request_id() -> str | None:
    """The request id of the current request, or None outside a request."""
    return _current_request_id.get()


def set_current_request_id(request_id: str | None) -> Token:
    """Bind a request id to the current request; returns the token for reset."""
    return _current_request_id.set(request_id)


def reset_current_request_id(token: Token) -> None:
    """Clear the request id bound by ``set_current_request_id``."""
    _current_request_id.reset(token)


def query_digest(sql: str) -> str:
    """SHA-256 of a query's text (a search, a DSL query) as sent to Atlas, in hexadecimal."""
    return hashlib.sha256(sql.encode("utf-8")).hexdigest()


def error_code(exc: BaseException) -> str:
    """What the audit keeps of an error: never its message, which may quote a value read.

    Atlas's error code when the exception carries one (``ATLAS-404-00-005``), else the
    exception's class.
    """
    code = getattr(exc, "atlas_code", None)
    if isinstance(code, str) and code:
        return code
    return type(exc).__name__


class CallTimeout(TimeoutError):
    """A query refused or cancelled because its tool call ran out of its time budget."""


# The fields of the core's lines: an extension's field never takes one of them.
# The fields of the server's start and stop lines (`akko_mcp_atlas.lifecycle`), never of a call.
LIFECYCLE_FIELDS = frozenset(
    {
        "version",
        "build",
        "python",
        "mcp_sdk",
        "atlas_client",
        "auth_required",
        "audit_required",
        "otel",
        "trusted_proxies",
        "extensions",
        "tools",
        "limits",
        "atlas",
        "config_sha256",
        "uptime_s",
        "calls",
        "last_seq",
    }
)
CORE_FIELDS = frozenset(
    {
        "ts",
        "event",
        "request_id",
        "tool",
        "subject",
        "client_id",
        "mcp_client",
        "client_ip",
        "identity_mode",
        "atlas_user",
        "ok",
        "error",
        "duration_ms",
        "reason",
        "status",
        "extra_dropped",
        # Version 2: what the call did, the request as the client declared it, and the
        # numbering of the lines.
        "protocol_version",
        "rpc_id",
        "mcp_session",
        "trace_id",
        "parent_span_id",
        "trace_origin",
        "token_id",
        "query_sha256",
        "entities",
        "entities_cut",
        "rows",
        "truncated",
        "truncated_reason",
        "atlas_requests",
        "audit_version",
        "instance",
        "seq",
        "transport",
        "server",
        "line_cut",
        # The line that counts the refusals not written one by one.
        "repeated",
        "since",
        "client_ips",
        "client_ips_cut",
        *LIFECYCLE_FIELDS,
    }
)


# The fields of a tool call's request that its ``refused`` line carries too, after ``tool``.
TOOL_REFUSAL_FIELDS = (
    "mcp_client",
    "identity_mode",
    "protocol_version",
    "rpc_id",
    "mcp_session",
    "trace_id",
    "parent_span_id",
    "trace_origin",
    "token_id",
)


def merged(line: dict, extra: Mapping[str, Any], reserved: frozenset[str]) -> dict:
    """``line`` with the fields of ``extra`` after it, except those ``reserved``: dropped,
    and counted in ``extra_dropped``."""
    kept = {k: v for k, v in extra.items() if k not in reserved}
    if len(kept) < len(extra):
        kept["extra_dropped"] = len(extra) - len(kept)
    return {**line, **kept}


@dataclass(frozen=True)
class AuditEvent:
    """One tool call: who called which tool, with which outcome, for how long.

    ``subject`` is the verified caller (empty without a verified token), ``client_id``
    the application its token was issued to (a verified claim), ``mcp_client`` what the
    MCP client declared at initialization (never verified), ``client_ip`` the address the
    request came from, ``identity_mode`` how the server reaches Atlas and ``atlas_user`` the
    user Atlas saw for the requests of the call (empty when it sent none).

    The line says what the call did: ``token_id`` (the token's ``jti``, never the token),
    ``query_sha256`` (the last query sent for the caller), ``entities`` (the GUIDs it
    served), ``rows``, ``truncated`` and why (``truncated_reason``); and what the client
    declared of the request: ``protocol_version``,
    ``rpc_id``, and ``mcp_session``, a digest of its session id; and the trace it belongs
    to, when the request carried a valid W3C context: ``trace_id``, ``parent_span_id`` and
    ``trace_origin`` (``client``, ``edge``, or empty). ``AuditEvent.of_call`` fills the
    fields of what the call did from the record of a call.

    ``extra`` holds the fields an extension adds to the line. ``call`` (what the
    call did) and ``principal`` (who it was) are there for an extension to read;
    neither is written as such."""

    request_id: str
    tool: str
    subject: str
    ok: bool
    error: str = ""
    duration_ms: int = 0
    extra: Mapping[str, Any] = field(default_factory=dict)
    call: Optional["ToolCall"] = field(default=None, compare=False, repr=False)
    principal: Any = field(default=None, compare=False, repr=False)
    ts: str = field(default_factory=utc_now)
    client_id: str = ""
    mcp_client: str = ""
    client_ip: str = ""
    identity_mode: str = ""
    atlas_user: str = ""
    protocol_version: str = ""
    rpc_id: str = ""
    mcp_session: str = ""
    trace_id: str = ""
    parent_span_id: str = ""
    trace_origin: str = ""
    token_id: str = ""
    query_sha256: str = ""
    entities: tuple[str, ...] = ()
    entities_cut: int = 0
    rows: Optional[int] = None
    truncated: bool = False
    truncated_reason: str = ""
    atlas_requests: int = 0

    @staticmethod
    def of_call(call: Optional["ToolCall"], principal: Any) -> dict[str, Any]:
        """The fields of a line that say what ``call`` did, and the id of ``principal``'s
        token, as keyword arguments of an ``AuditEvent``: empty without either."""
        fields: dict[str, Any] = {
            "token_id": getattr(principal, "token_id", "") if principal is not None else ""
        }
        if call is not None:
            fields.update(
                query_sha256=call.query_sha256,
                entities=tuple(call.entities),
                entities_cut=call.entities_cut,
                rows=call.rows,
                truncated=call.truncated,
                truncated_reason=call.truncated_reason,
                atlas_requests=call.atlas_requests,
            )
        return fields

    def core_dict(self) -> dict:
        """The core's fields of the line, in order: those of version 1, then those of 2. A
        ``_cut`` count only when a list was cut, ``truncated_reason`` only when an answer
        was."""
        line: dict[str, Any] = {
            "ts": self.ts,
            "event": TOOL_CALL,
            "request_id": self.request_id,
            "tool": self.tool,
            "subject": self.subject,
            "client_id": self.client_id,
            "mcp_client": self.mcp_client,
            "client_ip": self.client_ip,
            "identity_mode": self.identity_mode,
            "atlas_user": self.atlas_user,
            "ok": self.ok,
            "error": self.error,
            "duration_ms": self.duration_ms,
        }
        line.update(
            protocol_version=self.protocol_version,
            rpc_id=self.rpc_id,
            mcp_session=self.mcp_session,
            trace_id=self.trace_id,
            parent_span_id=self.parent_span_id,
            trace_origin=self.trace_origin,
            token_id=self.token_id,
            query_sha256=self.query_sha256,
            entities=list(self.entities),
        )
        if self.entities_cut:
            line["entities_cut"] = self.entities_cut
        line.update(rows=self.rows, truncated=self.truncated)
        if self.truncated_reason:
            line["truncated_reason"] = self.truncated_reason
        if self.atlas_requests:
            line["atlas_requests"] = self.atlas_requests
        return line

    def as_dict(self) -> dict:
        """The line as a plain dict, ready for JSON: the core's fields, then the extra ones,
        none of which may take a core field (dropped, counted in ``extra_dropped``)."""
        return merged(self.core_dict(), self.extra, CORE_FIELDS)


@dataclass(frozen=True)
class RefusalEvent:
    """One request refused before any tool ran: why (``reason``, a stable code), with which
    HTTP status, for which request and from which address. ``subject`` and ``client_id``
    are those of a verified token, empty otherwise: a token the server could not verify
    names nobody, and none of its claims is written.

    A tool call refused before its tool ran (by the server's limits: ``busy``,
    ``rate_limited``...; by the SDK: ``unknown_tool``, ``invalid_arguments``) is answered
    within MCP, not by an HTTP status: its ``status`` is 0, as over stdio, and its line names
    the ``tool`` and the request as a tool call's line does (`TOOL_REFUSAL_FIELDS`), so that a
    refusal joins the client's trace and JSON-RPC id; a refusal at the door names none."""

    request_id: str
    reason: str
    status: int
    client_ip: str = ""
    subject: str = ""
    client_id: str = ""
    ts: str = field(default_factory=utc_now)
    tool: str = ""
    mcp_client: str = ""
    identity_mode: str = ""
    protocol_version: str = ""
    rpc_id: str = ""
    mcp_session: str = ""
    trace_id: str = ""
    parent_span_id: str = ""
    trace_origin: str = ""
    token_id: str = ""

    def as_dict(self) -> dict:
        """The line as a plain dict, ready for JSON; ``tool`` and the request's fields only
        for a refused tool call."""
        line: dict[str, Any] = {
            "ts": self.ts,
            "event": REFUSED,
            "request_id": self.request_id,
            "reason": self.reason,
            "status": self.status,
            "client_ip": self.client_ip,
            "subject": self.subject,
            "client_id": self.client_id,
        }
        if self.tool:
            line["tool"] = self.tool
            line.update((name, getattr(self, name)) for name in TOOL_REFUSAL_FIELDS)
        return line


@dataclass
class ToolCall:
    """What one tool call did, filled by ``note`` while it runs, and until when it may run."""

    tool: str
    query_sha256: str = ""
    entities: list[str] = field(default_factory=list)
    rows: Optional[int] = None
    truncated: bool = False
    error: str = ""  # the code of the failure the tool names, never a message
    budget_seconds: float = 0.0  # 0: no deadline
    deadline: float = 0.0  # on the time.monotonic() clock, when there is a budget
    expired: bool = False
    # The names each list keeps at most, and how many more were noted, once each.
    max_names: int = DEFAULT_AUDIT_MAX_NAMES
    entities_cut: int = 0
    # The user Atlas saw for the requests of the call.
    atlas_user: str = ""
    # Why an answer was cut, when it was: "limit" (a bound of the tool) or "bytes" (its size).
    truncated_reason: str = ""
    # The requests sent to Atlas for the call, redirects and every address tried included.
    atlas_requests: int = 0
    # What cancels the Atlas requests of the call (a `cancellation.Cancellation`), given by the
    # gate that runs it (`execution.CallGate`); None for a call run outside one.
    cancellation: Any = field(default=None, repr=False, compare=False)
    # Every name noted, by list: kept or counted once each, at a constant cost.
    _seen: dict[str, set[str]] = field(default_factory=dict, init=False, repr=False, compare=False)
    # The reads of search_columns note their queries from several threads at once.
    _lock: threading.Lock = field(
        default_factory=threading.Lock, init=False, repr=False, compare=False
    )

    def time_left(self) -> Optional[float]:
        """Seconds left before the deadline (negative once past it); None without a budget."""
        return self.deadline - time.monotonic() if self.budget_seconds > 0 else None

    def timed_out(self) -> CallTimeout:
        """Mark the call expired and return the error that says so."""
        self.expired = True
        return CallTimeout(f"the tool call exceeded its time budget of {self.budget_seconds:g} s")

    def over(self) -> bool:
        """Whether the call ran out of its budget: stopped for it, or no time left."""
        left = self.time_left()
        return self.expired or (left is not None and left <= 0)


_current_call: ContextVar[Optional[ToolCall]] = ContextVar("mcp_current_call", default=None)


def current_call() -> Optional[ToolCall]:
    """The tool call running in this context, or None outside a tool."""
    return _current_call.get()


def bind_call(
    tool: str, budget_seconds: float = 0.0, max_names: int = DEFAULT_AUDIT_MAX_NAMES
) -> tuple[ToolCall, Token]:
    """Start the record of one call of ``tool``, due within ``budget_seconds`` when above 0,
    whose lists keep ``max_names`` names each; returns it and the token for ``reset_call``."""
    call = ToolCall(tool=tool, budget_seconds=max(0.0, budget_seconds), max_names=max_names)
    if call.budget_seconds:
        call.deadline = time.monotonic() + call.budget_seconds
    return call, _current_call.set(call)


def reset_call(token: Token) -> None:
    """End the call bound by ``bind_call``."""
    _current_call.reset(token)


def time_allowed(timeout: float) -> float:
    """Seconds a wait of the current call may last: ``timeout`` (0: no limit of its own), or
    what is left of the call's budget when that is shorter.

    Outside a call, or in a call without a budget, ``timeout`` itself. Past the call's
    deadline nothing may wait: raises the call's ``CallTimeout``, and the call knows it
    expired. The Atlas client bounds each request with it; a plugin bounds its requests to
    its own backend the same way.
    """
    call = _current_call.get()
    left = call.time_left() if call is not None else None
    if call is None or left is None:
        return timeout
    if left <= 0:
        raise call.timed_out()
    return min(timeout, left) if timeout > 0 else left


def _add(call: ToolCall, key: str, names: Iterable[str]) -> None:
    """Add ``names`` to the list ``key`` of ``call``, each once and in order, up to its
    ``max_names``; count the others in ``<key>_cut``, once each too. Safe from several
    threads at once."""
    with call._lock:
        seen = call._seen.setdefault(key, set())
        kept: list[str] = getattr(call, key)
        for name in names:
            if name in seen:
                continue
            seen.add(name)
            if len(kept) < call.max_names:
                kept.append(name)
            else:
                setattr(call, f"{key}_cut", getattr(call, f"{key}_cut") + 1)


def note(
    *,
    query: Optional[str] = None,
    entities: Iterable[str] = (),
    rows: Optional[int] = None,
    truncated: Optional[bool] = None,
    truncated_reason: Optional[str] = None,
    error: Optional[str] = None,
    atlas_user: Optional[str] = None,
) -> None:
    """Add to the current call's record what the tool did; nothing outside a call.

    ``query`` is the query sent for the caller (a search, a DSL query), exactly as sent
    (only its SHA-256 is kept); ``entities`` the GUIDs of the entities the call served (the
    list keeps the call's ``max_names`` names, and counts the others in ``entities_cut``);
    ``rows`` the items returned; ``truncated`` whether they were cut and
    ``truncated_reason`` why (``limit`` or ``bytes``);
    ``error`` the code of the failure the tool returns, never its message;
    ``atlas_user`` the user Atlas saw for the requests of the call.
    """
    call = _current_call.get()
    if call is None:
        return
    if query is not None:
        call.query_sha256 = query_digest(query)
    _add(call, "entities", entities)
    if rows is not None:
        call.rows = rows
    if truncated is not None:
        call.truncated = truncated
    if truncated_reason is not None:
        call.truncated_reason = truncated_reason
    if error is not None:
        call.error = error
    if atlas_user:
        call.atlas_user = atlas_user


class AuditSink(Protocol):
    """The contract an audit destination fulfils: ``record`` one event."""

    def record(self, event: AuditEvent) -> None:  # pragma: no cover - protocol
        """Record one event."""
        ...


class InMemoryAudit:
    """Keeps events in a list; for tests and for products that expose the join."""

    def __init__(self) -> None:
        """Start with no events."""
        self.events: list[AuditEvent] = []

    def record(self, event: AuditEvent) -> None:
        """Append the event."""
        self.events.append(event)


def _dumps(value: Any) -> str:
    """Compact JSON, as a line is written."""
    return json.dumps(value, separators=(",", ":"))


# Room kept below the bound while names are dropped, for the `_cut` counts and `line_cut` that
# the line gains: three counts of up to 32 bytes each and the flag.
_CUT_ROOM = 128


def bounded_line(line: dict, limit: int = MAX_LINE_BYTES) -> dict:
    """``line`` whole when its JSON takes ``limit`` bytes or fewer; else a copy without the
    last names of ``entities``, until it
    fits: each list counts what it lost in its ``_cut`` field, added to what the record had
    already cut, and ``line_cut`` is true. A value is never cut in two; a line whose other
    fields are past the bound alone keeps them, with its lists emptied."""
    size = len(_dumps(line).encode("utf-8"))
    if size <= limit:
        return line
    line = dict(line)
    target = limit - _CUT_ROOM
    for key in CUT_ORDER:
        names = line.get(key)
        if not isinstance(names, list) or not names or size <= target:
            continue
        kept = list(names)
        while kept and size > target:
            size -= len(_dumps(kept.pop()).encode("utf-8")) + (1 if kept else 0)
        line[key] = kept
        line[f"{key}_cut"] = line.get(f"{key}_cut", 0) + len(names) - len(kept)
    line["line_cut"] = True  # last, after any `_cut` count the cut added
    return line


class _Refusals:
    """The refusals of one reason and one verified caller in the current minute: how many were
    written, and what the line that counts the others says of them."""

    def __init__(self, now: float) -> None:
        """A window that starts ``now``."""
        self.until = now + REFUSALS_WINDOW_SECONDS
        self.written = 0
        self.repeated = 0
        self.first: dict = {}
        self.addresses: dict[str, None] = {}  # in the order they came
        self.addresses_cut = 0

    def held(self, line: dict) -> None:
        """Count ``line`` instead of writing it."""
        if not self.repeated:
            self.first = line
        self.repeated += 1
        address = line.get("client_ip", "")
        if not address or address in self.addresses:
            return
        if len(self.addresses) < REPEATED_ADDRESSES:
            self.addresses[address] = None
        else:
            self.addresses_cut += 1

    def summary(self) -> dict:
        """The line that counts the refusals held: the reason, status, caller and tool of the
        first, which ones it stands for (``repeated``, ``since``), and from where."""
        line = {
            **self.first,
            "ts": utc_now(),
            "request_id": "",
            "client_ip": "",
            "repeated": self.repeated,
            "since": self.first["ts"],
            "client_ips": list(self.addresses),
        }
        # They may have asked for several tools, in several requests, sessions and traces.
        for name in ("tool", *TOOL_REFUSAL_FIELDS):
            line.pop(name, None)
        if self.addresses_cut:
            line["client_ips_cut"] = self.addresses_cut
        return line


class LoggingAudit:
    """Writes one JSON line per event to a logger (``mcp.audit`` by default).

    The line is the message; the same fields go with the log record as ``audit``, so that
    the JSON log format (``MCP_LOG_FORMAT=json``, see `akko_mcp_atlas.logs`) writes them as
    the fields of its own line rather than as a string inside it.

    Every line ends with ``audit_version``, ``instance`` (12 hexadecimal digits drawn when the
    sink is made, one per process in the server), ``seq`` (the rank of the line, from 1) and
    ``transport``; the lines are written in the order of their ``seq``. A line past
    ``max_bytes`` is cut (``bounded_line``).

    With ``refusals_per_minute`` above 0, a minute holds at most that many ``refused`` lines of
    one reason and one verified caller (a request without one counts with every other): a
    flood of requests without a token does not push the rest of the trail out of a pod's log.
    The others are counted in one ``refused`` line (``repeated``), written by ``tick`` once the
    minute is over, or by the stop.

    ``start`` writes the ``server_start`` line, ``seq`` 0, and ``stop`` the ``server_stop``
    line, once, whichever path stops the server first (see `akko_mcp_atlas.lifecycle`)."""

    def __init__(
        self,
        logger: logging.Logger | None = None,
        *,
        transport: str = "",
        max_bytes: int = MAX_LINE_BYTES,
        metrics: Any = None,
        refusals_per_minute: int = 0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Use ``logger``, or the ``mcp.audit`` logger; ``transport`` is the server's
        (``MCP_TRANSPORT``); ``metrics`` (`akko_mcp_atlas.metrics.Metrics`), when given,
        counts each line written."""
        self._metrics = metrics
        self._log = logger or logging.getLogger("mcp.audit")
        self.instance = secrets.token_hex(6)
        self.transport = transport
        self._max_bytes = max_bytes
        self._seq = 0
        self._calls = 0
        self._started = time.monotonic()
        self._stopped = False
        self._refusals_per_minute, self._clock = refusals_per_minute, clock
        self._refusals: dict[tuple[str, str], _Refusals] = {}
        # Reentrant: over stdio, SIGTERM writes the server_stop line from a signal handler,
        # which may interrupt the line being written by the same thread.
        self._lock = threading.RLock()

    @property
    def last_seq(self) -> int:
        """The ``seq`` of the last line written, 0 before the first."""
        return self._seq

    def _write(self, line: dict, seq: int) -> None:
        """Stamp ``line`` with the version, the instance, ``seq``, the transport and the
        server, bound it and log it; under the lock."""
        line.update(
            audit_version=AUDIT_VERSION,
            instance=self.instance,
            seq=seq,
            transport=self.transport,
            server=SERVER,
        )
        line = bounded_line(line, self._max_bytes)
        self._log.info(_dumps(line), extra={"audit": line})
        if self._metrics is not None:
            self._metrics.audited(line)

    def record(self, event: Any) -> None:
        """Log the event as one compact JSON line, numbered."""
        line = event.as_dict()
        with self._lock:
            if line.get("event") == REFUSED and self._held(line):
                return
            if line.get("event") == TOOL_CALL:
                self._calls += 1
            self._next(line)

    def _next(self, line: dict) -> None:
        """Write ``line`` under the next number; under the lock."""
        self._seq = seq = self._seq + 1
        self._write(line, seq)

    def _held(self, line: dict) -> bool:
        """Whether a refusal is counted rather than written; under the lock."""
        if self._refusals_per_minute <= 0:
            return False
        now = self._clock()
        key = (line["reason"], line["subject"])
        window = self._refusals.get(key)
        if window is not None and now >= window.until:
            self._close(key)
            window = None
        if window is None:
            window = self._refusals[key] = _Refusals(now)
        if window.written < self._refusals_per_minute:
            window.written += 1
            return False
        window.held(line)
        if self._metrics is not None:
            self._metrics.held(line)
        return True

    def _close(self, key: tuple[str, str]) -> None:
        """End a window: write the line that counts its refusals, when it held any."""
        window = self._refusals.pop(key)
        if window.repeated:
            self._next(window.summary())

    def tick(self) -> None:
        """Write the lines that count the refusals of the minutes now over."""
        now = self._clock()
        with self._lock:
            for key in [k for k, w in self._refusals.items() if now >= w.until]:
                self._close(key)

    def start(self, fields: Mapping[str, Any]) -> None:
        """Write the ``server_start`` line, ``seq`` 0, with ``fields`` (what ran, with which
        settings); the server's uptime counts from now."""
        with self._lock:
            self._started = time.monotonic()
            self._write({"ts": utc_now(), "event": SERVER_START, **fields}, 0)

    def stop(self, reason: str) -> None:
        """Write the ``server_stop`` line: ``reason``, the seconds since ``start``, the tool
        calls answered and the ``seq`` of the last line before it. Once only: a second stop,
        by another path, writes nothing."""
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
            for key in list(self._refusals):
                self._close(key)
            last, self._seq = self._seq, self._seq + 1
            line = {
                "ts": utc_now(),
                "event": SERVER_STOP,
                "reason": reason,
                "uptime_s": round(time.monotonic() - self._started, 3),
                "calls": self._calls,
                "last_seq": last,
            }
            self._write(line, self._seq)
