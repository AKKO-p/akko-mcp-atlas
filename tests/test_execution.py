"""The execution of a tool call: /ready never blocks /health, a bounded number of calls at
once with ``busy`` past it, the call's budget held whatever its thread waits on, the Atlas
requests of a call cancelled when its client leaves, and the rate limits per caller and per
client. Each guarantee has a test that fails without it."""

import asyncio
import json
import threading
import time

import anyio
import httpx
import pytest
from mcp.types import CallToolResult

from akko_mcp_atlas.atlas.client import AtlasClient, Credentials
from akko_mcp_atlas.audit import AuditEvent, InMemoryAudit, RefusalEvent, current_call
from akko_mcp_atlas.auth import Principal
from akko_mcp_atlas.cancellation import Cancellation
from akko_mcp_atlas.config import (
    DEFAULT_MAX_CONCURRENT_CALLS,
    DEFAULT_MAX_CONCURRENT_CALLS_PER_CALLER,
    DEFAULT_RATE_LIMIT_CALLER_BURST,
    DEFAULT_RATE_LIMIT_CALLER_PER_MINUTE,
    DEFAULT_RATE_LIMIT_CLIENT_PER_MINUTE,
    DEFAULT_READY_CACHE_SECONDS,
    DEFAULT_READY_TIMEOUT_SECONDS,
    Config,
)
from akko_mcp_atlas.execution import (
    PRUNE_SECONDS,
    UNAUDITED,
    CallGate,
    Refusal,
    TokenBuckets,
    cancel_call,
    default_gate,
)
from akko_mcp_atlas.health import NotReady, ReadinessProbe, build_health_app, ping_atlas
from akko_mcp_atlas.identity import reset_current_principal, set_current_principal
from akko_mcp_atlas.metrics import Metrics
from akko_mcp_atlas.server import build_server
from akko_mcp_atlas.tooling import CANCELLED, audited
from tests.atlas_double import FakeAtlas
from tests.tool_doubles import core_config, settings


def _value(metrics, name, **labels):
    return metrics.registry.get_sample_value(name, labels or None) or 0


def _payload(result):
    assert isinstance(result, CallToolResult) and result.is_error is True
    return json.loads(result.content[0].text)


def _as(subject, coro, client_id=""):
    """Await ``coro()`` as the verified ``subject`` of application ``client_id``."""

    async def run():
        token = set_current_principal(Principal(subject=subject, client_id=client_id))
        try:
            return await coro()
        finally:
            reset_current_principal(token)

    return run()


def _until(check, seconds=5.0):
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "the condition never came"
        time.sleep(0.01)


def _server(**over):
    """The real MCP server over a `FakeAtlas`, as ``build_server`` assembles it."""
    transport = over.pop("transport", None) or FakeAtlas()
    config = over.pop("config", None) or core_config()
    return build_server(config, settings=settings(), transport=transport, **over)


# ---- /ready runs out of the event loop: /health never waits on Atlas


class _FrozenAtlas:
    """An Atlas that accepts and never answers: the probe waits until released."""

    def __init__(self):
        self.release = threading.Event()
        self.timeouts = []

    def ping(self, timeout=5.0):
        self.timeouts.append(timeout)
        self.release.wait(10)
        raise TimeoutError("read timed out")


def test_health_answers_at_once_while_ready_waits_on_an_atlas_that_never_answers():
    """A probe of Atlas in the event loop /health answers on would freeze /health with a
    frozen Atlas, and the liveness probe would restart the pod in a loop."""
    atlas = _FrozenAtlas()
    app = build_health_app(atlas.ping, timeout=0.5, cache_seconds=60)

    async def scenario():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://pod") as http:
            ready = asyncio.ensure_future(http.get("/ready"))
            await asyncio.sleep(0.05)
            start = time.perf_counter()
            health = await http.get("/health")
            took = time.perf_counter() - start
            started = time.perf_counter()
            answered = await ready
            return health, took, answered, time.perf_counter() - started

    try:
        health, took, ready, ready_took = asyncio.run(scenario())
    finally:
        atlas.release.set()
    assert health.status_code == 200 and took < 0.1
    assert ready.status_code == 503 and ready.json() == {
        "status": "error",
        "reason": "atlas_timeout",
    }
    assert ready_took < 0.5 + 0.3, "/ready answers within its own timeout"
    assert atlas.timeouts == [0.5], "the probe's requests are bounded by the same time"


