"""akko_mcp_atlas.middleware: per-request JWT verification and ContextVar propagation (pure ASGI).

Proves the identity set by the middleware IS visible in the endpoint (the
BaseHTTPMiddleware separate-task trap is avoided), and the strict mode (401)."""

import ipaddress

import pytest
from mcp.server.auth.middleware.bearer_auth import authorization_context
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from akko_mcp_atlas.auth import Principal, TokenVerdict
from akko_mcp_atlas.extensions import Extension, Refusal
from akko_mcp_atlas.identity import current_bearer, current_subject
from akko_mcp_atlas.metrics import Metrics
from akko_mcp_atlas.middleware import AuthIdentityMiddleware, client_address


class _FakeAuth:
    def __init__(self, principal):
        self._p = principal
        self.seen_headers = None

    def verify(self, headers):
        self.seen_headers = headers
        return self._p


def _client(auth_provider, require_auth=False, **keywords):
    async def whoami(_request):
        # read INSIDE the request
        return JSONResponse({"subject": current_subject(), "bearer": current_bearer()})

    app = Starlette(routes=[Route("/whoami", whoami)])
    app.add_middleware(
        AuthIdentityMiddleware,
        auth_provider=auth_provider,
        require_auth=require_auth,
        trusted_proxies=keywords.get("trusted_proxies", ()),
    )
    return TestClient(app, client=keywords.get("peer", ("testclient", 50000)))


def test_no_provider_subject_is_none():
    assert _client(None).get("/whoami").json()["subject"] is None


def test_provider_principal_visible_in_endpoint():
    # the point: the ContextVar set by the pure ASGI middleware reaches the endpoint
    assert (
        _client(_FakeAuth(Principal(subject="carol"))).get("/whoami").json()["subject"] == "carol"
    )


def test_provider_receives_request_headers():
    auth = _FakeAuth(Principal(subject="x"))
    _client(auth).get("/whoami", headers={"Authorization": "Bearer tok"})
    assert auth.seen_headers.get("authorization") == "Bearer tok"


def test_require_auth_rejects_unauthenticated_401():
    r = _client(_FakeAuth(None), require_auth=True).get("/whoami")
    assert r.status_code == 401 and r.json()["error"] == "unauthenticated"


def test_require_auth_passes_when_authenticated():
    r = _client(_FakeAuth(Principal(subject="bob")), require_auth=True).get("/whoami")
    assert r.status_code == 200 and r.json()["subject"] == "bob"


def test_contextvar_is_reset_after_request():
    _client(_FakeAuth(Principal(subject="x"))).get("/whoami")
    assert current_subject() is None  # cleared after the request (no leak)


def test_the_sdk_is_told_who_asks_never_with_which_token():
    seen = []

    async def whoami(request):
        seen.append(request.scope.get("user"))
        return JSONResponse({})

    for principal in (Principal(subject="alice", client_id="desk"), None):
        app = Starlette(routes=[Route("/whoami", whoami)])
        app.add_middleware(AuthIdentityMiddleware, auth_provider=_FakeAuth(principal))
        TestClient(app).get("/whoami", headers={"Authorization": "Bearer eyJ.raw"})
    owner, nobody = seen
    assert authorization_context(owner) == {
        "client_id": "desk",
        "issuer": None,
        "subject": "alice",
    }
    assert "eyJ.raw" not in repr(vars(owner)) and nobody is None


def test_the_bearer_is_bound_only_once_verified_and_cleared_afterwards():
    """The ``jwt`` mode exchanges the bound bearer for a token for Atlas: a token the provider
    did not verify is never bound, so it never reaches the identity provider."""
    headers = {"Authorization": "Bearer eyJ.raw"}
    verified = _client(_FakeAuth(Principal(subject="alice"))).get("/whoami", headers=headers)
    assert verified.json() == {"subject": "alice", "bearer": "eyJ.raw"}
    forged = _client(_FakeAuth(None)).get("/whoami", headers=headers)
    assert forged.json() == {"subject": None, "bearer": None}
    assert current_bearer() is None


