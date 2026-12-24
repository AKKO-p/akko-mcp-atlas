"""build_server assembly and the health endpoints: /health never asks Atlas, /ready asks
``GET /api/atlas/admin/status`` of each address in turn and answers a stable code."""

import asyncio
import json
import logging
import ssl
from dataclasses import replace

import httpx
import pytest
from starlette.testclient import TestClient

from akko_mcp_atlas.atlas.client import USER_AGENT, AtlasClient
from akko_mcp_atlas.audit import InMemoryAudit, note
from akko_mcp_atlas.config import BUILTIN_TOOLS
from akko_mcp_atlas.health import (
    READINESS_CODES,
    LoopWatch,
    NotReady,
    ReadinessProbe,
    build_health_app,
    ping_atlas,
    readiness_code,
)
from akko_mcp_atlas.metrics import Metrics
from akko_mcp_atlas.server import build_server, guidance_for
from tests.atlas_double import TABLE_GUID, FakeAtlas, header
from tests.tool_doubles import FakeMCP, core_config, settings

_CFG = core_config(server_name="atlas-mcp")


def _build(config=_CFG, **kw):
    kw.setdefault("mcp_factory", lambda name, **_: FakeMCP())
    kw.setdefault("transport", FakeAtlas())
    return build_server(config, settings=kw.pop("settings", None) or settings(), **kw)


# ---- build_server


def test_build_server_returns_mcp_and_client():
    """An injected FakeMCP factory tests the assembly without depending on an SDK version."""
    mcp, client = _build()
    assert set(mcp.tools) == set(BUILTIN_TOOLS)
    assert isinstance(client, AtlasClient)


def test_build_server_applies_extra_registrars():
    """The extension point: a product adds its tools without touching the core."""

    def registrar(mcp, client):
        @mcp.tool()
        def outil_maison() -> str:
            return "ok"

    mcp, _ = _build(extra_tool_registrars=[registrar])
    assert len(mcp.tools) == len(BUILTIN_TOOLS) + 1
    assert "outil_maison" in mcp.tools


def test_build_server_passes_server_name_to_factory():
    seen = {}

    def factory(name, instructions=None):
        seen["name"] = name
        return FakeMCP()

    _build(mcp_factory=factory)
    assert seen["name"] == "atlas-mcp"


def test_service_mode_is_announced_to_every_host_in_the_initialization_instructions():
    """Chosen explicitly, ``service`` mode still tells every host that Atlas sees one
    identity for every caller, and that no caller is verified when the door is off."""
    seen = {}

    def factory(name, instructions=None):
        seen["instructions"] = instructions
        return FakeMCP()

    _build(mcp_factory=factory)
    text = seen["instructions"]
    assert text.startswith("WARNING")
    assert "ATLAS_IDENTITY_MODE=service" in text and "one service account" in text
    # The account is named to the administrator (the log, --check), never to a host.
    assert "svc" not in text
    assert "MCP_AUTH_ENABLED=false" in text


def test_a_mode_that_runs_as_the_caller_warns_of_nothing():
    seen = {}

    def factory(*args, **kwargs):
        seen["call"] = (args, kwargs)
        return FakeMCP()

    class _Exchange:
        def describe(self):
            return []

    jwt_cfg = replace(
        _CFG,
        identity_mode="jwt",
        auth_enabled=True,
        auth_required=True,
        call_timeout_seconds=120.0,
        jwks_url="https://idp.example/jwks",
        oidc_issuer="https://idp.example",
        oidc_audience="mcp",
    )
    jwt_settings = settings(ATLAS_IDENTITY_MODE="jwt", ATLAS_USER=None, ATLAS_PASSWORD=None)
    _build(jwt_cfg, settings=jwt_settings, mcp_factory=factory, exchange=_Exchange())
    assert seen["call"] == (("atlas-mcp",), {"instructions": guidance_for(jwt_cfg)})


def test_a_setting_no_server_can_serve_refuses_to_build():
    for over in ({"call_timeout_seconds": -5.0}, {"max_concurrent_calls": 0}):
        with pytest.raises(ValueError, match="MCP_"):
            _build(replace(_CFG, **over))