def test_one_probe_runs_at_a_time_and_a_frozen_atlas_holds_one_thread_only():
    atlas = _FrozenAtlas()
    now = [0.0]
    probe = ReadinessProbe(atlas.ping, timeout=0.05, cache_seconds=1, clock=lambda: now[0])
    try:
        for _ in range(3):
            now[0] += 2  # past the cache: each check would start a probe
            assert asyncio.run(probe.check())[0] == "atlas_timeout"
        assert len(atlas.timeouts) == 1, "no second probe while the first still waits"
    finally:
        atlas.release.set()
    _until(lambda: probe._pending is None)
    now[0] += 0.5  # the ended probe's answer is kept
    code, exc = asyncio.run(probe.check())
    assert code == "atlas_timeout" and "read timed out" in str(exc)


class _CountingAtlas:
    def __init__(self, fail=False):
        self.pings, self.fail = 0, fail

    def ping(self, timeout=5.0):
        self.pings += 1
        if self.fail:
            raise NotReady("atlas_auth_failed", "atlas refused the account (401)")


def test_the_answer_of_ready_is_kept_for_its_cache_time():
    atlas = _CountingAtlas()
    now = [100.0]
    probe = ReadinessProbe(atlas.ping, timeout=1, cache_seconds=5, clock=lambda: now[0])
    assert asyncio.run(probe.check()) == ("ready", None)
    now[0] += 4
    assert asyncio.run(probe.check()) == ("ready", None)
    assert atlas.pings == 1
    now[0] += 2
    atlas.fail = True
    code, _ = asyncio.run(probe.check())
    assert (code, atlas.pings) == ("atlas_auth_failed", 2)


def test_a_probe_that_ends_before_it_is_waited_for_answers_at_once():
    class _Instant(ReadinessProbe):
        async def check(self):  # the probe ends before the wait: its answer, no wait
            with self._lock:
                self._pending = self._thread.submit(self._probe)
            _until(self._pending.done)
            return await super().check()

    atlas = _CountingAtlas()
    assert asyncio.run(_Instant(atlas.ping, cache_seconds=0).check()) == ("ready", None)


def test_the_readiness_settings_reach_the_probe(monkeypatch):
    seen = []
    monkeypatch.setattr(
        "akko_mcp_atlas.health.ReadinessProbe.__init__",
        lambda self, ping, timeout, cache, *, keep_seconds, client: (
            seen.append((timeout, cache, keep_seconds, client)) or None
        ),
    )
    build_health_app(
        _CountingAtlas().ping, timeout=1.5, cache_seconds=7, keep_seconds=90, client="c"
    )
    assert seen == [(1.5, 7, 90, "c")]


def test_the_probe_bounds_every_request_to_atlas_by_its_time():
    """The probe's request to Atlas waits no longer than the probe's own time."""
    seen = []

    def answer(request):
        seen.append(request.extensions["timeout"])
        return httpx.Response(200, json={"Status": "ACTIVE", "Version": "2.1.0"})

    ping_atlas(settings(), 0.7, transport=httpx.MockTransport(answer))
    # The status, then the version with the account: each bounded alike.
    assert seen == [{"connect": 0.7, "read": 0.7, "write": 0.7, "pool": 0.7}] * 2


# ---- a bounded number of calls at once: busy past it, never a queue


