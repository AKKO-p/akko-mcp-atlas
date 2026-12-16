"""The runnable entrypoint: the identity guard sits on whichever transport is served.

This is the defect class the project exists to make impossible. The middleware
once lived only on the ``streamable-http`` branch while the default transport
was ``sse``; every call on the served transport then ran under the service
account. The guard must be mounted by the same code path for both, and a test
must say so for each.
"""

from __future__ import annotations

import contextlib
import contextvars
import dataclasses
import io
import os
from contextlib import redirect_stdout

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from akko_mcp_atlas.app import adds_tools, build_asgi_app, run_stdio, transports_supported
from akko_mcp_atlas.audit import InMemoryAudit
from akko_mcp_atlas.auth import Principal, TokenVerdict
from akko_mcp_atlas.config import Config
from akko_mcp_atlas.extensions import Extension, Refusal
from akko_mcp_atlas.identity import (
    current_bearer,
    current_principal,
    current_subject,
    set_current_bearer,
    set_current_principal,
)
from akko_mcp_atlas.middleware import AuthIdentityMiddleware
from tests.tool_doubles import core_config


def _config(transport: str) -> Config:
    return core_config(transport=transport, server_name="atlas-mcp", atlas_user="u")


class _FakeMCP:
    """Stands in for MCPServer: returns a bare ASGI app per transport and records which."""

    def __init__(self):
        self.served = None
        self.security = "unset"

    def sse_app(self, *, transport_security=None):
        self.served = "sse"
        self.security = transport_security
        return Starlette()

    def streamable_http_app(self, *, transport_security=None, stateless_http=False):
        self.served = "streamable-http"
        self.security = transport_security
        self.stateless = stateless_http
        return Starlette()


def _has_guard(app) -> bool:
    return any(m.cls is AuthIdentityMiddleware for m in getattr(app, "user_middleware", []))


def test_both_http_transports_are_guarded():
    for transport in ("sse", "streamable-http"):
        mcp = _FakeMCP()
        app = build_asgi_app(_config(transport), mcp, auth_provider=object())
        assert mcp.served == transport, "the wrong transport app was built"
        assert _has_guard(app), f"transport {transport!r} is served without the identity guard"


def test_supported_transports_are_the_two_http_ones_and_stdio():
    assert set(transports_supported()) == {"sse", "streamable-http", "stdio"}


def test_unknown_transport_is_refused_not_defaulted():
    """A typo in configuration must not silently pick a transport."""
    with pytest.raises(ValueError, match="websocket"):
        build_asgi_app(_config("websocket"), _FakeMCP(), auth_provider=None)


def test_strictness_follows_config():
    """require_auth on the middleware is the config's auth_required, nothing else."""
    cfg = _config("sse")
    strict = Config(**{**cfg.__dict__, "auth_required": True})
    app = build_asgi_app(strict, _FakeMCP(), auth_provider=object())
    layer = next(m for m in app.user_middleware if m.cls is AuthIdentityMiddleware)
    assert layer.kwargs.get("require_auth") is True


def test_entrypoint_imports_without_side_effects():
    """``python -m akko_mcp_atlas`` must be importable without starting anything.

    Importing the module proves every name the glue refers to exists; it must
    not open a port or touch Atlas, which is why ``main`` is only called under
    ``__main__``.
    """
    import importlib

    module = importlib.import_module("akko_mcp_atlas.__main__")
    assert callable(module.main)


# ---- stdio: a local host launches the server; the user's token comes from the environment


class _FakeStdioMCP:
    def __init__(self):
        self.ran_with = None
        self.subject_seen = "unset"

    def run(self, transport):
        self.ran_with = transport
        self.subject_seen = current_subject()
        self.bearer_seen = current_bearer()


class _Auth:
    def __init__(self, principal):
        self._p, self.seen = principal, None

    def verify(self, headers):
        self.seen = headers
        return self._p


class _Checking:
    """A provider that says why it refused a token (``check``), as the JWKS one does."""

    def __init__(self, verdict):
        self.verdict = verdict

    def check(self, headers):
        return self.verdict


@pytest.fixture(autouse=True)
def _unbound():
    """run_stdio binds the caller to the whole process: each test starts and ends unbound."""
    set_current_bearer(None)
    set_current_principal(None)
    yield
    set_current_bearer(None)
    set_current_principal(None)


