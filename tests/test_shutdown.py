"""A stop closes the Atlas client: the real server process, a real signal.

Kubernetes stops a pod with SIGTERM. Over HTTP, uvicorn shuts the application down
(its lifespan), the server closes its Atlas client, then lets the signal end the process.
Over stdio, the first SIGTERM cancels the calls in flight, writes the stop and closes the
client, then the signal ends the process; the end of stdin closes it too, and the process
exits 0. Whatever the path, and however many signals come, the client is closed once.

Every stop also leaves its ``server_stop`` audit line, after the ``server_start`` one, with
why it stopped: ``signal`` or ``stdin_closed``.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request

import anyio
import pytest
import uvicorn
from starlette.responses import StreamingResponse

from akko_mcp_atlas.http_limits import RequestBody
from akko_mcp_atlas.shutdown import (
    CloseConnections,
    Drain,
    Handling,
    StdioStop,
    _keep_event_streams_on_sigterm,
    _Server,
    reserve_port,
)

_SERVER = os.path.join(os.path.dirname(__file__), "shutdown_server.py")
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# The signals are POSIX ones; the end of stdin and a port in use end the server anywhere.
POSIX = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _until(condition, seconds=30.0):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "condition not reached"
        time.sleep(0.05)


def _env(tmp_path, transport, **extra):
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("MCP_", "ATLAS_", "OIDC_"))
    }
    env.update(
        {
            "PYTHONPATH": _ROOT,
            "MCP_TRANSPORT": transport,
            "MCP_AUTH_ENABLED": "false",
            "MCP_AUTH_REQUIRED": "false",
            "ATLAS_URL": "https://atlas.invalid",
            "ATLAS_IDENTITY_MODE": "service",
            "ATLAS_USER": "svc",
            "ATLAS_PASSWORD": "pw",
            "SHUTDOWN_MARKER": str(tmp_path / "closed"),
            "SHUTDOWN_READY": str(tmp_path / "ready"),
            "MCP_LOG_FORMAT": "json",
            **extra,
        }
    )
    return env


def _closings(tmp_path, line="closed") -> int:
    marker = tmp_path / "closed"
    return marker.read_text().splitlines().count(line) if marker.exists() else 0


def _healthy(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as res:
            return res.status == 200
    except OSError:
        return False


def _listening(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def _http_server(tmp_path, transport):
    port, health = _free_port(), _free_port()
    env = _env(tmp_path, transport, MCP_PORT=str(port), MCP_HEALTH_PORT=str(health))
    proc = subprocess.Popen(
        [sys.executable, _SERVER], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
    )
    try:
        _until(lambda: _healthy(health) and _listening(port))
    except AssertionError:
        proc.kill()
        raise AssertionError(proc.communicate(timeout=10)[1].decode()) from None
    return proc


def _stdio_server(tmp_path, **extra):
    proc = subprocess.Popen(
        [sys.executable, _SERVER],
        env=_env(tmp_path, "stdio", **extra),
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        _until(lambda: (tmp_path / "ready").exists())
    except AssertionError:
        proc.kill()
        raise AssertionError(proc.communicate(timeout=10)[1].decode()) from None
    time.sleep(0.5)  # past the start of the stdio loop
    return proc


def _stop(proc, sig):
    proc.send_signal(sig)
    try:
        _, err = proc.communicate(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        raise
    return proc.returncode, err.decode()


def _lifecycle(err: str) -> list[dict]:
    """The server_start and server_stop lines of a stderr, in order."""
    lines = [json.loads(text) for text in err.splitlines() if text.startswith("{")]
    return [line for line in lines if line.get("event") in ("server_start", "server_stop")]


def _stopped(err: str, reason: str, transport: str) -> None:
    start, stop = _lifecycle(err)
    assert (start["event"], start["seq"], stop["event"]) == ("server_start", 0, "server_stop")
    assert (stop["reason"], stop["calls"], stop["last_seq"], stop["seq"]) == (reason, 0, 0, 1)
    assert start["instance"] == stop["instance"] and start["transport"] == transport
    assert len(start["config_sha256"]) == 64 and start["identity_mode"] == "service"


_HTTP = pytest.mark.parametrize("transport", ["streamable-http", "sse"])


@POSIX
@_HTTP
def test_sigterm_closes_the_client_over_http(tmp_path, transport):
    code, err = _stop(_http_server(tmp_path, transport), signal.SIGTERM)
    assert _closings(tmp_path) == 1, err
    assert code == -signal.SIGTERM, "uvicorn lets the signal end the process after shutdown"
    _stopped(err, "signal", transport)


@POSIX
@_HTTP
def test_ctrl_c_closes_the_client_over_http_once(tmp_path, transport):
    code, err = _stop(_http_server(tmp_path, transport), signal.SIGINT)
    assert _closings(tmp_path) == 1, err
    assert code == 0, err
    _stopped(err, "signal", transport)


@POSIX
def test_sigterm_closes_the_client_over_stdio_then_ends_the_process(tmp_path):
    """The server_stop line is written and the client closed, then the signal ends the
    process, as it would have without a handler."""
    code, err = _stop(_stdio_server(tmp_path), signal.SIGTERM)
    assert _closings(tmp_path) == 1, err
    assert code == -signal.SIGTERM, err
    _stopped(err, "signal", "stdio")


def test_the_end_of_stdin_closes_the_client_over_stdio(tmp_path):
    proc = _stdio_server(tmp_path)
    _, err = proc.communicate(input=b"", timeout=30)
    assert _closings(tmp_path) == 1, err.decode()
    assert proc.returncode == 0, err.decode()
    _stopped(err.decode(), "stdin_closed", "stdio")


@POSIX
def test_sigterm_during_the_close_over_stdio_starts_no_second_close(tmp_path):
    """The end of stdin started the close: the signal finds it under way, starts none, and
    lets the process end as the close ends, 0."""
    proc = _stdio_server(tmp_path, SHUTDOWN_CLOSE_SECONDS="2")
    proc.stdin.close()  # the end of stdin starts the close
    _until(lambda: _closings(tmp_path, "closing") == 1)
    proc.send_signal(signal.SIGTERM)
    try:
        code = proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        raise
    err = proc.stderr.read().decode()
    assert (_closings(tmp_path, "closing"), _closings(tmp_path)) == (1, 1), err
    assert code == 0, err
    _stopped(err, "stdin_closed", "stdio")


def test_a_server_that_cannot_start_writes_its_stop_as_an_error(tmp_path):
    """A start that fails once the server_start line is written (a port in use) ends with a
    server_stop line saying error."""
    port = _free_port()
    with socket.socket() as held:
        held.bind(("0.0.0.0", port))
        held.listen()
        env = _env(
            tmp_path, "streamable-http", MCP_PORT=str(port), MCP_HEALTH_PORT=str(_free_port())
        )
        proc = subprocess.run(
            [sys.executable, _SERVER], env=env, capture_output=True, timeout=60, text=True
        )
    start, stop = _lifecycle(proc.stderr)
    assert (start["event"], stop["event"], stop["reason"]) == (
        "server_start",
        "server_stop",
        "error",
    ), proc.stderr


# ---- in process: the drain, the answers that close their connection, the signals


async def _answer(app, scope_type="http"):
    sent = []

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        sent.append(message)

    await app({"type": scope_type}, receive, send)
    return sent


async def _inner(scope, receive, send):
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"connection", b"keep-alive"), (b"x", b"1")],
        }
    )
    await send({"type": "http.response.body", "body": b"ok"})


def test_an_answer_closes_its_connection_once_the_drain_has_begun():
    drain = Drain()
    app = CloseConnections(_inner, drain)
    before = asyncio.run(_answer(app))[0]["headers"]
    assert (b"connection", b"keep-alive") in before
    drain.begin()
    start, body = asyncio.run(_answer(app))
    assert start["headers"] == [(b"x", b"1"), (b"connection", b"close")]
    assert body == {"type": "http.response.body", "body": b"ok"}


def test_a_lifespan_or_websocket_scope_passes_unchanged():
    drain = Drain()
    drain.begin()
    seen = []

    async def inner(scope, receive, send):
        seen.append(scope["type"])

    asyncio.run(_answer(CloseConnections(inner, drain), "lifespan"))
    assert seen == ["lifespan"]


async def _exchange(app, method="GET", messages=(), before=False):
    """Serve one request by ``app``, whose client sends ``messages`` and then stays at rest;
    the drain finishes a moment later, or ``before`` the request. What the client received."""
    drain, sent, waiting = Drain(), [], list(messages)

    async def receive():
        if waiting:
            return waiting.pop(0)
        await anyio.sleep_forever()

    async def send(message):
        sent.append(message)

    if before:
        drain.finish()
    asyncio.get_running_loop().call_later(0.1, drain.finish)
    scope = {"type": "http", "method": method, "path": "/mcp", "headers": []}
    with anyio.fail_after(5):
        await CloseConnections(app, drain)(scope, receive, send)
    return sent


_WHOLE = {"type": "http.request", "body": b"", "more_body": False}
_PART = {"type": "http.request", "body": b"1", "more_body": True}


def test_the_end_of_the_drain_ends_a_stream_and_nothing_more_is_sent_on_it():
    async def forever(scope, receive, send):
        async def chunks():
            yield b"a"
            await anyio.sleep_forever()

        await StreamingResponse(chunks())(scope, receive, send)
        await send({"type": "http.response.start", "status": 200})  # the sse transport does it

    start, first, last = asyncio.run(_exchange(forever, messages=[_WHOLE]))
    assert (start["status"], first["body"]) == (200, b"a")
    assert last == {"type": "http.response.body", "body": b"", "more_body": False}


@pytest.mark.parametrize("before", [False, True])
def test_a_request_without_its_whole_body_is_answered_503_at_the_end_of_the_drain(before):
    async def raises(scope, receive, send):
        while (await receive())["type"] != "http.disconnect":
            pass
        raise RuntimeError("the client left")

    async def never(scope, receive, send):
        raise AssertionError("a call that did not arrive whole")

    body = RequestBody(never, paths=["/mcp"], max_bytes=10, seconds=0)
    for app in (raises, body):
        start, text = asyncio.run(_exchange(app, "POST", [_PART], before))
        assert (start["status"], text["body"]) == (503, b"the server is stopping")


def test_the_end_of_the_drain_leaves_a_call_to_its_answer():
    """The whole request arrived: its wait for the client to leave is not interrupted, and what
    it raises is raised."""

    async def call(scope, receive, send):
        await receive()
        left = asyncio.ensure_future(receive())
        await asyncio.sleep(0.3)
        assert not left.done(), "nobody said that the client left"
        left.cancel()
        await send({"type": "http.response.start", "status": 200})
        await send({"type": "http.response.body", "body": b"42"})

    async def fails(scope, receive, send):
        raise RuntimeError("a defect")

    sent = asyncio.run(_exchange(call, "POST", [_WHOLE]))
    assert [m.get("status", m.get("body")) for m in sent] == [200, b"42"]
    with pytest.raises(RuntimeError, match="a defect"):
        asyncio.run(_exchange(fails))


@pytest.fixture
def _event_streams_untouched(monkeypatch):
    """uvicorn's handle_exit, as sse-starlette replaces it, marks every event stream of the
    process to end: a test that calls it must not end the streams of the tests after it."""
    from sse_starlette.sse import AppStatus

    monkeypatch.setattr(AppStatus, "should_exit", False)
    monkeypatch.setattr(AppStatus, "enable_automatic_graceful_drain", False)


def _server_object(force=None, handling=None, delay=30.0):
    async def app(scope, receive, send):
        """Nothing is served."""

    config = uvicorn.Config(app, host="127.0.0.1", port=0, lifespan="off", log_config=None)
    return _Server(config, Drain(), delay, force, handling)


@pytest.mark.usefixtures("_event_streams_untouched")
def test_ctrl_c_stops_at_once_without_the_delay():
    server = _server_object(delay=30)
    server.handle_exit(signal.SIGINT, None)
    assert server.should_exit and not server._drain.closing() and server._drain.signalled


@pytest.mark.usefixtures("_event_streams_untouched")
def test_sigterm_without_a_delay_closes_connections_and_stops_at_once():
    server = _server_object(delay=0)
    server.handle_exit(signal.SIGTERM, None)
    assert server._drain.closing()
    _until(lambda: server.should_exit, seconds=5)


@pytest.mark.usefixtures("_event_streams_untouched")
def test_sigterm_serves_the_delay_then_stops_and_a_second_one_stops_at_once():
    from sse_starlette.sse import AppStatus

    server = _server_object(delay=0.3)
    server.handle_exit(signal.SIGTERM, None)
    assert server._drain.closing() and not server.should_exit
    _until(lambda: server.should_exit, seconds=5)
    later = _server_object(delay=1)
    later.handle_exit(signal.SIGTERM, None)
    later.handle_exit(signal.SIGTERM, None)
    assert later.should_exit
    _until(
        lambda: (
            not [
                t for t in threading.enumerate() if getattr(t, "_target", None) == later._stop_later
            ]
        ),
        seconds=5,
    )
    assert not AppStatus.should_exit


@pytest.mark.usefixtures("_event_streams_untouched")
def test_a_stop_at_once_is_forced_once_and_uvicorn_is_never_told_to_skip_the_shutdown():
    forced = []
    server = _server_object(forced.append)
    for _ in range(3):
        server.handle_exit(signal.SIGINT, None)
    _until(lambda: forced, seconds=5)
    assert forced == [signal.SIGINT]
    assert server.should_exit and not server.force_exit


def test_event_streams_are_kept_on_sigterm(monkeypatch):
    from sse_starlette.sse import AppStatus

    monkeypatch.setattr(AppStatus, "enable_automatic_graceful_drain", True)
    _keep_event_streams_on_sigterm()
    assert AppStatus.enable_automatic_graceful_drain is False


def test_the_streams_of_sse_end_once_no_message_was_handled_for_a_moment():
    handling = Handling()
    server = _server_object(handling=handling)
    ended = []

    async def message(_ctx):
        await asyncio.sleep(0.4)
        ended.append(time.monotonic())
        raise ValueError("counted down all the same")

    async def go():
        async def call():
            with pytest.raises(ValueError):
                await handling(None, message)

        running = asyncio.create_task(call())
        await asyncio.sleep(0)
        assert handling.count == 1
        await server._end_idle()
        assert time.monotonic() - ended[0] >= 0.35
        await running

    asyncio.run(go())
    assert handling.count == 0 and server._drain._finished


def test_a_message_under_way_is_waited_for_until_a_deadline():
    handling = Handling()
    handling.count = 1
    started = time.monotonic()
    handling.settle(started + 0.1)
    assert 0.09 <= time.monotonic() - started < 2
    handling.count = 0
    handling.settle(started + 60)
    assert time.monotonic() - started < 2


def test_the_shutdown_of_the_server_ends_what_carries_no_call():
    server = _server_object()

    async def go():
        server.should_exit = True
        await server._serve()
        await server.shutdown()

    asyncio.run(go())
    assert server._drain._finished
    server._drain.finish()  # a second end changes nothing
    assert server._drain._finished


def test_a_signal_over_stdio_stops_once_then_ends_the_process(monkeypatch):
    """The stop runs in a thread; a second signal starts no other one; the last one is the
    process's own, given back to the system."""
    kept = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}
    release, ends, killed, raised = threading.Event(), [], [], []

    def end():
        ends.append(threading.current_thread().name)
        return release.wait(5)

    monkeypatch.setattr(os, "kill", lambda pid, sig: killed.append((pid, sig)))
    monkeypatch.setattr(signal, "raise_signal", raised.append)
    stop = StdioStop(end)
    try:
        stop.install()
        assert signal.getsignal(signal.SIGINT) == stop.on_signal
        stop.on_signal(signal.SIGTERM, None)
        stop.on_signal(signal.SIGTERM, None)
        release.set()
        _until(lambda: killed, seconds=5)
        assert (ends, killed) == (["mcp-stop"], [(os.getpid(), signal.SIGTERM)])
        assert raised == []
        stop.on_signal(signal.SIGTERM, None)
        assert raised == [signal.SIGTERM]
        assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL
    finally:
        for sig, handler in kept.items():
            signal.signal(sig, handler)


def test_a_stop_that_ends_the_process_by_itself_raises_no_signal(monkeypatch):
    monkeypatch.setattr(os, "kill", None)
    stop = StdioStop(lambda: False)
    stop._stop(signal.SIGTERM)
    assert not stop._ended


def test_a_port_taken_is_refused_before_anything_is_served():
    taken = reserve_port(0)
    try:
        with pytest.raises(OSError):
            reserve_port(taken.getsockname()[1])
    finally:
        taken.close()