def test_past_the_bound_a_call_is_refused_busy_at_once_never_queued():
    """A call past the SDK's threads would wait in a queue without a bound: a call that
    needs no Atlas would wait behind calls stuck on a frozen Atlas."""
    release, started = threading.Event(), threading.Event()
    threads = []

    def stuck() -> str:
        threads.append(threading.current_thread().name)
        started.set()
        release.wait(10)
        return '{"rows": 1}'

    def quick() -> str:
        return '{"rows": 2}'

    audit, metrics = InMemoryAudit(), Metrics()
    gate = CallGate(1, metrics=metrics)
    slow_tool = audited(audit, stuck, gate=gate)
    quick_tool = audited(audit, quick, gate=gate)

    async def scenario():
        first = asyncio.ensure_future(_as("alice", slow_tool))
        await asyncio.to_thread(started.wait, 5)
        assert _value(metrics, "mcp_atlas_tool_calls_in_flight") == 1
        start = time.perf_counter()
        refused = await _as("bob", quick_tool, client_id="desk")
        took = time.perf_counter() - start
        release.set()
        return refused, took, await first, await quick_tool()

    refused, took, first, after = asyncio.run(scenario())
    assert took < 0.1
    assert _payload(refused) == {
        "error": "1 tool calls already run on this server",
        "kind": "busy",
        "hint": "Call again in 2 s or more.",
        "retry_after_seconds": 2,
    }
    assert first == '{"rows": 1}' and after == '{"rows": 2}'
    assert threads[0].startswith("mcp-tool"), "tools run in the gate's threads, not the SDK's"
    refusal = next(e for e in audit.events if isinstance(e, RefusalEvent))
    assert refusal.as_dict() | {"ts": "", "request_id": ""} == {
        "ts": "",
        "event": "refused",
        "request_id": "",
        "reason": "busy",
        "status": 0,
        "client_ip": "",
        "subject": "bob",
        "client_id": "desk",
        "tool": "quick",
        # A refused tool call names its request as a call that ran does.
        "mcp_client": "",
        "identity_mode": "",
        "protocol_version": "",
        "rpc_id": "",
        "mcp_session": "",
        "trace_id": "",
        "parent_span_id": "",
        "trace_origin": "",
        "token_id": "",
    }
    assert [e.tool for e in audit.events if isinstance(e, AuditEvent)] == ["stuck", "quick"]
    assert _value(metrics, "mcp_atlas_request_refusals_total", reason="busy") == 1
    _until(lambda: gate.running == 0)
    assert _value(metrics, "mcp_atlas_tool_calls_in_flight") == 0


def test_a_slot_is_held_by_a_thread_until_it_really_ends():
    """A call answered at its deadline keeps its slot while its thread still runs: the bound
    counts the threads, and a frozen Atlas never makes more of them than the bound."""
    release = threading.Event()

    def stuck() -> str:
        release.wait(10)
        return "{}"

    gate = CallGate(1, grace_seconds=0.01)
    tool = audited(None, stuck, budget_seconds=0.05, gate=gate)
    assert json.loads(asyncio.run(tool()))["kind"] == "time_budget"
    assert gate.running == 1
    assert _payload(asyncio.run(tool()))["kind"] == "busy"
    release.set()
    _until(lambda: gate.running == 0)
    assert json.loads(asyncio.run(audited(None, lambda: "{}", gate=gate)())) == {}


def test_one_caller_past_its_share_is_refused_and_the_others_are_served():
    """Without a share, one caller may hold every slot of the server."""
    audit, metrics = InMemoryAudit(), Metrics()
    config = core_config(max_concurrent_calls=4, max_concurrent_calls_per_caller=2)
    gate = CallGate.from_config(config, metrics)

    async def scenario():
        hold = asyncio.Event()

        async def waits() -> str:
            await hold.wait()
            return "{}"

        async def quick() -> str:
            return "{}"

        slow, fast = (audited(audit, tool, gate=gate) for tool in (waits, quick))
        held = [asyncio.ensure_future(_as("alice", slow)) for _ in range(2)]
        await asyncio.sleep(0.01)
        past, other = await _as("alice", fast), await _as("bob", fast)
        nameless = await fast()  # a call without a verified caller counts as another caller
        hold.set()
        return past, other, nameless, await asyncio.gather(*held), await _as("alice", fast)

    past, other, nameless, held, after = asyncio.run(scenario())
    assert _payload(past) == {
        "error": "2 of your tool calls already run on this server, the most one caller may run "
        "at once",
        "kind": "busy",
        "hint": "Wait for one of them to end, then call again (in 2 s or more).",
        "retry_after_seconds": 2,
    }
    assert (other, nameless, held, after) == ("{}", "{}", ["{}", "{}"], "{}")
    (refusal,) = (e for e in audit.events if isinstance(e, RefusalEvent))
    assert (refusal.reason, refusal.subject, refusal.tool) == ("caller_busy", "alice", "quick")
    assert _value(metrics, "mcp_atlas_request_refusals_total", reason="caller_busy") == 1
    assert (gate.running, gate._running_by) == (0, {})


def test_by_default_one_caller_may_take_every_slot():
    async def scenario():
        hold = asyncio.Event()

        async def waits() -> str:
            await hold.wait()
            return "{}"

        tool = audited(None, waits, gate=CallGate.from_config(core_config(max_concurrent_calls=3)))
        held = [asyncio.ensure_future(_as("alice", tool)) for _ in range(3)]
        await asyncio.sleep(0.01)
        past = await _as("alice", tool)
        hold.set()
        return past, await asyncio.gather(*held)

    past, held = asyncio.run(scenario())
    assert held == ["{}"] * 3 and "3 tool calls already run" in _payload(past)["error"]