def test_the_names_an_audit_line_keeps_reach_the_tools_and_a_plugin():
    """MCP_AUDIT_MAX_NAMES set to 1: the record of a built-in tool and of a plugin's tool keep
    one name and count the others."""
    found = [header(f"guid-{n}", "hive_table", f"s.t{n}@cm", f"t{n}") for n in range(3)]
    atlas = FakeAtlas({"/v2/search/basic": {"entities": found, "approximateCount": 3}})

    def registrar(mcp, client):
        @mcp.tool()
        def plugin_entities() -> str:
            note(entities=[TABLE_GUID, "g2", "g3"])
            return "ok"

    audit = InMemoryAudit()
    mcp, _ = _build(
        replace(_CFG, audit_max_names=1),
        extra_tool_registrars=[registrar],
        transport=atlas,
        audit=audit,
    )
    mcp.tools["search_entities"](query="orders")
    mcp.tools["plugin_entities"]()
    built_in, plugin = (e.call for e in audit.events)
    assert (built_in.entities, built_in.entities_cut) == (["guid-0"], 2)
    assert (plugin.entities, plugin.entities_cut) == ([TABLE_GUID], 2)


def test_the_metrics_of_the_server_count_its_requests_to_atlas():
    """build_server gives the client the metrics' observer: each request to Atlas is counted
    by outcome, with its latency."""
    metrics = Metrics()
    mcp, client = _build(metrics=metrics)
    assert json.loads(mcp.tools["get_server_info"]())["atlas_version"]
    assert json.loads(mcp.tools["get_entity"](guid="unknown-guid"))["error"]
    sample = metrics.registry.get_sample_value
    assert sample("mcp_atlas_requests_total", {"outcome": "ok"}) == 1
    assert sample("mcp_atlas_requests_total", {"outcome": "not_found"}) == 1
    assert sample("mcp_atlas_request_duration_seconds_count") == 2
    assert client.answered_at is not None


# ---- /health and /ready


def _ready(*answers):
    """A ping that answers each of ``answers`` in turn: None ready, an exception raised."""
    answers = list(answers)

    def ping(timeout):
        answer = answers.pop(0)
        if answer is not None:
            raise answer

    return ping