def test_non_http_scope_passes_through():
    import anyio

    events = []

    async def downstream(scope, receive, send):
        events.append(scope["type"])

    mw = AuthIdentityMiddleware(downstream, auth_provider=_FakeAuth(Principal(subject="x")))
    anyio.run(mw, {"type": "lifespan"}, None, None)
    assert events == ["lifespan"]  # non-http passes through without touching identity


# ---- request id: assigned or honoured, echoed, visible inside the request ----

from akko_mcp_atlas.audit import current_request_id  # noqa: E402

# The gateway in front of the server, listed in MCP_TRUSTED_PROXIES, and its address.
_EDGE_NETWORKS = (ipaddress.ip_network("10.0.0.0/8"),)
_EDGE = ("10.0.0.5", 50000)


def _client_with_request_id(auth_provider=None, *, peer=_EDGE, trusted=_EDGE_NETWORKS):
    async def whoami(_request):
        return JSONResponse({"request_id": current_request_id()})

    app = Starlette(routes=[Route("/whoami", whoami)])
    app.add_middleware(AuthIdentityMiddleware, auth_provider=auth_provider, trusted_proxies=trusted)
    return TestClient(app, client=peer)


def test_request_id_is_honoured_when_the_edge_sends_one():
    r = _client_with_request_id().get("/whoami", headers={"X-Request-Id": "edge-42"})
    assert r.json()["request_id"] == "edge-42"
    assert r.headers["x-request-id"] == "edge-42"


@pytest.mark.parametrize(
    "peer, trusted",
    [
        (("198.51.100.9", 1), _EDGE_NETWORKS),  # a client outside the trusted proxies
        (_EDGE, ()),  # no trusted proxy at all
        (("testclient", 1), _EDGE_NETWORKS),  # a peer that is no address
    ],
)
def test_a_request_id_from_a_client_that_is_no_trusted_proxy_is_replaced(peer, trusted):
    """The id goes into the audit line and to Atlas: a client never chooses it, as it never
    chooses the trace of the gateway (the same rule as for traceparent)."""
    r = _client_with_request_id(peer=peer, trusted=trusted).get(
        "/whoami", headers={"X-Request-Id": "chosen-by-the-client"}
    )
    rid = r.json()["request_id"]
    assert rid != "chosen-by-the-client" and len(rid) == 32
    assert r.headers["x-request-id"] == rid


def test_request_id_is_generated_and_echoed_otherwise():
    r = _client_with_request_id().get("/whoami")
    generated = r.json()["request_id"]
    assert generated and len(generated) >= 16
    assert r.headers["x-request-id"] == generated


def test_request_id_is_on_the_401_too():
    r = _client(_FakeAuth(None), require_auth=True, trusted_proxies=_EDGE_NETWORKS, peer=_EDGE).get(
        "/whoami", headers={"X-Request-Id": "edge-7"}
    )
    assert r.status_code == 401 and r.headers["x-request-id"] == "edge-7"


def test_request_id_is_cleared_after_request():
    _client_with_request_id().get("/whoami", headers={"X-Request-Id": "edge-1"})
    assert current_request_id() is None


def test_a_request_id_that_is_no_plain_token_is_replaced():
    """The id is written in every line of the audit and the log: an id carrying a comma, a
    space or a line of its own would forge a field. Only a plain token is honoured."""
    for bad in ("a,b", "x" * 129, "tool=get_entity, request_id=forged", "a b", "a\nb"):
        r = _client_with_request_id().get("/whoami", headers={"X-Request-Id": bad})
        rid = r.json()["request_id"]
        assert rid != bad and len(rid) == 32 and r.headers["x-request-id"] == rid
    for good in ("edge-42", "0f6e.A_b:c", "x" * 128):
        r = _client_with_request_id().get("/whoami", headers={"X-Request-Id": good})
        assert r.json()["request_id"] == good