def test_a_coroutine_tool_takes_a_slot_too():
    async def scenario():
        hold = asyncio.Event()
        gate = CallGate(1)

        async def waits() -> str:
            await hold.wait()
            return "{}"

        tool = audited(None, waits, gate=gate)
        first = asyncio.ensure_future(tool())
        await asyncio.sleep(0.01)
        refused = await tool()
        hold.set()
        return refused, await first, gate.running

    refused, first, running = asyncio.run(scenario())
    assert _payload(refused)["kind"] == "busy" and first == "{}" and running == 0


def test_the_gate_is_the_one_the_configuration_sets_and_reaches_every_tool():
    gate = CallGate.from_config(core_config(max_concurrent_calls=3))
    assert gate._max == 3 and gate._threads._max_workers == 3
    seen = []

    def registrar(mcp, client):
        @mcp.tool()
        def plugin() -> str:
            seen.append(threading.current_thread().name)
            return "{}"

    mine = CallGate(2)
    mcp, _ = _server(extra_tool_registrars=[registrar], gate=mine)
    anyio.run(lambda: mcp.call_tool("plugin", {}))
    assert seen and seen[0].startswith("mcp-tool")
    assert default_gate() is default_gate() and default_gate()._max == DEFAULT_MAX_CONCURRENT_CALLS


def test_a_gate_that_cannot_start_the_call_frees_its_slot():
    gate = CallGate(1)

    def body():
        return "{}"

    async def scenario():
        gate._threads.shutdown()  # no thread to run it: the call fails, the slot is free
        with pytest.raises(RuntimeError):
            await audited(None, body, gate=gate)()
        return gate.running

    assert asyncio.run(scenario()) == 0


# ---- the audit cannot be written: no call is served (MCP_AUDIT_REQUIRED=true)


class _Guard:
    """An audit guard whose state the test sets: ``blocked`` refuses every call before it
    runs, ``written`` says whether the line of a call is confirmed."""

    def __init__(self, blocked=False, written=True):
        self._blocked, self.written, self.marks = blocked, written, []

    def blocked(self):
        return self._blocked

    async def confirmed(self, mark):
        self.marks.append(mark)
        return self.written


def test_a_gate_whose_audit_is_blocked_refuses_every_call_before_it_runs():
    ran, metrics = [], Metrics()
    gate = CallGate(2, metrics=metrics, guard=_Guard(blocked=True))
    refused = asyncio.run(gate.run(current_call(), None, lambda: ran.append(1), False))
    assert refused is UNAUDITED and ran == []
    assert _payload(refused.result())["kind"] == "audit_unavailable"
    assert _value(metrics, "mcp_atlas_request_refusals_total", reason="audit_unavailable") == 1
    assert gate.running == 0


def test_an_answer_whose_audit_line_is_not_written_is_replaced_by_a_refusal():
    metrics = Metrics()
    guard = _Guard(written=False)
    gate = CallGate(1, metrics=metrics, guard=guard)
    assert asyncio.run(gate.unaudited(7)) is UNAUDITED
    assert guard.marks == [7]
    assert _value(metrics, "mcp_atlas_request_refusals_total", reason="audit_unavailable") == 1
    guard.written = True
    assert asyncio.run(gate.unaudited(8)) is None
    assert asyncio.run(CallGate(1).unaudited(9)) is None, "no guard: nothing is withheld"
    assert CallGate.from_config(core_config(), guard=guard).guard is guard


# ---- the call's budget counts from its arrival, whatever its thread waits on


def test_past_its_budget_a_call_answers_its_error_whatever_its_thread_waits_on():
    """A budget that started in the thread, and an answer that waited on the client's
    retries, would answer a call on a frozen Atlas long past its budget."""
    release = threading.Event()
    seen = {}

    def stuck() -> str:
        seen["call"] = current_call()
        release.wait(10)
        return '{"rows": []}'

    audit = InMemoryAudit()
    tool = audited(audit, stuck, budget_seconds=0.3, gate=CallGate(2, grace_seconds=0.1))
    start = time.perf_counter()
    try:
        out = json.loads(asyncio.run(tool()))
        took = time.perf_counter() - start
    finally:
        release.set()
    assert 0.3 <= took < 0.3 + 0.1 + 0.3
    assert out["kind"] == "time_budget" and "0.3 s" in out["error"]
    assert seen["call"].cancellation.is_set(), "the call's work is cancelled"
    assert (audit.events[0].ok, audit.events[0].error) == (False, "CallTimeout")