def test_stdio_is_a_supported_transport():
    assert "stdio" in transports_supported()


def test_stdio_runs_the_server_over_stdio_with_the_token_from_the_environment():
    cfg = dataclasses.replace(_config("stdio"), auth_required=True, user_token="tok")
    mcp, provider = _FakeStdioMCP(), _Auth(Principal(subject="alice"))
    run_stdio(cfg, mcp, auth_provider=provider)
    assert mcp.ran_with == "stdio"
    assert provider.seen == {"authorization": "Bearer tok"}
    assert mcp.subject_seen == "alice", "the tools would not see the verified caller"


def test_stdio_binds_the_token_as_the_bearer_only_once_verified():
    """Over stdio the verified ``MCP_USER_TOKEN`` is the bearer the ``jwt`` mode exchanges;
    a token the provider refused is never bound."""
    cfg = dataclasses.replace(_config("stdio"), user_token="tok")
    verified = _FakeStdioMCP()
    run_stdio(cfg, verified, auth_provider=_Auth(Principal(subject="alice")))
    refused = _FakeStdioMCP()
    run_stdio(cfg, refused, auth_provider=_Auth(None))
    assert verified.bearer_seen == "tok" and refused.bearer_seen is None


def test_stdio_refuses_to_start_without_a_verified_identity_in_strict_mode():
    """The stdio equivalent of a 401: nothing served, and one ``refused`` line, status 0."""
    cfg = dataclasses.replace(_config("stdio"), auth_required=True, user_token="bad")
    mcp, audit = _FakeStdioMCP(), InMemoryAudit()
    with pytest.raises(PermissionError, match="MCP_USER_TOKEN"):
        run_stdio(cfg, mcp, auth_provider=_Auth(None), audit=audit)
    assert mcp.ran_with is None
    (line,) = [event.as_dict() for event in audit.events]
    assert (line["event"], line["reason"], line["status"]) == ("refused", "invalid_token", 0)
    assert line["subject"] == "" and len(line["request_id"]) == 32


def test_stdio_without_a_token_in_strict_mode_is_refused_as_missing():
    cfg = dataclasses.replace(_config("stdio"), auth_required=True)
    audit = InMemoryAudit()
    with pytest.raises(PermissionError):
        run_stdio(cfg, _FakeStdioMCP(), auth_provider=_Auth(Principal("x")), audit=audit)
    assert audit.events[0].reason == "missing_token"
    with pytest.raises(PermissionError):
        run_stdio(cfg, _FakeStdioMCP(), auth_provider=None)


def test_stdio_takes_the_providers_reason_when_it_says_one():
    """A provider with ``check`` says why a token was refused: the line keeps its reason;
    a verdict without one is ``invalid_token``."""
    cfg = dataclasses.replace(_config("stdio"), auth_required=True, user_token="old")
    for verdict, reason in (
        (TokenVerdict(None, "token_expired"), "token_expired"),
        (TokenVerdict(None), "invalid_token"),
    ):
        audit = InMemoryAudit()
        with pytest.raises(PermissionError):
            run_stdio(cfg, _FakeStdioMCP(), auth_provider=_Checking(verdict), audit=audit)
        assert audit.events[0].reason == reason
    mcp = _FakeStdioMCP()
    run_stdio(cfg, mcp, auth_provider=_Checking(TokenVerdict(Principal("alice"))))
    assert (mcp.subject_seen, mcp.bearer_seen) == ("alice", "old")


def test_stdio_without_auth_runs_as_the_service_account():
    mcp = _FakeStdioMCP()
    run_stdio(_config("stdio"), mcp, auth_provider=None)
    assert mcp.ran_with == "stdio" and mcp.subject_seen is None and mcp.bearer_seen is None


@pytest.mark.parametrize(
    "refusal, message, reason",
    [
        (Refusal("quota"), "admission refused: quota$", "quota"),
        (
            Refusal("quota", message="ask for more"),
            "admission refused: quota: ask for more",
            "quota",
        ),
        (Refusal("Not A Code!"), "admission refused: Not A Code!", "extension_refused"),
    ],
)
def test_stdio_admission_refusal_is_audited_and_never_serves(refusal, message, reason):
    """A guard that refuses the stdio caller stops the server before it serves: the line
    names the verified caller and the reason as the door keeps it."""

    class _No(Extension):
        def after_auth(self, admission):
            assert admission.stdio is True and admission.bearer == "tok"
            return refusal

    cfg = dataclasses.replace(_config("stdio"), user_token="tok")
    mcp, audit = _FakeStdioMCP(), InMemoryAudit()
    principal = Principal(subject="alice", client_id="desk")
    with pytest.raises(PermissionError, match=message):
        run_stdio(cfg, mcp, auth_provider=_Auth(principal), extensions=[_No()], audit=audit)
    assert mcp.ran_with is None
    line = audit.events[0].as_dict()
    assert (line["reason"], line["subject"], line["client_id"]) == (reason, "alice", "desk")


