"""Audit join: one line per tool call, keyed by request id, never the raw token.

The operator question is "what did this request do, and for whom?". The answer
is a record carrying the request id the edge assigned, the tool, the caller's
subject and the outcome. The bearer itself is never in it: a leaked audit log must not become
a leaked credential.
"""

from __future__ import annotations

import json
import logging

import pytest

from akko_mcp_atlas.atlas.errors import AtlasError
from akko_mcp_atlas.audit import (
    AuditEvent,
    CallTimeout,
    InMemoryAudit,
    LoggingAudit,
    ToolCall,
    bind_call,
    bounded_line,
    current_call,
    error_code,
    mcp_client_label,
    note,
    query_digest,
    reset_call,
    time_allowed,
)
from akko_mcp_atlas.auth import Principal


def _event(**over) -> AuditEvent:
    base = dict(
        request_id="req-1",
        tool="get_entity",
        subject="alice_admin",
        ok=True,
        error="",
    )
    base.update(over)
    return AuditEvent(**base)


def test_event_is_frozen_and_serialisable():
    e = _event(ts="2026-11-28T09:15:02.481Z")
    doc = e.as_dict()
    assert doc == {
        "ts": "2026-11-28T09:15:02.481Z",
        "event": "tool_call",
        "request_id": "req-1",
        "tool": "get_entity",
        "subject": "alice_admin",
        "client_id": "",
        "mcp_client": "",
        "client_ip": "",
        "identity_mode": "",
        "atlas_user": "",
        "ok": True,
        "error": "",
        "duration_ms": 0,
        "protocol_version": "",
        "rpc_id": "",
        "mcp_session": "",
        "trace_id": "",
        "parent_span_id": "",
        "trace_origin": "",
        "token_id": "",
        "query_sha256": "",
        "entities": [],
        "rows": None,
        "truncated": False,
    }
    with pytest.raises(AttributeError):
        e.ok = False  # type: ignore[misc]


def test_event_has_no_field_that_could_hold_a_token():
    """The record's shape forbids the bearer: there is no place to put it."""
    names = set(AuditEvent.__dataclass_fields__)
    assert not {"token", "bearer", "authorization", "jwt"} & names


def test_in_memory_audit_keeps_events_in_order():
    a = InMemoryAudit()
    a.record(_event(tool="list_glossaries"))
    a.record(_event(tool="get_entity", ok=False, error="denied"))
    assert [e.tool for e in a.events] == ["list_glossaries", "get_entity"]
    assert a.events[1].ok is False and a.events[1].error == "denied"


def test_logging_audit_emits_one_json_line(caplog):
    a = LoggingAudit(logging.getLogger("audit-test"))
    with caplog.at_level(logging.INFO, logger="audit-test"):
        a.record(_event())
    lines = [r.getMessage() for r in caplog.records]
    assert len(lines) == 1
    doc = json.loads(lines[0])
    assert doc["request_id"] == "req-1" and doc["subject"] == "alice_admin"


# ---- what the call did: query digest, entities, rows


def test_the_query_is_recorded_as_its_sha256_never_as_text():
    """A search text or a DSL query may carry literals (an email, a name): the record keeps
    its digest."""
    assert (
        query_digest("SELECT 1")
        == "e004ebd5b5532a4b85984a62f8ad48a81aa3460c1ca07701f386135d72cdecf5"
    )
    for name in ("sql", "query"):
        assert name not in set(AuditEvent.__dataclass_fields__)
        assert name not in set(ToolCall.__dataclass_fields__)
    assert "query_sha256" in set(ToolCall.__dataclass_fields__)


def test_note_fills_the_current_call_and_is_a_no_op_outside_one():
    note(query="hive_table", entities=["g1"], rows=3)  # no call bound: nothing, no error
    assert current_call() is None
    call, token = bind_call("search_dsl")
    try:
        assert current_call() is call and call.tool == "search_dsl"
        note(query='hive_table where name = "a"', entities=["g1", "g1"], rows=2, truncated=True)
        note(entities=["g2"], rows=5, truncated_reason="limit", atlas_user="alice")
        note(atlas_user="")  # an empty user leaves the one noted
    finally:
        reset_call(token)
    assert current_call() is None
    assert call.query_sha256 == query_digest('hive_table where name = "a"')
    assert call.entities == ["g1", "g2"], "entities are kept once, in order"
    assert call.rows == 5 and call.truncated is True and call.truncated_reason == "limit"
    assert call.atlas_user == "alice"
    note(truncated=False)  # outside the call again: the finished record is untouched
    assert call.truncated is True


def test_a_call_that_notes_nothing_leaves_the_defaults():
    call, token = bind_call("list_glossaries")
    reset_call(token)
    assert (
        call.query_sha256,
        call.entities,
        call.rows,
        call.truncated,
        call.truncated_reason,
        call.atlas_user,
        call.error,
    ) == ("", [], None, False, "", "", "")
    assert call.time_left() is None, "no budget, no deadline"


# ---- what the audit keeps of an error: a code, never a message


