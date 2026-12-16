"""The log output breaks under a real server: nobody reads stderr, or it is closed.

A container runtime that stalls, a node whose disk is full, a host over stdio that never reads
stderr: the pipe fills, and a server that wrote to it from its event loop would stop answering
while /health, on its own port, still said ok. What is checked in process here: /health
watches the loop that serves the tools, /ready says when a required audit cannot be written,
and the app's pulse lives as long as the app.
"""

from __future__ import annotations

import time

from akko_mcp_atlas.app import build_asgi_app
from akko_mcp_atlas.health import LoopWatch, build_health_app

# ---- /health watches the loop that serves the tools


def test_health_fails_once_the_loop_of_the_tools_stops_beating():
    from starlette.testclient import TestClient

    now = [0.0]
    watch = LoopWatch(30, clock=lambda: now[0])
    client = TestClient(build_health_app(object(), watch=watch))
    assert client.get("/health").status_code == 200, "a server that starts is alive"
    watch.beat()
    now[0] = 30.0
    assert client.get("/health").status_code == 200
    now[0] = 31.0
    answer = client.get("/health")
    assert (answer.status_code, answer.json()["reason"]) == (503, "stalled")
    watch.beat()
    assert client.get("/health").status_code == 200
    now[0] = 99.0
    watch.end()
    assert client.get("/health").status_code == 200, "a server that stops is not stalled"


def test_ready_says_that_a_required_audit_cannot_be_written(caplog):
    from starlette.testclient import TestClient

    blocked = [True]

    client = TestClient(build_health_app(lambda timeout: None, audit_blocked=lambda: blocked[0]))
    assert client.get("/ready").json() == {"status": "error", "reason": "audit_unavailable"}
    assert "the audit cannot be written" in caplog.text
    blocked[0] = False
    assert client.get("/ready").status_code == 200


def test_the_app_beats_while_it_lives(monkeypatch):
    from starlette.applications import Starlette
    from starlette.testclient import TestClient

    from tests.tool_doubles import core_config

    class _Mcp:
        def streamable_http_app(self, **_):
            return Starlette()

    monkeypatch.setattr("akko_mcp_atlas.app.PULSE_SECONDS", 0.01)
    beats = []
    app = build_asgi_app(core_config(), _Mcp(), auth_provider=None, pulse=lambda: beats.append(1))
    with TestClient(app):
        time.sleep(0.2)
    seen = len(beats)
    assert seen >= 3
    time.sleep(0.05)
    assert len(beats) == seen