def test_stdio_a_refusal_before_the_token_is_looked_at_refuses_too():
    class _Before(Extension):
        def before_auth(self, admission):
            return Refusal("closed")

    with pytest.raises(PermissionError, match="closed"):
        run_stdio(_config("stdio"), _FakeStdioMCP(), auth_provider=None, extensions=[_Before()])


def test_stdio_admission_binds_what_a_guard_derived():
    seen = contextvars.ContextVar("seen", default=None)

    class _Binding(Extension):
        def after_auth(self, admission):
            admission.bind(seen, "derived")

    class _Mcp:
        def run(self, transport):
            self.value = (seen.get(), current_principal())

    mcp = _Mcp()
    contextvars.copy_context().run(
        run_stdio,
        _config("stdio"),
        mcp,
        auth_provider=None,
        extensions=[_Binding()],
    )
    assert mcp.value == ("derived", None)


def test_build_asgi_app_refuses_stdio():
    """stdio has no ASGI app; asking for one is a wiring error, not a fallback."""
    with pytest.raises(ValueError, match="stdio uses run_stdio"):
        build_asgi_app(_config("stdio"), _FakeMCP(), auth_provider=None)


# ---- command line: --version and --check must not start a server


def test_cli_version_prints_and_exits(capsys):
    from akko_mcp_atlas import __version__
    from akko_mcp_atlas.__main__ import parse_args

    with pytest.raises(SystemExit) as e:
        parse_args(["--version"])
    assert e.value.code == 0
    assert __version__ in capsys.readouterr().out


_JWT_ENV = {
    "ATLAS_URL": "https://atlas.example:31443",
    "ATLAS_IDENTITY_MODE": "jwt",
    "MCP_JWKS_URL": "https://idp/certs",
    "MCP_OIDC_ISSUER": "https://idp",
    "MCP_OIDC_AUDIENCE": "mcp-server",
    "ATLAS_TOKEN_EXCHANGE_URL": "https://idp/token",
    "ATLAS_TOKEN_EXCHANGE_CLIENT_ID": "mcp-server",
    "ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET": "exchange-secret",
    "ATLAS_TOKEN_EXCHANGE_AUDIENCE": "knox",
}


def _check(env: dict) -> tuple[int, str]:
    """``--check`` of the configuration ``env`` sets, alone: its code and what it printed."""
    from akko_mcp_atlas.__main__ import check_config

    with pytest.MonkeyPatch.context() as patch:
        for name in list(os.environ):
            if name.startswith(("MCP_", "ATLAS_")):
                patch.delenv(name)
        for name, value in env.items():
            patch.setenv(name, value)
        out = io.StringIO()
        with redirect_stdout(out):
            code = check_config(Config.from_env())
    return code, out.getvalue()


def test_cli_check_reports_effective_config_without_secrets():
    code, out = _check({**_JWT_ENV, "MCP_USER_TOKEN": "tok-secret"})
    assert code == 0, out
    assert "https://idp/certs" in out and "atlas: 1 address(es), identity mode jwt" in out
    assert "token exchange: https://idp/token as client mcp-server (secret set)" in out
    assert "tok-secret" not in out and "exchange-secret" not in out, "a secret leaked"
    assert "atlas.example" not in out, "an address of Atlas is counted, never written"
    assert "extensions: none" in out and "WARNING" not in out
    assert "token signatures: RS256; user from: sub" in out
    assert (
        "audit: line version 2, numbered (instance, seq), at most 15000 bytes; up to 200 names "
        "a list, the rest counted" in out
    )