def test_the_code_of_an_atlas_error_is_its_code_never_its_message():
    exc = AtlasError(
        "Given instance guid 'FR7630006000011234567890189' is invalid", "ATLAS-404-00-005"
    )
    assert error_code(exc) == "ATLAS-404-00-005"
    assert error_code(AtlasError("Atlas answered 502")) == "AtlasError", "no code: its class"


def test_the_code_of_any_other_error_is_its_class():
    assert error_code(TimeoutError("the query exceeded 5 s")) == "TimeoutError"
    assert error_code(ValueError("Invalid catalog name: 'x;y'")) == "ValueError"


def test_a_tool_notes_the_code_of_its_failure():
    call, token = bind_call("get_entity")
    try:
        note(error="ATLAS-403-00-001")
    finally:
        reset_call(token)
    assert call.error == "ATLAS-403-00-001"


# ---- a call has a time budget: past it, no query starts, and the call knows it expired


def test_a_call_with_a_budget_has_a_deadline_and_knows_when_it_expired(monkeypatch):
    import akko_mcp_atlas.audit as audit

    now = [100.0]
    monkeypatch.setattr(audit.time, "monotonic", lambda: now[0])
    call, token = bind_call("a_tool", budget_seconds=30)
    reset_call(token)
    assert call.time_left() == 30 and call.expired is False
    now[0] += 31
    assert call.time_left() == -1
    exc = call.timed_out()
    assert isinstance(exc, CallTimeout) and isinstance(exc, TimeoutError)
    assert str(exc) == "the tool call exceeded its time budget of 30 s"
    assert call.expired is True
    with pytest.raises(CallTimeout):
        raise exc


def test_a_wait_within_a_call_gets_what_is_left_of_its_budget_when_that_is_less(monkeypatch):
    """What a plugin's own request to its backend may wait: its own timeout, or less."""
    import akko_mcp_atlas.audit as audit

    now = [100.0]
    monkeypatch.setattr(audit.time, "monotonic", lambda: now[0])
    assert time_allowed(300) == 300, "outside a call, the wait's own timeout"
    _, token = bind_call("ask_data")
    try:
        assert time_allowed(300) == 300, "a call without a budget sets no deadline"
    finally:
        reset_call(token)
    call, token = bind_call("ask_data", budget_seconds=120)
    try:
        assert time_allowed(300) == 120 and time_allowed(30) == 30
        assert time_allowed(0) == 120, "a wait with no limit of its own gets the call's"
        now[0] += 119.5
        assert time_allowed(300) == 0.5
        now[0] += 1
        with pytest.raises(CallTimeout):
            time_allowed(300)
    finally:
        reset_call(token)
    assert call.expired is True, "past the deadline, nothing waits and the call knows it"


def test_a_call_with_no_time_left_is_over(monkeypatch):
    """A wait bounded by what is left of the budget ends at the deadline itself: the call has
    spent its budget then, not a moment later."""
    import akko_mcp_atlas.audit as audit

    now = [100.0]
    monkeypatch.setattr(audit.time, "monotonic", lambda: now[0])
    call, token = bind_call("ask_data", budget_seconds=10)
    reset_call(token)
    assert call.over() is False
    now[0] += 10
    assert call.over() is True and call.expired is False
    free, token = bind_call("ask_data")
    reset_call(token)
    now[0] += 1000
    assert free.over() is False, "no budget, never over"