def test_a_coroutine_tool_past_its_budget_is_stopped():
    stopped = []

    async def sleeps() -> str:
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            stopped.append(True)
            raise
        return "{}"  # pragma: no cover - cancelled before

    tool = audited(None, sleeps, budget_seconds=0.05, gate=CallGate(1, grace_seconds=0.01))

    async def scenario():
        out = await tool()
        await asyncio.sleep(0.01)
        return out

    assert json.loads(asyncio.run(scenario()))["kind"] == "time_budget" and stopped == [True]


def test_a_call_without_budget_waits_for_its_tool():
    assert asyncio.run(audited(None, lambda: '{"a": 1}', gate=CallGate(1))()) == '{"a": 1}'


def test_a_failure_of_a_tool_past_its_answer_is_retrieved_never_logged_as_unhandled():
    """A thread that raises after its call was answered at its deadline: its exception is
    retrieved by the gate, never reported by the event loop as one nobody handled."""
    release = threading.Event()
    unhandled = []

    def fails() -> str:
        release.wait(10)
        raise RuntimeError("late")

    gate = CallGate(1, grace_seconds=0.01)

    async def scenario():
        asyncio.get_running_loop().set_exception_handler(lambda loop, ctx: unhandled.append(ctx))
        out = await audited(None, fails, budget_seconds=0.05, gate=gate)()
        release.set()
        await asyncio.to_thread(_until, lambda: gate.running == 0)
        await asyncio.sleep(0.01)
        return out

    assert json.loads(asyncio.run(scenario()))["kind"] == "time_budget"
    assert unhandled == []


# ---- the client leaves: the call's Atlas requests are cancelled


class _Hanging:
    """An Atlas that receives a request and never answers it, until it is cancelled."""

    def __init__(self):
        self.received, self.cancelled = threading.Event(), threading.Event()

    def transport(self):
        async def handle(request):
            self.received.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                self.cancelled.set()
                raise
            return httpx.Response(200, json={})  # pragma: no cover - cancelled before

        return httpx.MockTransport(handle)


def test_a_call_whose_client_leaves_has_its_atlas_request_cancelled():
    """A client that hung up would otherwise leave its request to Atlas running until its
    budget."""
    atlas = _Hanging()
    client = AtlasClient(settings(), transport=atlas.transport())
    audit = InMemoryAudit()

    async def reads() -> str:
        await client.get("/admin/version", credentials=Credentials())
        return "{}"  # pragma: no cover - cancelled before

    tool = audited(audit, reads, budget_seconds=60, gate=CallGate(2))

    async def scenario():
        task = asyncio.ensure_future(tool())
        await asyncio.to_thread(atlas.received.wait, 5)
        task.cancel()  # what the SDK does when the client closes the request
        with pytest.raises(asyncio.CancelledError):
            await task

    start = time.perf_counter()
    asyncio.run(scenario())
    assert atlas.cancelled.wait(2) and time.perf_counter() - start < 2
    assert (audit.events[0].ok, audit.events[0].error) == (False, CANCELLED)


def test_on_the_real_sdk_a_cancelled_request_cancels_its_atlas_request():
    """The SDK cancels the handler's scope when the client closes the HTTP request or sends
    notifications/cancelled; the request the tool sends to Atlas is cancelled."""
    atlas = _Hanging()
    audit = InMemoryAudit()
    mcp, _ = _server(transport=atlas.transport(), audit=audit)

    async def scenario():
        with anyio.move_on_after(0.3):
            await mcp.call_tool("get_server_info", {})

    anyio.run(scenario)
    assert atlas.received.is_set() and atlas.cancelled.wait(2)
    assert [(e.tool, e.error) for e in audit.events] == [("get_server_info", CANCELLED)]


def test_work_of_a_cancelled_call_is_stopped_as_it_registers():
    """Work out of the event loop that a call starts after its client left (a token exchange,
    a Kerberos negotiation) is stopped as soon as it registers how to stop."""
    stopped = []

    def reads() -> str:
        call = current_call()
        cancel_call(call)  # the client left before the work
        call.cancellation.watch(lambda: stopped.append("at once"))
        return "{}"

    assert asyncio.run(audited(None, reads, gate=CallGate(1))()) == "{}"
    assert stopped == ["at once"]