def test_cli_check_warns_of_service_mode_chosen_explicitly():
    code, out = _check(
        {
            "ATLAS_URL": "https://atlas.example",
            "ATLAS_IDENTITY_MODE": "service",
            "ATLAS_USER": "svc",
            "ATLAS_PASSWORD": "pw-secret",
            "MCP_AUTH_ENABLED": "false",
            "MCP_AUTH_REQUIRED": "false",
        }
    )
    assert code == 0, out
    assert "WARNING: ATLAS_IDENTITY_MODE=service: every request reads Atlas as the account" in out
    assert "WARNING: MCP_AUTH_ENABLED=false" in out and "pw-secret" not in out


@pytest.mark.parametrize(
    ("env", "named"),
    [
        ({"ATLAS_IDENTITY_MODE": "service-account"}, "ATLAS_IDENTITY_MODE"),
        ({"MCP_EXTENSIONS": "no-such-extension"}, "no-such-extension"),
        ({"MCP_TOOL_PLUGINS": "nope"}, "unknown tool plugin 'nope'"),
        ({"MCP_TRANSPORT": "stdio", "MCP_AUTH_REQUIRED": "true"}, "MCP_USER_TOKEN"),
        ({"MCP_TRANSPORT": "websocket"}, "MCP_TRANSPORT"),
        ({"MCP_JWKS_URL": ""}, "MCP_JWKS_URL"),
        ({"MCP_OIDC_ISSUER": ""}, "MCP_OIDC_ISSUER is empty"),
        ({"ATLAS_TOKEN_EXCHANGE_URL": ""}, "ATLAS_TOKEN_EXCHANGE_URL"),
    ],
)
def test_cli_check_fails_where_the_server_would_refuse_to_start(env, named):
    """--check says 0 only when the server would start: the identity mode, the
    extensions, the plugins, the stdio token, the transport and the door are checked
    there too, not first at startup."""
    code, out = _check({**_JWT_ENV, **env})
    assert code == 2 and named in out, out


# ---- Host header: the SDK's DNS rebinding protection is for localhost servers


def test_network_server_does_not_filter_the_host_header_by_default():
    """The SDK enables DNS rebinding protection on its own when it believes it
    serves localhost, and then answers 421 to any other Host: a pod reached as
    `akko-mcp-atlas.akko.svc` would refuse every call. This server binds
    0.0.0.0 behind the identity guard, so the Host filter is off unless asked."""
    for transport in ("sse", "streamable-http"):
        mcp = _FakeMCP()
        build_asgi_app(_config(transport), mcp, auth_provider=object())
        assert mcp.security is not None, "transport_security left to the SDK's localhost default"
        assert mcp.security.enable_dns_rebinding_protection is False


def test_allowed_hosts_turn_the_host_filter_on_with_exactly_those_hosts():
    mcp = _FakeMCP()
    cfg = dataclasses.replace(
        _config("streamable-http"), allowed_hosts="mcp.example.org, mcp.example.org:3000"
    )
    build_asgi_app(cfg, mcp, auth_provider=object())
    assert mcp.security.enable_dns_rebinding_protection is True
    assert mcp.security.allowed_hosts == ["mcp.example.org", "mcp.example.org:3000"]


def test_a_server_that_names_its_resource_publishes_its_metadata_on_every_transport():
    """MCP_RESOURCE_URL names this server (RFC 8707): the served app publishes its
    protected resource metadata (RFC 9728) and a 401 points to it."""
    for transport in ("sse", "streamable-http"):
        cfg = dataclasses.replace(
            _config(transport),
            auth_enabled=True,
            auth_required=True,
            oidc_issuer="https://idp/realms/r",
            resource_url="https://mcp.example.com/mcp",
        )
        client = TestClient(build_asgi_app(cfg, _FakeMCP(), auth_provider=_Nobody()))
        meta = client.get("/.well-known/oauth-protected-resource/mcp").json()
        assert meta["resource"] == "https://mcp.example.com/mcp"
        assert meta["authorization_servers"] == ["https://idp/realms/r"]
        assert client.post("/mcp").headers["www-authenticate"] == (
            'Bearer resource_metadata="https://mcp.example.com/.well-known/'
            'oauth-protected-resource/mcp"'
        )


class _Nobody:
    def verify(self, headers):
        return None


