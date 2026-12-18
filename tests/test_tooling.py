"""The tool layer: one audited call each, run through the gate, bounded in time and size,
registered read-only with the note on untrusted text."""

import asyncio
import json
import time

import pytest
from mcp.types import CallToolResult

from akko_mcp_atlas.audit import (
    AuditEvent,
    InMemoryAudit,
    RefusalEvent,
    bind_call,
    current_request_id,
    note,
    reset_call,
)
from akko_mcp_atlas.execution import CallGate
from akko_mcp_atlas.tooling import (
    CANCELLED,
    UNNAMED_ERROR,
    UNTRUSTED_NOTE,
    Registrar,
    _error_of,
    audited,
    bounded,
    dumps,
    error_answer,
    size,
)
from tests.tool_doubles import FakeMCP, answered, in_request


def test_dumps_is_compact_and_keeps_non_ascii():
    """No space, no escape of accented letters."""
    assert dumps({"a": [1, 2], "é": "ü"}) == '{"a":[1,2],"é":"ü"}'
    assert size({"é": 1}) == len('{"é":1}'.encode())


def test_an_error_answer_explains_the_error_and_notes_its_code():
    """The kind for the agent, the class for the audit; nothing outside a call."""
    call, token = bind_call("t")
    try:
        out = json.loads(error_answer(ValueError("bad")))
    finally:
        reset_call(token)
    assert out == {"error": "bad", "kind": "invalid_argument"}
    assert call.error == "ValueError"
    assert json.loads(error_answer(LookupError()))["kind"] == "other"


def test_the_error_a_tool_returned_is_read_from_text_or_mapping():
    """JSON text or a dict with an error; anything else is no error."""
    assert _error_of('{"error": "x", "kind": "k"}') == "x"
    assert _error_of({"error": 5}) == "5"
    assert _error_of("not json") is None
    assert _error_of('{"rows": []}') is None
    assert _error_of('["error"]') is None
    assert _error_of(None) is None


def test_an_answer_within_its_bound_is_returned_as_it_is():
    """The same object, untouched."""
    answer = {"rows": [1, 2, 3]}
    assert bounded(answer, 1000, ("rows",)) is answer


def test_an_answer_past_its_bound_loses_items_from_its_lists_and_says_so():
    """The first list named is cut from its end until the answer fits, counted in
    <name>_cut, and the call's record says it was cut by its size."""
    answer = {"a": ["x" * 50] * 10, "b": ["y" * 50] * 10}
    call, token = bind_call("t")
    try:
        out = bounded(answer, 400, ("missing", "a", "b"))
    finally:
        reset_call(token)
    assert size(out) <= 400
    assert out["truncated"] is True and out["truncated_reason"] == "bytes"
    assert out["a"] == [] and out["a_cut"] == 10
    assert 0 < out["b_cut"] < 10 and len(out["b"]) == 10 - out["b_cut"]
    assert answer["a"] == ["x" * 50] * 10, "the answer itself is left as it is"
    assert call.truncated and call.truncated_reason == "bytes"


def test_a_cut_adds_to_the_count_of_a_cut_made_before():
    """An earlier <name>_cut (a bound of the tool) is added to."""
    answer = {"a": ["x" * 50] * 10, "a_cut": 5}
    out = bounded(answer, 300, ("a",))
    assert out["a_cut"] == 5 + 10 - len(out["a"])


def test_an_answer_that_still_does_not_fit_has_its_long_texts_cut():
    """With nothing left to cut in its lists, text values past 200 characters are cut to
    200; shorter ones and other values stay."""
    answer = {"text": "t" * 5000, "short": "s", "n": 1, "rows": []}
    out = bounded(answer, 400, ("rows",))
    assert out["text"] == "t" * 200 and out["short"] == "s" and out["n"] == 1
    assert out["truncated"] is True


def _gate(**kw):
    return CallGate(4, **kw)


def run_tool(fn):
    return asyncio.run(fn())


def test_an_audited_tool_answers_and_leaves_one_line():
    """An async tool: its answer, a request id of its own, the record it noted."""
    audit = InMemoryAudit()
    seen = []

    async def tool():
        seen.append(current_request_id())
        note(entities=["g"], rows=1)
        return '{"ok": true}'

    wrapped = audited(audit, tool, identity_mode="service", gate=_gate())
    assert run_tool(wrapped) == '{"ok": true}'
    (event,) = audit.events
    assert isinstance(event, AuditEvent)
    assert event.ok and event.tool == "tool" and event.identity_mode == "service"
    assert event.request_id == seen[0] and len(seen[0]) == 32
    assert event.entities == ("g",) and event.rows == 1 and event.subject == ""


def test_a_sync_tool_runs_too_and_its_line_names_the_caller():
    """A function runs in a thread of the gate; inside a request, its id and caller."""
    audit = InMemoryAudit()

    def tool():
        return "plain"

    wrapped = audited(audit, tool, name="named", gate=_gate())
    assert in_request(lambda: run_tool(wrapped)) == "plain"
    (event,) = audit.events
    assert event.tool == "named" and event.subject == "alice_admin"
    assert event.request_id == "req-1" and event.token_id == "jti-9"