def test_an_extensions_fields_follow_the_cores_on_the_line():
    """An extension adds its fields to the line (``extra``); the call and the principal
    it reads them from are never written as such."""
    a = LoggingAudit(logging.getLogger("audit-full"))
    e = _event(duration_ms=12, extra={"agent": 3}, call=ToolCall(tool="t"), principal=object())
    records = []

    class _H(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    log = logging.getLogger("audit-full")
    log.addHandler(_H())
    log.setLevel(logging.INFO)
    a.record(e)
    doc = json.loads(records[-1])
    assert doc["duration_ms"] == 12 and doc["agent"] == 3
    assert "call" not in doc and "principal" not in doc and "extra" not in doc


# ---- names kept within a bound, each once, at a constant cost


def test_the_names_of_a_call_are_bounded_and_say_how_many_were_left():
    call, token = bind_call("get_lineage", max_names=3)
    try:
        note(entities=["a", "b", "c", "d", "e", "a"])
        note(entities=["d", "f"])
    finally:
        reset_call(token)
    assert call.entities == ["a", "b", "c"] and call.entities_cut == 3, "d, e and f, once each"


def test_a_call_within_its_bound_cuts_nothing():
    call, token = bind_call("describe_catalog_table")
    try:
        note(entities=["a.b.c"])
    finally:
        reset_call(token)
    assert (call.max_names, call.entities_cut) == (200, 0)


def test_many_names_cost_a_constant_time_each():
    """Fifty thousand distinct names: the list keeps its bound, and keeping them once each
    does not scan the list for every name."""
    import time

    call, token = bind_call("search_entities")
    started = time.monotonic()
    try:
        note(entities=[f"c{i}.s.t" for i in range(50000)])
        note(entities=[f"c{i}.s.t" for i in range(50000)])
    finally:
        reset_call(token)
    assert len(call.entities) == 200 and call.entities_cut == 49800
    assert time.monotonic() - started < 2


# The line LoggingAudit wrote at 4af0a1b for this call, recorded by running that version.
LINE_0_8_DEV = (
    '{"request_id":"edge-42","tool":"describe_schema","subject":"alice","ok":true,'
    '"error":"","duration_ms":84}'
)
# The same call's line in 0.8.7: the fields of 0.8 keep their names and values; the new ones
# come in addition, and a cut list of names still leaves no trace in the core's line.
LINE_0_8_7 = (
    '{"ts":"2026-11-28T09:15:02.481Z","event":"tool_call","request_id":"edge-42",'
    '"tool":"describe_schema","subject":"alice","client_id":"","mcp_client":"","client_ip":"",'
    '"identity_mode":"","atlas_user":"","ok":true,"error":"","duration_ms":84}'
)


def test_the_fields_of_0_8_7_open_the_line_byte_for_byte_and_a_cut_is_said(caplog):
    """A reader of 0.8.7 reads the same fields, in the same order, with the same bytes; the
    fields of 0.10.0 come after them, and since the line carries the tables, it says how many
    it left."""
    call, token = bind_call("describe_schema", max_names=1)
    try:
        note(entities=["demo.sales.a", "demo.sales.b"], rows=2)
    finally:
        reset_call(token)
    with caplog.at_level(logging.INFO, logger="audit-bytes"):
        LoggingAudit(logging.getLogger("audit-bytes")).record(
            AuditEvent(
                request_id="edge-42",
                tool="describe_schema",
                subject="alice",
                ok=True,
                duration_ms=84,
                call=call,
                ts="2026-11-28T09:15:02.481Z",
                **AuditEvent.of_call(call, None),
            )
        )
    [message] = [r.getMessage() for r in caplog.records]
    assert message.startswith(LINE_0_8_7[:-1] + ",")
    line = json.loads(message)
    assert json.loads(LINE_0_8_DEV).items() <= line.items(), "a reader of 0.8 reads the same"
    assert json.loads(LINE_0_8_7).items() <= line.items(), "a reader of 0.8.7 reads the same"
    assert (line["entities"], line["entities_cut"], line["rows"]) == (["demo.sales.a"], 1, 2)


def test_the_new_fields_of_the_record_come_after_those_of_0_7():
    """A plugin that builds a record by position keeps its budget where it was; the set of
    names seen is not an argument."""
    from dataclasses import fields

    names = [f.name for f in fields(ToolCall)]
    assert names[: names.index("expired") + 1] == [
        "tool",
        "query_sha256",
        "entities",
        "rows",
        "truncated",
        "error",
        "budget_seconds",
        "deadline",
        "expired",
    ]
    assert not [f for f in fields(ToolCall) if f.name == "_seen" and f.init]


# ---- what the client declares, bounded; what a line holds when it says more


@pytest.mark.parametrize(
    "name, version, label",
    [
        ("claude-code", "2.1.0", "claude-code/2.1.0"),
        ("claude-code", None, "claude-code"),
        ("claude-code", "", "claude-code"),
        ("", "1.0", ""),
        (None, "1.0", ""),
        ("é-client\n", "v\x00" + "9" * 40, "?-client?/v?" + "9" * 30),
        ("x" * 100, "1", "x" * 64 + "/1"),
    ],
)
def test_the_mcp_client_is_kept_as_printable_text_within_its_bounds(name, version, label):
    assert mcp_client_label(name, version) == label


def test_a_line_without_the_record_of_a_call_names_only_the_token():
    assert AuditEvent.of_call(None, None) == {"token_id": ""}
    principal = Principal(subject="alice", token_id="jti-1")
    assert AuditEvent.of_call(None, principal) == {"token_id": "jti-1"}


def test_a_line_says_why_its_answer_was_cut_only_when_it_was():
    line = _event(truncated=True, truncated_reason="bytes").as_dict()
    assert (line["truncated"], line["truncated_reason"]) == (True, "bytes")
    assert list(line)[-1] == "truncated_reason"
    assert "truncated_reason" not in _event().as_dict()


def test_a_line_long_without_a_name_to_drop_is_written_whole_and_says_so():
    line = _event(extra={"note": "x" * 5000}).as_dict()
    kept = bounded_line(line, 2000)
    assert kept["note"] == "x" * 5000 and kept["entities"] == [] and kept["line_cut"] is True
    assert "entities_cut" not in kept


def test_the_published_schema_declares_every_field_of_a_line() -> None:
    """docs/audit-schema-v2.json is the contract SIEM parsers read: each field a line may
    carry is declared there, and `server` is required with this server's name."""
    from pathlib import Path

    from akko_mcp_atlas.audit import CORE_FIELDS, SERVER

    schema = json.loads(
        (Path(__file__).resolve().parents[1] / "docs" / "audit-schema-v2.json").read_text()
    )
    assert set(CORE_FIELDS) <= set(schema["properties"])
    assert "server" in schema["required"]
    assert schema["properties"]["server"] == {"const": SERVER}