def test_cancel_all_cancels_the_work_of_every_call_in_flight():
    """The one function a server that stops uses: every call in flight, none after."""
    gate = CallGate(3)
    release = threading.Event()
    calls = []

    def stuck() -> str:
        calls.append(current_call())
        release.wait(10)
        return "{}"

    async def scenario():
        tasks = [asyncio.ensure_future(audited(None, stuck, gate=gate)()) for _ in range(2)]
        await asyncio.to_thread(_until, lambda: len(calls) == 2)
        gate.cancel_all()
        assert all(c.cancellation.is_set() for c in calls)
        release.set()
        await asyncio.gather(*tasks)

    asyncio.run(scenario())
    cancel_call(type("Call", (), {"cancellation": None})())  # a call outside a gate: nothing


def test_cancel_all_waits_for_the_cancels_to_be_sent_within_its_bound():
    """A server that stops returns once the cancels have reached Atlas, never later than the
    bound it gives, then the process ends."""
    sent, slow = threading.Event(), threading.Event()
    gate = CallGate(2)
    stops = []

    class _Call:
        def __init__(self, stop):
            self.cancellation = Cancellation()
            self.cancellation.watch(stop)

    def quick():
        sent.set()

    gate._active.update(
        {1: _Call(quick), 2: _Call(lambda: slow.wait(10)), 3: _Call(lambda: stops.append(1))}
    )
    gate._active[4] = type("Bare", (), {"cancellation": None})()  # not started: nothing to wait
    started = time.monotonic()
    gate.cancel_all(wait=0.3)
    assert sent.is_set() and 0.25 <= time.monotonic() - started < 2
    slow.set()


# ---- the cancellation of a call's work


def test_a_cancellation_stops_what_is_registered_and_forgets_what_ended():
    cancellation = Cancellation()
    stopped = []
    forget = cancellation.watch(lambda: stopped.append("ended"))
    cancellation.watch(lambda: stopped.append("running"))
    forget()  # the work ended before the cancel: nothing to stop
    forget()  # twice: nothing
    assert not cancellation.is_set()
    cancellation.cancel()
    cancellation.wait()
    assert cancellation.is_set() and stopped == ["running"]
    cancellation.watch(lambda: stopped.append("late"))()  # registered after: stopped at once
    assert stopped == ["running", "late"]


def test_a_cancellation_without_a_thread_to_spare_stops_the_work_itself(monkeypatch):
    cancellation = Cancellation()
    stopped = []
    cancellation.watch(lambda: stopped.append(threading.current_thread().name))

    def no_thread(self):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Thread, "start", no_thread)
    cancellation.cancel()
    cancellation.wait(0.1)
    assert stopped == [threading.current_thread().name]


# ---- rate limits per caller and per client application


def test_a_token_bucket_lets_a_burst_through_then_the_rate():
    now = [0.0]
    buckets = TokenBuckets(60, 2, clock=lambda: now[0])
    for _ in range(2):
        assert buckets.wait("alice") == 0
        buckets.take("alice")
    assert buckets.wait("alice") == pytest.approx(1.0)
    assert buckets.wait("bob") == 0, "each key has its own bucket"
    now[0] += 0.5
    assert buckets.wait("alice") == pytest.approx(0.5)
    now[0] += 0.5
    assert buckets.wait("alice") == 0
    now[0] += PRUNE_SECONDS
    buckets.wait("carol")  # a bucket back to full is forgotten
    assert len(buckets) == 0
    assert not TokenBuckets(0, 1).enabled and TokenBuckets(1, 1).enabled


def _limited(**options):
    now = [0.0]
    audit, metrics = InMemoryAudit(), Metrics()
    gate = CallGate(4, metrics=metrics, clock=lambda: now[0], **options)
    return gate, audit, metrics, now


def test_a_caller_past_its_rate_is_refused_with_the_time_to_wait():
    """The MCP specification asks a server to rate limit tool calls; one caller in a loop is
    refused, others are not."""
    gate, audit, metrics, now = _limited(caller_per_minute=60, caller_burst=2)
    tool = audited(audit, lambda: "{}", name="search_entities", gate=gate)
    outs = [asyncio.run(_as("alice", tool, client_id="desk")) for _ in range(3)]
    assert outs[:2] == ["{}", "{}"]
    assert _payload(outs[2]) == {
        "error": "too many calls: this server's rate limit for you or your application is reached",
        "kind": "rate_limited",
        "hint": "Call again in 1 s, and make fewer calls.",
        "retry_after_seconds": 1,
    }
    assert asyncio.run(_as("bob", tool)) == "{}", "another caller has its own bucket"
    now[0] += 1
    assert asyncio.run(_as("alice", tool)) == "{}"
    refused = [e for e in audit.events if isinstance(e, RefusalEvent)]
    assert [(e.reason, e.subject, e.client_id, e.tool, e.status) for e in refused] == [
        ("rate_limited", "alice", "desk", "search_entities", 0)
    ]
    assert _value(metrics, "mcp_atlas_request_refusals_total", reason="rate_limited") == 1