def test_a_tool_that_returns_an_error_is_audited_by_the_code_it_noted():
    """The code noted, else tool_error."""
    audit = InMemoryAudit()

    async def named():
        note(error="ATLAS-404-00-005")
        return {"error": "x"}

    async def unnamed():
        return '{"error": "x"}'

    run_tool(audited(audit, named, gate=_gate()))
    run_tool(audited(audit, unnamed, gate=_gate()))
    assert [(e.ok, e.error) for e in audit.events] == [
        (False, "ATLAS-404-00-005"),
        (False, UNNAMED_ERROR),
    ]


def test_a_tool_that_raises_is_audited_by_its_class_and_raises_again():
    """The exception is recorded by its code, then raised."""
    audit = InMemoryAudit()

    async def boom():
        raise RuntimeError("secret")

    with pytest.raises(RuntimeError):
        run_tool(audited(audit, boom, gate=_gate()))
    assert audit.events[0].error == "RuntimeError" and not audit.events[0].ok


def test_a_cancelled_call_says_cancelled():
    """The client stopped waiting: the line says cancelled."""
    audit = InMemoryAudit()

    async def left():
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        run_tool(audited(audit, left, gate=_gate()))
    assert audit.events[0].error == CANCELLED


def test_a_call_past_its_budget_answers_a_time_budget_error():
    """A tool that answers late, and one that does not answer within the grace: both
    answer time_budget, and nothing they gathered."""
    audit = InMemoryAudit()

    async def slow():
        await asyncio.sleep(0.05)
        return '{"rows": [1]}'

    late = audited(audit, slow, budget_seconds=0.01, gate=_gate(grace_seconds=1.0))
    out = json.loads(answered(run_tool(late)))
    assert out["kind"] == "time_budget" and "nothing it gathered" in out["error"]

    async def stuck():
        await asyncio.sleep(5)

    never = audited(audit, stuck, budget_seconds=0.01, gate=_gate(grace_seconds=0.01))
    started = time.monotonic()
    assert json.loads(answered(run_tool(never)))["kind"] == "time_budget"
    assert time.monotonic() - started < 2
    assert [e.error for e in audit.events] == ["CallTimeout", "CallTimeout"]


def test_a_call_the_gate_refuses_answers_a_tool_error_and_a_refused_line():
    """A rate limit past its burst: an MCP tool error, a RefusalEvent."""
    audit = InMemoryAudit()

    async def tool():
        return "ok"

    gate = _gate(caller_per_minute=1, caller_burst=1)
    wrapped = audited(audit, tool, gate=gate)
    assert run_tool(wrapped) == "ok"
    refused = run_tool(wrapped)
    assert isinstance(refused, CallToolResult) and refused.is_error
    assert json.loads(refused.content[0].text)["kind"] == "rate_limited"
    event = audit.events[-1]
    assert isinstance(event, RefusalEvent) and event.reason == "rate_limited"
    assert event.subject == "" and event.tool == "tool"
    assert in_request(lambda: run_tool(wrapped)) == "ok", "another caller, another bucket"
    refused = in_request(lambda: run_tool(wrapped))
    assert refused.is_error and audit.events[-1].subject == "alice_admin"


class _Unwritten:
    """An audit guard whose lines are never confirmed written."""

    def mark(self):
        return 7

    def blocked(self):
        return False

    async def confirmed(self, mark):
        assert mark == 7
        return False


def test_an_answer_whose_line_is_not_written_is_withheld():
    """MCP_AUDIT_REQUIRED: the answer is replaced by audit_unavailable."""

    async def tool():
        return "data"

    out = run_tool(audited(InMemoryAudit(), tool, gate=CallGate(2, guard=_Unwritten())))
    assert isinstance(out, CallToolResult) and out.is_error
    assert json.loads(out.content[0].text)["kind"] == "audit_unavailable"


def test_without_an_audit_or_a_gate_a_call_still_runs():
    """No audit: no line; no gate: the process's default gate."""

    async def tool():
        return "ok"

    assert run_tool(audited(None, tool)) == "ok"


def test_the_registrar_registers_read_only_tools_with_the_untrusted_note():
    """Annotations read-only, the docstring then the note, the names in order; a tool
    without a docstring gets the note alone."""
    mcp, audit = FakeMCP(), InMemoryAudit()
    registrar = Registrar(mcp, audit=audit, identity_mode="jwt", gate=_gate())

    @registrar.tool("First")
    async def first():
        """Read one thing."""
        return "1"

    @registrar.tool("Second")
    def second():
        return "2"

    assert registrar.names == ["first", "second"]
    assert mcp.docs["first"] == "Read one thing.\n\n" + UNTRUSTED_NOTE + "\n"
    assert mcp.docs["second"] == "\n\n" + UNTRUSTED_NOTE + "\n"
    hints = mcp.annotations["first"]
    assert hints.title == "First" and hints.read_only_hint and not hints.destructive_hint
    assert hints.idempotent_hint and not hints.open_world_hint
    assert mcp.tools["second"]() == "2"
    assert audit.events[0].identity_mode == "jwt"