# ---- a clear refusal, and where to get a token (RFC 9728)


def test_a_refusal_says_what_the_client_should_send():
    client = _client(_FakeAuth(None), require_auth=True)
    no_token = client.get("/whoami")
    assert no_token.json()["message"].startswith("this server requires a bearer token")
    bad = client.get("/whoami", headers={"Authorization": "Bearer eyJ.forged"})
    assert bad.status_code == 401
    assert "invalid, expired, or not issued for this server" in bad.json()["message"]
    assert "eyJ.forged" not in bad.text


def test_protected_resource_metadata_names_the_server_and_its_provider():
    from akko_mcp_atlas.middleware import protected_resource

    assert protected_resource("", "https://idp") == ({}, "")
    paths, url = protected_resource("https://mcp.example.com/mcp", "https://idp/realms/r")
    doc = {
        "resource": "https://mcp.example.com/mcp",
        "authorization_servers": ["https://idp/realms/r"],
        "bearer_methods_supported": ["header"],
    }
    assert paths == {
        "/.well-known/oauth-protected-resource": doc,
        "/.well-known/oauth-protected-resource/mcp": doc,
    }
    assert url == "https://mcp.example.com/.well-known/oauth-protected-resource/mcp"
    root, root_url = protected_resource("https://mcp.example.com/", "")
    assert list(root) == ["/.well-known/oauth-protected-resource"]
    assert root["/.well-known/oauth-protected-resource"]["authorization_servers"] == []
    assert root_url == "https://mcp.example.com/.well-known/oauth-protected-resource"


def test_the_core_serves_its_metadata_and_points_to_it_in_the_challenge():
    from akko_mcp_atlas.middleware import protected_resource

    async def ok(_request):
        return JSONResponse({})

    paths, url = protected_resource("https://mcp.example.com/mcp", "https://idp")
    app = Starlette(routes=[Route("/mcp", ok, methods=["POST"])])
    app.add_middleware(
        AuthIdentityMiddleware,
        auth_provider=_FakeAuth(None),
        require_auth=True,
        documents=paths,
        metadata_url=url,
    )
    client = TestClient(app)
    meta = client.get("/.well-known/oauth-protected-resource/mcp")
    assert meta.status_code == 200 and meta.json()["resource"] == "https://mcp.example.com/mcp"
    assert client.post("/mcp").headers["www-authenticate"] == f'Bearer resource_metadata="{url}"'
    bad = client.post("/mcp", headers={"Authorization": "Bearer x"})
    assert bad.headers["www-authenticate"] == (
        f'Bearer resource_metadata="{url}", error="invalid_token"'
    )


def test_an_extensions_challenge_and_documents_take_precedence_over_the_cores():
    from akko_mcp_atlas.extensions import Extension, Refusal

    class _Ext(Extension):
        def public_documents(self):
            return {"/.well-known/oauth-protected-resource": {"resource": "theirs"}}

        def challenge(self, refusal):
            return 'Bearer realm="theirs"'

        def after_auth(self, admission):
            return Refusal("blocked", status=403)

    async def ok(_request):
        return JSONResponse({})

    app = Starlette(routes=[Route("/mcp", ok)])
    app.add_middleware(
        AuthIdentityMiddleware,
        auth_provider=_FakeAuth(None),
        require_auth=True,
        extensions=[_Ext()],
        documents={"/.well-known/oauth-protected-resource": {"resource": "core"}},
        metadata_url="https://mcp/.well-known/oauth-protected-resource",
    )
    client = TestClient(app)
    assert client.get("/.well-known/oauth-protected-resource").json() == {"resource": "theirs"}
    assert client.get("/mcp").headers["www-authenticate"] == 'Bearer realm="theirs"'