def test_health_ok_always():
    app = build_health_app(_ready(OSError("never asked")))
    r = TestClient(app).get("/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


def test_health_answers_503_when_the_loop_of_the_tools_has_stalled():
    now = [0.0]
    watch = LoopWatch(stall_seconds=30, clock=lambda: now[0])
    client = TestClient(build_health_app(_ready(), watch=watch))
    assert client.get("/health").status_code == 200, "no beat yet: nothing is asked of it"
    watch.beat()
    now[0] = 30
    assert client.get("/health").status_code == 200
    now[0] = 31
    r = client.get("/health")
    assert r.status_code == 503 and r.json() == {"status": "error", "reason": "stalled"}
    watch.end()
    assert client.get("/health").status_code == 200, "a loop that ended is not stalled"


def test_ready_200_when_atlas_is_active():
    r = TestClient(build_health_app(_ready(None))).get("/ready")
    assert r.status_code == 200 and r.json() == {"status": "ready"}


def test_ready_503_when_atlas_is_down_says_a_code_never_the_exception():
    app = build_health_app(_ready(ConnectionRefusedError("atlas.internal:21443 refused")))
    r = TestClient(app).get("/ready")
    assert r.status_code == 503
    assert r.json() == {"status": "error", "reason": "atlas_unreachable"}
    assert "atlas.internal" not in r.text and "refused" not in r.text


def test_ready_logs_each_change_once_and_counts_every_probe(caplog):
    """The log says when the result changes, never at each probe; the counter counts every
    one by result."""
    metrics, blocked = Metrics(), [False]
    app = build_health_app(
        _ready(OSError("down"), OSError("down"), None),
        metrics,
        cache_seconds=0,
        audit_blocked=lambda: blocked[0],
    )
    client = TestClient(app)
    with caplog.at_level(logging.INFO, logger="akko_mcp_atlas.health"):
        codes = [client.get("/ready").json().get("reason") for _ in range(3)]
        blocked[0] = True
        audit = client.get("/ready")
        again = client.get("/ready")
    assert codes == ["atlas_unreachable", "atlas_unreachable", None]
    assert audit.status_code == 503 and audit.json()["reason"] == "audit_unavailable"
    assert again.json()["reason"] == "audit_unavailable"
    messages = [r.getMessage() for r in caplog.records]
    assert messages == [
        "not ready: atlas_unreachable (OSError: down)",
        "ready again after atlas_unreachable",
        "not ready: the audit cannot be written (MCP_AUDIT_REQUIRED=true)",
    ]
    sample = metrics.registry.get_sample_value
    assert sample("mcp_atlas_ready_checks_total", {"result": "atlas_unreachable"}) == 2
    assert sample("mcp_atlas_ready_checks_total", {"result": "ready"}) == 1
    assert sample("mcp_atlas_ready_checks_total", {"result": "audit_unavailable"}) == 2


def test_a_request_atlas_answered_for_a_tool_is_as_good_as_a_probe():
    """A server in use sends no probe: the last answer Atlas gave a tool proves it ready."""
    now, pings = [100.0], []

    class _Client:
        answered_at = None

    def ping(timeout):
        pings.append(now[0])
        raise OSError("down")

    client = _Client()
    probe = ReadinessProbe(ping, 1, 5, clock=lambda: now[0], keep_seconds=60, client=client)
    assert asyncio.run(probe.check())[0] == "atlas_unreachable"
    client.answered_at = 99.0  # before the failure: no proof
    now[0] = 106
    assert asyncio.run(probe.check())[0] == "atlas_unreachable"
    client.answered_at = 107.0
    now[0] = 108
    assert asyncio.run(probe.check()) == ("ready", None)
    now[0] = 107 + 60
    assert asyncio.run(probe.check())[0] == "atlas_unreachable", "the proof is kept its time"
    assert pings == [100, 106, 167]


def test_metrics_route_present_only_with_metrics():
    metrics = Metrics()
    r = TestClient(build_health_app(_ready(), metrics=metrics)).get("/metrics")
    assert r.status_code == 200 and "mcp_atlas_requests_total" in r.text
    assert TestClient(build_health_app(_ready())).get("/metrics").status_code == 404


# ---- the probe of Atlas: GET /api/atlas/admin/status of each address in turn


def _atlas(*answers, seen=None):
    """A transport that answers ``answers`` in turn (a response, or an exception raised)."""
    answers = list(answers)

    def handle(request):
        if seen is not None:
            seen.append(request)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    return httpx.MockTransport(handle)


_TWO = "https://a1.example:21443,https://a2.example:21443"


_ACTIVE = {"Status": "ACTIVE"}
_VERSION = {"Version": "2.1.0", "Name": "apache-atlas"}


def test_an_active_atlas_is_ready_asked_with_the_account():
    """The status, then the version, which needs the account where the status does not."""
    seen = []
    answers = (httpx.Response(200, json=_ACTIVE), httpx.Response(200, json=_VERSION))
    assert ping_atlas(settings(), 1.0, transport=_atlas(*answers, seen=seen)) is None
    status, version = seen
    assert str(status.url) == "https://atlas.example:21443/api/atlas/admin/status"
    assert str(version.url) == "https://atlas.example:21443/api/atlas/admin/version"
    for request in seen:
        assert request.headers["authorization"] == httpx.BasicAuth("svc", "pw")._auth_header
        assert request.headers["user-agent"] == USER_AGENT
        assert request.method == "GET"


def test_a_knox_token_goes_as_a_bearer_and_jwt_mode_sends_no_credentials():
    seen = []
    knox = settings(ATLAS_KNOX_TOKEN="t", ATLAS_USER=None, ATLAS_PASSWORD=None)
    answers = (httpx.Response(200, json=_ACTIVE), httpx.Response(200, json=_VERSION))
    ping_atlas(knox, 1.0, transport=_atlas(*answers, seen=seen))
    jwt = settings(ATLAS_IDENTITY_MODE="jwt", ATLAS_USER=None, ATLAS_PASSWORD=None)
    ping_atlas(
        jwt, 1.0, transport=_atlas(httpx.Response(200, json={"Status": "ACTIVE"}), seen=seen)
    )
    assert [r.headers["authorization"] for r in seen[:2]] == ["Bearer t", "Bearer t"]
    assert len(seen) == 3 and "authorization" not in seen[2].headers


def test_a_passive_atlas_sends_the_probe_to_the_next_address():
    seen = []
    two = settings(ATLAS_URL=_TWO)
    transport = _atlas(
        httpx.Response(200, json={"Status": "PASSIVE"}),
        httpx.Response(200, json=_ACTIVE),
        httpx.Response(200, json=_VERSION),
        seen=seen,
    )
    ping_atlas(two, 1.0, transport=transport)
    assert [r.url.host for r in seen] == ["a1.example", "a2.example", "a2.example"]
    with pytest.raises(NotReady) as passive:
        ping_atlas(settings(), 1.0, transport=_atlas(httpx.Response(200, json={"Status": ""})))
    assert passive.value.code == "atlas_passive" and "not active" in str(passive.value)


@pytest.mark.parametrize(
    ("env", "status", "outcome"),
    [
        ({}, 401, "atlas_auth_failed"),
        (
            {"ATLAS_KNOX_TOKEN": "t", "ATLAS_USER": None, "ATLAS_PASSWORD": None},
            403,
            "atlas_auth_failed",
        ),
        ({"ATLAS_IDENTITY_MODE": "jwt", "ATLAS_USER": None, "ATLAS_PASSWORD": None}, 401, None),
    ],
)
def test_an_atlas_that_asks_for_credentials(env, status, outcome):
    """The server's own account refused is a failure; in jwt mode, an Atlas that asks for
    credentials is reachable, and the probe can do no more without a caller."""
    transport = _atlas(httpx.Response(status))
    if outcome is None:
        assert ping_atlas(settings(**env), 1.0, transport=transport) is None
    else:
        with pytest.raises(NotReady) as refused:
            ping_atlas(settings(**env), 1.0, transport=transport)
        assert refused.value.code == outcome and str(status) in str(refused.value)


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(503),
        httpx.Response(302, headers={"location": "https://login.example/"}),
        httpx.Response(200, content=b"<html>not json</html>"),
        httpx.Response(200, json=["not", "a", "status"]),
    ],
)
def test_an_atlas_that_answers_no_status_is_unavailable(answer):
    with pytest.raises(NotReady) as failed:
        ping_atlas(settings(), 1.0, transport=_atlas(answer))
    assert failed.value.code == "atlas_unavailable"