def test_an_application_past_its_rate_is_refused_whoever_calls():
    gate, audit, _, _ = _limited(client_per_minute=60, client_burst=1)
    tool = audited(audit, lambda: "{}", gate=gate)
    assert asyncio.run(_as("alice", tool, client_id="agent")) == "{}"
    assert _payload(asyncio.run(_as("bob", tool, client_id="agent")))["kind"] == "rate_limited"
    assert asyncio.run(_as("bob", tool, client_id="desk")) == "{}"
    assert asyncio.run(_as("carol", tool)) == "{}", "no client id, no client limit"


def test_a_refused_call_takes_nothing_from_the_buckets():
    gate, _, _, _ = _limited(caller_per_minute=60, caller_burst=2, client_per_minute=60)
    gate._max = 0  # every call is busy: none may count against the rate
    tool = audited(None, lambda: "{}", gate=gate)
    for _ in range(3):
        assert _payload(asyncio.run(_as("alice", tool, client_id="x")))["kind"] == "busy"
    gate._max = 4
    assert asyncio.run(_as("alice", tool, client_id="x")) == "{}", "the buckets are still full"
    # the client's bucket (burst 1) is now empty: the next call is refused by it, and takes
    # nothing from the caller's bucket either, which still holds one call of its two
    assert _payload(asyncio.run(_as("alice", tool, client_id="x")))["kind"] == "rate_limited"
    assert gate._callers.wait("alice") == 0


def test_without_a_verified_caller_the_service_user_is_the_caller():
    service = CallGate.from_config(
        core_config(identity_mode="service", atlas_user="svc", rate_limit_caller_burst=1)
    )
    assert service._fallback == "svc"
    tool = audited(None, lambda: "{}", gate=service)
    assert asyncio.run(tool()) == "{}"
    assert _payload(asyncio.run(tool()))["kind"] == "rate_limited", "every call runs as svc"
    jwt = CallGate.from_config(core_config(identity_mode="jwt"))
    assert jwt._fallback == ""


def test_on_the_real_sdk_a_rate_limited_call_is_a_tool_error_the_agent_reads():
    atlas = FakeAtlas()
    mcp, _ = _server(transport=atlas, config=core_config(rate_limit_caller_burst=1))

    async def scenario():
        first = await mcp.call_tool("get_server_info", {})
        second = await mcp.call_tool("get_server_info", {})
        return first, second

    first, second = anyio.run(scenario)
    assert first.is_error is False
    assert _payload(second)["kind"] == "rate_limited" and second.structured_content is None
    assert atlas.paths() == ["/api/atlas/admin/version"], "a refused call asks Atlas nothing"


def test_a_refusal_answers_the_tools_error_shape():
    out = Refusal("busy", "full", "later").result()
    assert out.is_error and json.loads(out.content[0].text) == {
        "error": "full",
        "kind": "busy",
        "hint": "later",
    }


# ---- the settings