def test_the_core_challenges_only_its_own_refusal():
    from akko_mcp_atlas.extensions import Extension, Refusal

    class _Blocks(Extension):
        def after_auth(self, admission):
            return Refusal("blocked", status=403)

    async def ok(_request):
        return JSONResponse({})

    app = Starlette(routes=[Route("/mcp", ok)])
    app.add_middleware(
        AuthIdentityMiddleware,
        auth_provider=_FakeAuth(Principal(subject="u")),
        require_auth=True,
        extensions=[_Blocks()],
        metadata_url="https://mcp/.well-known/oauth-protected-resource",
    )
    refused = TestClient(app).get("/mcp")
    assert refused.status_code == 403 and "www-authenticate" not in refused.headers
    assert refused.json() == {"error": "blocked"}


# ---- every refusal leaves one line and one count, by a stable reason


class _Recorder:
    """An audit sink that keeps the lines, or one that fails."""

    def __init__(self, fails=False):
        self.events, self._fails = [], fails

    def record(self, event):
        if self._fails:
            raise OSError("the disk is full")
        self.events.append(event)


def _door(answer_status=200, **keywords):
    """The door in front of a transport that answers ``answer_status``."""

    async def transport(scope, receive, send):
        await send({"type": "http.response.start", "status": answer_status, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    return AuthIdentityMiddleware(transport, **keywords)


def _refusals(metrics):
    return {
        sample.labels["reason"]: sample.value
        for family in metrics.registry.collect()
        if family.name == "mcp_atlas_request_refusals"
        for sample in family.samples
        if sample.name.endswith("_total")
    }


def test_a_refusal_at_the_door_is_audited_and_counted_without_the_token():
    audit, metrics = _Recorder(), Metrics()
    client = TestClient(
        _door(
            auth_provider=_FakeAuth(None),
            require_auth=True,
            audit=audit,
            metrics=metrics,
            trusted_proxies=(ipaddress.ip_network("192.0.2.0/24"),),
        ),
        client=("192.0.2.7", 1234),
    )
    client.post("/mcp")
    client.post("/mcp", headers={"Authorization": "Bearer eyJ.forged", "X-Request-Id": "r-2"})
    lines = [event.as_dict() for event in audit.events]
    assert [(line["reason"], line["status"]) for line in lines] == [
        ("missing_token", 401),
        ("invalid_token", 401),
    ]
    assert lines[1]["request_id"] == "r-2" and lines[1]["client_ip"] == "192.0.2.7"
    assert "eyJ.forged" not in str(lines)
    assert _refusals(metrics) == {"missing_token": 1.0, "invalid_token": 1.0}


def test_a_provider_that_says_why_gives_its_reason_to_the_line():
    """A provider with ``check`` (the JWKS one) names the reason: an expired token is said
    so; ``check_async`` is preferred when the provider has it."""

    class _Checking:
        def check(self, headers):
            return TokenVerdict(None, "token_expired")

    class _Async(_Checking):
        async def check_async(self, headers):
            return TokenVerdict(Principal(subject="alice"))

    audit = _Recorder()
    client = TestClient(_door(auth_provider=_Checking(), require_auth=True, audit=audit))
    assert client.post("/mcp", headers={"Authorization": "Bearer old"}).status_code == 401
    assert audit.events[0].reason == "token_expired"
    client = TestClient(_door(auth_provider=_Async(), require_auth=True, audit=audit))
    assert client.post("/mcp", headers={"Authorization": "Bearer t"}).status_code == 200


def test_a_failing_audit_never_changes_the_refusal(caplog):
    client = TestClient(_door(auth_provider=None, require_auth=True, audit=_Recorder(fails=True)))
    assert client.post("/mcp").status_code == 401
    assert "the audit line of a refusal was not written: OSError" in caplog.text


@pytest.mark.parametrize(
    "status, headers, query, reason",
    [
        (404, {"Mcp-Session-Id": "gone"}, "", "session_invalid"),
        (404, {}, "session_id=gone", "session_invalid"),
        (404, {}, "", "not_found"),
        (413, {}, "", "payload_too_large"),
        (421, {}, "", "host_not_allowed"),
        (418, {}, "", "transport_refused"),
    ],
)
def test_what_the_transport_refuses_behind_the_door_is_audited_by_its_status(
    status, headers, query, reason
):
    audit, metrics = _Recorder(), Metrics()
    principal = Principal(subject="alice", client_id="desk")
    client = TestClient(
        _door(status, auth_provider=_FakeAuth(principal), audit=audit, metrics=metrics)
    )
    path = f"/mcp?{query}" if query else "/mcp"
    assert client.post(path, headers={"Authorization": "Bearer t", **headers}).status_code == status
    (line,) = [event.as_dict() for event in audit.events]
    assert (line["reason"], line["status"], line["subject"], line["client_id"]) == (
        reason,
        status,
        "alice",
        "desk",
    )
    assert _refusals(metrics) == {reason: 1.0}


def test_an_answer_the_transport_gives_is_no_refusal():
    audit = _Recorder()
    for status in (200, 202, 500):
        TestClient(_door(status, audit=audit)).post("/mcp")
    assert audit.events == []


@pytest.mark.parametrize(
    "reason, kept", [("quota", "quota"), ("Not A Code!", "extension_refused"), ("x" * 41, None)]
)
def test_an_extensions_refusal_is_kept_as_a_short_word_or_counted_as_one(reason, kept):
    class _No(Extension):
        def after_auth(self, admission):
            return Refusal(reason, status=403)

    audit = _Recorder()
    client = TestClient(_door(auth_provider=None, extensions=[_No()], audit=audit))
    answer = client.post("/mcp")
    assert (answer.status_code, answer.headers["x-reason"]) == (403, reason)
    assert audit.events[0].reason == (kept or "extension_refused")


def test_an_extension_that_refuses_as_the_core_would_is_audited_as_the_core_would():
    """A request the door let through unverified, refused by an extension as
    ``unauthenticated``: its line says why, as the core's own refusal does."""

    class _Strict(Extension):
        def after_auth(self, admission):
            if admission.principal is None:
                return Refusal("unauthenticated")
            return None

    audit = _Recorder()
    client = TestClient(_door(auth_provider=_FakeAuth(None), extensions=[_Strict()], audit=audit))
    client.post("/mcp")
    client.post("/mcp", headers={"Authorization": "Bearer forged"})
    assert [event.reason for event in audit.events] == ["missing_token", "invalid_token"]


# ---- the client's address, read behind the trusted proxies only


_PROXIES = (ipaddress.ip_network("10.0.0.0/8"), ipaddress.ip_network("fd00::/8"))


def _scope(peer, *forwarded):
    headers = [(b"x-forwarded-for", value.encode()) for value in forwarded]
    return {"client": (peer, 1), "headers": headers}


@pytest.mark.parametrize(
    "scope, address",
    [
        (_scope("203.0.113.9", "198.51.100.1"), "203.0.113.9"),  # a client's own header
        (_scope("10.0.0.2", "198.51.100.1"), "198.51.100.1"),
        (_scope("10.0.0.2", "198.51.100.1, 10.0.0.3"), "198.51.100.1"),
        (_scope("10.0.0.2", "198.51.100.1", "10.0.0.3"), "198.51.100.1"),
        (_scope("10.0.0.2", "forged, 198.51.100.1"), "198.51.100.1"),
        (_scope("10.0.0.2", "198.51.100.1, not-an-address"), "10.0.0.2"),
        (_scope("10.0.0.2", "10.0.0.4, 10.0.0.3"), "10.0.0.4"),
        (_scope("10.0.0.2"), "10.0.0.2"),
        (_scope("not-an-ip", "198.51.100.1"), "not-an-ip"),
        ({"headers": []}, ""),
        ({"client": None}, ""),
    ],
)
def test_the_address_of_the_client_is_read_from_the_right_past_the_trusted_proxies(scope, address):
    assert client_address(scope, _PROXIES) == address


def test_without_trusted_proxies_the_peer_is_the_client():
    assert client_address(_scope("10.0.0.2", "198.51.100.1")) == "10.0.0.2"