def test_an_address_that_does_not_answer_gives_way_to_the_next():
    seen = []
    transport = _atlas(
        httpx.ConnectError("refused"),
        httpx.Response(200, json=_ACTIVE),
        httpx.Response(200, json=_VERSION),
        seen=seen,
    )
    ping_atlas(settings(ATLAS_URL=_TWO), 1.0, transport=transport)
    assert len(seen) == 3
    with pytest.raises(httpx.ReadTimeout):
        ping_atlas(settings(), 1.0, transport=_atlas(httpx.ReadTimeout("slow")))


def test_the_probe_goes_through_the_proxy_of_the_settings(monkeypatch):
    """Without a transport of the tests, the probe's client takes ATLAS_PROXY, never the
    proxy of the environment."""
    built = []
    real = httpx.Client

    def client(**options):
        built.append(dict(options))
        options.pop("proxy", None)
        answers = (httpx.Response(200, json=_ACTIVE), httpx.Response(200, json=_VERSION))
        return real(transport=_atlas(*answers), **options)

    monkeypatch.setattr(httpx, "Client", client)
    ping_atlas(settings(ATLAS_PROXY="http://proxy.example:3128"), 2.0)
    ping_atlas(settings(), 2.0)
    assert built[0]["proxy"] == "http://proxy.example:3128" and built[0]["trust_env"] is False
    assert "proxy" not in built[1]
    assert built[0]["follow_redirects"] is False and built[0]["timeout"] == 2.0


def test_no_address_at_all_is_unreachable():
    """An Atlas without address cannot be built by the settings; the probe still says why."""
    empty = replace(settings(), urls=())
    with pytest.raises(NotReady) as failed:
        ping_atlas(empty, 1.0, transport=_atlas())
    assert failed.value.code == "atlas_unreachable"


def test_each_failure_has_a_stable_code():
    tls = httpx.ConnectError("handshake")
    tls.__cause__ = ssl.SSLError("certificate verify failed")
    wrapped = RuntimeError("outer")
    wrapped.__context__ = ssl.SSLCertVerificationError("bad")
    codes = [
        readiness_code(NotReady("atlas_passive", "standby")),
        readiness_code(httpx.ReadTimeout("slow")),
        readiness_code(TimeoutError()),
        readiness_code(tls),
        readiness_code(wrapped),
        readiness_code(httpx.ConnectError("refused")),
        readiness_code(OSError("no route")),
        readiness_code(ValueError("odd")),
    ]
    assert codes == [
        "atlas_passive",
        "atlas_timeout",
        "atlas_timeout",
        "atlas_tls_failed",
        "atlas_tls_failed",
        "atlas_unreachable",
        "atlas_unreachable",
        "atlas_error",
    ]
    assert set(codes) <= set(READINESS_CODES)