def test_the_execution_settings_and_their_defaults(monkeypatch):
    for name in (
        "MCP_MAX_CONCURRENT_CALLS",
        "MCP_MAX_CONCURRENT_CALLS_PER_CALLER",
        "MCP_READY_TIMEOUT_SECONDS",
        "MCP_READY_CACHE_SECONDS",
        "MCP_RATE_LIMIT_CALLER_PER_MINUTE",
        "MCP_RATE_LIMIT_CALLER_BURST",
        "MCP_RATE_LIMIT_CLIENT_PER_MINUTE",
        "MCP_RATE_LIMIT_CLIENT_BURST",
    ):
        monkeypatch.delenv(name, raising=False)
    cfg = Config.from_env()
    assert (cfg.max_concurrent_calls, cfg.ready_timeout_seconds, cfg.ready_cache_seconds) == (
        DEFAULT_MAX_CONCURRENT_CALLS,
        DEFAULT_READY_TIMEOUT_SECONDS,
        DEFAULT_READY_CACHE_SECONDS,
    )
    assert (cfg.rate_limit_caller_per_minute, cfg.rate_limit_caller_burst) == (
        DEFAULT_RATE_LIMIT_CALLER_PER_MINUTE,
        DEFAULT_RATE_LIMIT_CALLER_BURST,
    )
    assert cfg.rate_limit_client_per_minute == DEFAULT_RATE_LIMIT_CLIENT_PER_MINUTE == 0
    assert cfg.max_concurrent_calls_per_caller == DEFAULT_MAX_CONCURRENT_CALLS_PER_CALLER == 4
    monkeypatch.setenv("MCP_MAX_CONCURRENT_CALLS", "8")
    monkeypatch.setenv("MCP_MAX_CONCURRENT_CALLS_PER_CALLER", "2")
    monkeypatch.setenv("MCP_READY_TIMEOUT_SECONDS", "1.5")
    monkeypatch.setenv("MCP_READY_CACHE_SECONDS", "0")
    monkeypatch.setenv("MCP_RATE_LIMIT_CALLER_PER_MINUTE", "0")
    monkeypatch.setenv("MCP_RATE_LIMIT_CALLER_BURST", "5")
    monkeypatch.setenv("MCP_RATE_LIMIT_CLIENT_PER_MINUTE", "120")
    monkeypatch.setenv("MCP_RATE_LIMIT_CLIENT_BURST", "30")
    cfg = Config.from_env()
    assert cfg.max_concurrent_calls_per_caller == 2
    assert (cfg.max_concurrent_calls, cfg.ready_timeout_seconds, cfg.ready_cache_seconds) == (
        8,
        1.5,
        0.0,
    )
    assert (
        cfg.rate_limit_caller_per_minute,
        cfg.rate_limit_caller_burst,
        cfg.rate_limit_client_per_minute,
        cfg.rate_limit_client_burst,
    ) == (0, 5, 120, 30)


@pytest.mark.parametrize(
    ("over", "problem"),
    [
        ({"max_concurrent_calls": 0}, "MCP_MAX_CONCURRENT_CALLS=0"),
        ({"max_concurrent_calls": 1025}, "MCP_MAX_CONCURRENT_CALLS=1025"),
        ({"max_concurrent_calls_per_caller": -1}, "MCP_MAX_CONCURRENT_CALLS_PER_CALLER=-1"),
        ({"max_concurrent_calls_per_caller": 1025}, "MCP_MAX_CONCURRENT_CALLS_PER_CALLER=1025"),
        ({"ready_timeout_seconds": 0.0}, "MCP_READY_TIMEOUT_SECONDS=0"),
        ({"ready_timeout_seconds": float("nan")}, "MCP_READY_TIMEOUT_SECONDS=nan"),
        ({"ready_cache_seconds": -1.0}, "MCP_READY_CACHE_SECONDS=-1"),
        ({"rate_limit_caller_per_minute": -1}, "MCP_RATE_LIMIT_CALLER_PER_MINUTE=-1"),
        ({"rate_limit_caller_burst": 0}, "MCP_RATE_LIMIT_CALLER_BURST=0"),
        ({"rate_limit_client_burst": 10**7}, "MCP_RATE_LIMIT_CLIENT_BURST=10000000"),
    ],
)
def test_an_execution_setting_out_of_its_bounds_refuses_to_start(over, problem):
    assert any(p.startswith(problem) for p in core_config(**over).problems())


def test_a_ready_atlas_is_asked_once_a_minute_and_a_failed_one_again_soon():
    now, failing, asked = [0.0], [False], []

    def ping(timeout):
        asked.append(now[0])
        if failing[0]:
            raise OSError("down")

    def probe(cache, keep):
        return ReadinessProbe(ping, 1, cache, clock=lambda: now[0], keep_seconds=keep)

    async def every_second(one, seconds):
        for _ in range(seconds):
            await one.check()
            now[0] += 1

    asyncio.run(every_second(probe(5, 60), 120))
    assert asked == [0, 60]
    failing[0] = True
    asked.clear()
    asyncio.run(every_second(probe(5, 60), 15))
    assert asked == [120, 125, 130], "an Atlas that comes back is seen within the short time"
    failing[0] = False
    asked.clear()
    asyncio.run(every_second(probe(0, 60), 3))
    assert len(asked) == 3, "0 keeps nothing"


def test_a_keep_time_out_of_its_bounds_refuses_to_start():
    assert any("MCP_READY_KEEP" in p for p in core_config(ready_keep_seconds=-1).problems())