def test_the_shutdown_of_the_app_runs_the_given_close_once_after_the_transport():
    seen = []

    @contextlib.asynccontextmanager
    async def transport(app):
        seen.append("transport up")
        yield
        seen.append("transport down")

    class _Lived(_FakeMCP):
        def streamable_http_app(self, *, transport_security=None, stateless_http=False):
            return Starlette(lifespan=transport)

    app = build_asgi_app(
        _config("streamable-http"),
        _Lived(),
        auth_provider=None,
        on_shutdown=lambda: seen.append("closed"),
    )
    with TestClient(app):
        assert seen == ["transport up"]
    assert seen == ["transport up", "transport down", "closed"]


def test_a_transport_that_fails_to_stop_still_runs_the_close():
    seen = []

    @contextlib.asynccontextmanager
    async def transport(app):
        yield
        raise RuntimeError("transport stop failed")

    class _Lived(_FakeMCP):
        def sse_app(self, *, transport_security=None):
            return Starlette(lifespan=transport)

    app = build_asgi_app(
        _config("sse"), _Lived(), auth_provider=None, on_shutdown=lambda: seen.append(1)
    )
    with pytest.raises(RuntimeError), TestClient(app):
        pass
    assert seen == [1]


def test_the_stop_runs_before_the_transport_stops_and_the_close_after():
    """``on_stop`` cancels the calls in flight while the transport still waits for them;
    ``on_shutdown`` runs once it has stopped."""
    seen = []

    @contextlib.asynccontextmanager
    async def transport(app):
        yield
        seen.append("transport down")

    class _Lived(_FakeMCP):
        def streamable_http_app(self, *, transport_security=None, stateless_http=False):
            return Starlette(lifespan=transport)

    app = build_asgi_app(
        _config("streamable-http"),
        _Lived(),
        auth_provider=None,
        on_stop=lambda: seen.append("stop"),
        on_shutdown=lambda: seen.append("closed"),
    )
    with TestClient(app):
        pass
    assert seen == ["stop", "transport down", "closed"]
    only_stop = []
    app = build_asgi_app(
        _config("streamable-http"),
        _Lived(),
        auth_provider=None,
        on_stop=lambda: only_stop.append(1),
    )
    with TestClient(app):
        pass
    assert only_stop == [1]


def test_stateless_http_follows_the_config():
    for stateless in (True, False):
        mcp = _FakeMCP()
        build_asgi_app(
            dataclasses.replace(_config("streamable-http"), stateless_http=stateless),
            mcp,
            auth_provider=None,
        )
        assert mcp.stateless is stateless


class _Tools(Extension):
    def tool_registrars(self):
        return [lambda mcp, client: None]


def test_a_plugin_or_an_extension_adds_tools_and_the_body_limit_says_so():
    """The body limit of a server whose tools are all built in follows their longest
    argument; a plugin's or an extension's tool may take more."""
    from akko_mcp_atlas.http_limits import body_limit

    cfg = _config("sse")
    assert not adds_tools(cfg, []) and not adds_tools(cfg, [Extension()])
    assert adds_tools(dataclasses.replace(cfg, tool_plugins="mine"), [])
    assert adds_tools(cfg, [_Tools()])
    assert body_limit(cfg, other_tools=True) > body_limit(cfg)


def test_an_extensions_routes_are_added_after_the_transports():
    class _Routed(Extension):
        def routes(self):
            return [Route("/ops", lambda request: None)]

    app = build_asgi_app(_config("sse"), _FakeMCP(), auth_provider=None, extensions=[_Routed()])
    assert [route.path for route in app.routes] == ["/ops"]


# ---- OpenTelemetry: a tracer provider nobody installed never stops the server


def test_a_tracer_provider_no_package_provides_is_dropped_and_said(monkeypatch):
    from akko_mcp_atlas import otel

    class _Ep:
        name = "sdk_tracer_provider"

    monkeypatch.setattr(otel, "entry_points", lambda group: [_Ep()])
    env = {}
    assert otel.drop_missing_tracer_provider(env) is False and env == {}
    env = {otel.TRACER_PROVIDER_VARIABLE: "sdk_tracer_provider"}
    assert otel.drop_missing_tracer_provider(env) is False
    assert env == {otel.TRACER_PROVIDER_VARIABLE: "sdk_tracer_provider"}
    env = {otel.TRACER_PROVIDER_VARIABLE: "absent_provider", "OTHER": "1"}
    assert otel.drop_missing_tracer_provider(env) is True and env == {"OTHER": "1"}
    assert otel.TRACER_PROVIDER_VARIABLE in otel.DROPPED_NOTICE