def test_the_probe_of_the_built_server_reads_the_fake_atlas():
    """The status route of the fake Atlas is the one the probe asks."""
    atlas = FakeAtlas()
    ping_atlas(settings(), 1.0, transport=atlas)
    assert atlas.paths() == ["/api/atlas/admin/status", "/api/atlas/admin/version"]


# ---- a wrong password: the status answers anyone, the version does not


def test_a_wrong_password_on_an_atlas_whose_status_answers_anyone_is_not_ready():
    """Atlas's status answers without credentials: the version, which needs them, tells a
    wrong password, and its 401 holds the account."""
    from akko_mcp_atlas.atlas.account import AccountGuard

    guard = AccountGuard()
    seen = []
    transport = _atlas(httpx.Response(200, json=_ACTIVE), httpx.Response(401), seen=seen)
    with pytest.raises(NotReady) as refused:
        ping_atlas(settings(), 1.0, transport=transport, guard=guard)
    assert refused.value.code == "atlas_auth_failed" and "401" in str(refused.value)
    assert guard.held() > 0
    # Held: the next probe sends nothing, and answers the same code.
    with pytest.raises(NotReady) as held:
        ping_atlas(settings(), 1.0, transport=_atlas(seen=seen), guard=guard)
    assert held.value.code == "atlas_auth_failed" and len(seen) == 2


def test_a_403_of_the_version_is_refused_without_holding_the_account():
    from akko_mcp_atlas.atlas.account import AccountGuard

    guard = AccountGuard()
    transport = _atlas(httpx.Response(200, json=_ACTIVE), httpx.Response(403))
    with pytest.raises(NotReady) as refused:
        ping_atlas(settings(), 1.0, transport=transport, guard=guard)
    assert refused.value.code == "atlas_auth_failed" and guard.held() == 0.0


def test_a_403_of_the_version_releases_a_held_account():
    """Authenticated, then refused the version: the account itself is accepted."""
    from akko_mcp_atlas.atlas.account import AccountGuard

    now = [1000.0]
    guard = AccountGuard(clock=lambda: now[0])
    guard.refused(401)
    now[0] += 60.0
    transport = _atlas(httpx.Response(200, json=_ACTIVE), httpx.Response(403))
    with pytest.raises(NotReady) as refused:
        ping_atlas(settings(), 1.0, transport=transport, guard=guard)
    assert refused.value.code == "atlas_auth_failed" and guard.held() == 0.0


@pytest.mark.parametrize("status", [404, 503])
def test_a_version_that_does_not_answer_is_unavailable(status):
    transport = _atlas(httpx.Response(200, json=_ACTIVE), httpx.Response(status))
    with pytest.raises(NotReady) as failed:
        ping_atlas(settings(), 1.0, transport=transport)
    assert failed.value.code == "atlas_unavailable"


def test_a_version_served_releases_a_held_account():
    from akko_mcp_atlas.atlas.account import AccountGuard

    now = [1000.0]
    guard = AccountGuard(clock=lambda: now[0])
    guard.refused(401)
    now[0] += 60.0
    transport = _atlas(httpx.Response(200, json=_ACTIVE), httpx.Response(200, json=_VERSION))
    assert ping_atlas(settings(), 1.0, transport=transport, guard=guard) is None
    assert guard.held() == 0.0


def test_a_status_refused_holds_the_account_too():
    from akko_mcp_atlas.atlas.account import AccountGuard

    guard = AccountGuard()
    with pytest.raises(NotReady):
        ping_atlas(settings(), 1.0, transport=_atlas(httpx.Response(401)), guard=guard)
    assert guard.held() > 0


def test_the_built_server_holds_its_account_and_says_it_in_a_metric():
    """build_server gives its client a guard that sets mcp_atlas_account_held."""
    metrics = Metrics()
    _, client = _build(metrics=metrics)
    client.guard.refused(401)
    assert metrics.registry.get_sample_value("mcp_atlas_account_held") == 1.0
    client.guard.accepted()
    assert metrics.registry.get_sample_value("mcp_atlas_account_held") == 0.0
