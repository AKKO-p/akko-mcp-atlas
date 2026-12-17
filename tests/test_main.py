"""The command line: ``--version``, and ``--check``, which prints the effective
configuration without a secret and exits 2 when something would refuse to start."""

import logging
import re
from dataclasses import replace

import pytest

from akko_mcp_atlas import __main__ as main_module
from akko_mcp_atlas import __version__, extensions
from akko_mcp_atlas.__main__ import (
    _algorithms,
    _atlas_reachable,
    _client_address_line,
    _level,
    _limit,
    check_config,
    parse_args,
)
from akko_mcp_atlas.config import Config
from akko_mcp_atlas.extensions import Extension
from akko_mcp_atlas.health import NotReady
from tests.atlas.fake_spnego import install
from tests.tool_doubles import SERVICE_ENV, core_config, settings

JWT_ENV = {"ATLAS_URL": "https://atlas.example:31443", "ATLAS_IDENTITY_MODE": "jwt"}


def _check(capsys, config=None, **kw):
    """check_config's exit code and the lines it printed."""
    kw.setdefault("env", SERVICE_ENV)
    code = check_config(config or core_config(), **kw)
    return code, capsys.readouterr().out.splitlines()


def _line(lines, start):
    (found,) = [line for line in lines if line.startswith(start)]
    return found


# The command line.


def test_the_arguments_are_check_and_strict():
    """Both off by default."""
    args = parse_args([])
    assert not args.check and not args.strict
    args = parse_args(["--check", "--strict"])
    assert args.check and args.strict


def test_version_prints_and_exits(capsys):
    """--version: the version, exit 0."""
    with pytest.raises(SystemExit) as stop:
        parse_args(["--version"])
    assert stop.value.code == 0
    assert capsys.readouterr().out.strip() == f"akko-mcp-atlas {__version__}"


# Helpers.


def test_a_log_level_is_read_by_name_else_the_default():
    """A known name, its level; anything else, the default."""
    assert _level("DEBUG", logging.INFO) == logging.DEBUG
    assert _level("LOUD", logging.WARNING) == logging.WARNING


def test_the_limit_of_a_time_setting_is_said():
    """0 sets none."""
    assert _limit(2.5) == "within 2.5 s" and _limit(0) == "without a time limit"


def test_the_token_algorithms_are_said_as_parsed_or_as_set():
    """A setting that does not parse is shown as it is, a problem of its own."""
    assert _algorithms(Config(jwt_algorithms="rs256,es256")) == ["RS256", "ES256"]
    assert _algorithms(Config(jwt_algorithms="HS256")) == ["HS256"]


def test_the_client_address_is_read_from_the_peer_or_behind_trusted_proxies():
    """No proxy, the networks parsed, or an invalid setting."""
    assert _client_address_line(Config()) == "the peer (no trusted proxy)"
    assert _client_address_line(Config(trusted_proxies="10.0.0.1, ::1")) == (
        "X-Forwarded-For behind 10.0.0.1/32,::1/128"
    )
    assert _client_address_line(Config(trusted_proxies="x")) == "an invalid MCP_TRUSTED_PROXIES"


def test_atlas_is_reachable_or_says_why_not(monkeypatch):
    """ping_atlas returning: reachable; raising: its readiness code."""
    seen = []
    monkeypatch.setattr(main_module, "ping_atlas", lambda s, t: seen.append(t))
    assert _atlas_reachable(settings(), 3.0) == "reachable" and seen == [3.0]

    def refuse(s, t):
        raise NotReady("atlas_not_active", "passive")

    monkeypatch.setattr(main_module, "ping_atlas", refuse)
    assert _atlas_reachable(settings(), 3.0) == "UNREACHABLE: atlas_not_active"

    def down(s, t):
        raise OSError("refused")

    monkeypatch.setattr(main_module, "ping_atlas", down)
    assert _atlas_reachable(settings(), 3.0) == "UNREACHABLE: atlas_unreachable"

    def wrong_password(s, t):
        raise NotReady("atlas_auth_failed", "atlas refused the account (401)")

    monkeypatch.setattr(main_module, "ping_atlas", wrong_password)
    assert _atlas_reachable(settings(), 3.0) == (
        "UNREACHABLE: atlas_auth_failed (Atlas refused the server's account: check ATLAS_USER "
        "and its password, or the Knox token)"
    )


# check_config


def test_a_valid_configuration_prints_its_settings_and_exits_0(capsys):
    """Every line, the warnings of the service account and of the open door, no secret."""
    code, lines = _check(capsys)
    assert code == 0
    text = "\n".join(lines)
    assert lines[0] == "transport: streamable-http (port 3000, health 3001)"
    assert lines[1] == "identity mode: service, read_only=True"
    assert "atlas: 1 address(es), identity mode service, authentication basic" in lines
    assert _line(lines, "audiences accepted: ") == "audiences accepted: -"
    assert _line(lines, "token signatures: ") == (
        "token signatures: RS256; user from: sub; client from: azp,client_id; scopes from: scope"
    )
    assert _line(lines, "user token (stdio): ") == "user token (stdio): -"
    assert _line(lines, "tool call time budget: ") == "tool call time budget: none"
    assert "any replica answers" in _line(lines, "instances: ")
    assert _line(lines, "tools exposed: ").endswith("get_server_info (all of them)")
    assert _line(lines, "tool plugins: ") == "tool plugins: none"
    assert _line(lines, "extensions: ") == "extensions: none"
    assert _line(lines, "opentelemetry: ").startswith("opentelemetry: off")
    audit = _line(lines, "audit: ")
    assert "a call is served even when its line cannot be written" in audit
    assert "log lines text at info, the MCP SDK's at warning, the audit's" in audit
    assert audit.endswith("client address from the peer (no trusted proxy)")
    assert any(line.startswith("WARNING: ATLAS_IDENTITY_MODE=service") for line in lines)
    assert any(line.startswith("WARNING: MCP_CALL_TIMEOUT_SECONDS=0") for line in lines)
    assert not any(line.startswith("PROBLEM:") for line in lines)
    assert not any(line.startswith("atlas readiness") for line in lines)
    assert not re.search(r"\bpw\b", text), "the password of ATLAS_PASSWORD is never printed"


def test_every_choice_of_the_configuration_is_said(capsys):
    """A budget, sessions kept, refusals limited, the audit required, JSON logs, the SDK at
    debug, proxies, a restricted set of tools, excluded tools, plugins."""
    config = core_config(
        call_timeout_seconds=30.0,
        stateless_http=False,
        audit_refusals_per_minute=5,
        audit_required=True,
        log_format="json",
        sdk_log_level="DEBUG",
        trusted_proxies="10.0.0.0/8",
        toolsets="admin",
        exclude_tools="get_type",
        oidc_audience="mcp",
        user_token="tok",
    )
    code, lines = _check(capsys, config)
    assert code == 0
    assert _line(lines, "tool call time budget: ") == (
        "tool call time budget: 30 s, every Atlas request of the call included"
    )
    assert "affinity to one replica" in _line(lines, "instances: ")
    audit = _line(lines, "audit: ")
    assert "5 a minute for one reason and caller" in audit
    assert "no call served unless its line is written" in audit
    assert (
        "log lines JSON (MCP_LOG_FORMAT=json) at info, the MCP SDK's at debug (it writes" in audit
    )
    assert audit.endswith("X-Forwarded-For behind 10.0.0.0/8")
    assert _line(lines, "tools exposed: ") == "tools exposed: get_server_info; excluded: get_type"
    assert _line(lines, "audiences accepted: ") == "audiences accepted: mcp"
    assert _line(lines, "user token (stdio): ") == "user token (stdio): set"
    code, lines = _check(capsys, core_config(toolsets="", tool_plugins="x"))
    assert _line(lines, "tools exposed: ") == "tools exposed: none"
    assert _line(lines, "tool plugins: ") == "tool plugins: x"
    assert "PROBLEM: unknown tool plugin 'x'; installed plugins: none" in lines and code == 2


def test_each_problem_is_printed_and_exits_2(capsys):
    """read_only=false, a transport no server serves, an Atlas connection that cannot be
    read, an identity mode read twice differently."""
    code, lines = _check(capsys, core_config(read_only=False, transport="carrier-pigeon"))
    assert code == 2
    assert (
        "PROBLEM: MCP_READ_ONLY=false: this release has no write tool to open; leave it true"
        in (lines)
    )
    assert any(
        line.startswith("PROBLEM: MCP_TRANSPORT 'carrier-pigeon' is not one of") for line in lines
    )
    code, lines = _check(capsys, env={})
    assert code == 2 and "PROBLEM: ATLAS_URL is not set" in lines
    code, lines = _check(
        capsys,
        env={**SERVICE_ENV, "ATLAS_IDENTITY_MODE": "service"},
        config=core_config(identity_mode="impersonation"),
    )
    assert (
        "PROBLEM: ATLAS_IDENTITY_MODE is read differently by the server and the connection" in lines
    )


def test_stdio_requiring_a_token_needs_the_users_token(capsys):
    """MCP_TRANSPORT=stdio with MCP_AUTH_REQUIRED=true and no MCP_USER_TOKEN."""
    config = core_config(
        transport="stdio",
        auth_enabled=True,
        auth_required=True,
        jwks_url="https://idp/keys",
        oidc_issuer="https://idp",
        oidc_audience="mcp",
    )
    code, lines = _check(capsys, config)
    assert code == 2
    assert "PROBLEM: MCP_TRANSPORT=stdio with MCP_AUTH_REQUIRED=true needs MCP_USER_TOKEN" in lines
    code, lines = _check(capsys, replace(config, user_token="t"))
    assert code == 0, lines


def test_a_verification_that_cannot_be_built_is_a_problem(capsys):
    """MCP_AUTH_ENABLED=true without MCP_JWKS_URL."""
    code, lines = _check(capsys, core_config(auth_enabled=True))
    assert code == 2 and any("MCP_JWKS_URL" in line for line in lines if "PROBLEM" in line)


def test_the_jwt_mode_says_its_token_exchange_or_why_it_cannot_work(capsys):
    """The exchange's line without the secret, or its problem."""
    base = dict(
        identity_mode="jwt",
        auth_enabled=True,
        auth_required=True,
        jwks_url="https://idp/keys",
        oidc_issuer="https://idp",
        oidc_audience="mcp",
    )
    code, lines = _check(capsys, Config(**base), env=JWT_ENV)
    assert code == 2
    assert any(
        line.startswith("PROBLEM: ATLAS_IDENTITY_MODE=jwt obtains a token") for line in lines
    )
    config = Config(
        **base,
        token_exchange_url="https://idp/token",
        token_exchange_client_id="mcp",
        token_exchange_client_secret="very-secret",
        token_exchange_audience="atlas",
    )
    code, lines = _check(capsys, config, env=JWT_ENV)
    assert code == 0, lines
    assert any(line.startswith("token exchange: https://idp/token as client mcp") for line in lines)
    assert "very-secret" not in "\n".join(lines)
    assert not any(line.startswith("WARNING") for line in lines)


def test_strict_asks_atlas_whether_it_is_ready(capsys, monkeypatch):
    """Reachable: 0; not ready: a line and a problem; no connection read: not asked."""
    monkeypatch.setattr(main_module, "ping_atlas", lambda s, t: None)
    code, lines = _check(capsys, strict=True)
    assert code == 0 and "atlas readiness: reachable" in lines

    def passive(s, t):
        raise NotReady("atlas_not_active", "PASSIVE")

    monkeypatch.setattr(main_module, "ping_atlas", passive)
    code, lines = _check(capsys, strict=True)
    assert code == 2
    assert "atlas readiness: UNREACHABLE: atlas_not_active" in lines
    assert "PROBLEM: Atlas is not ready: atlas_not_active" in lines
    code, lines = _check(capsys, strict=True, env={})
    assert not any(line.startswith("atlas readiness") for line in lines)


def test_strict_asks_atlas_whether_it_honours_the_doas(capsys, monkeypatch, tmp_path):
    """In the impersonation mode only, once Atlas is reachable: a line, and a problem when
    Atlas does not serve the check's doAs as its user."""
    install(monkeypatch)
    keytab = tmp_path / "k"
    keytab.write_bytes(b"k")
    env = {
        "ATLAS_URL": "https://atlas.example:31443",
        "ATLAS_IDENTITY_MODE": "impersonation",
        "ATLAS_IMPERSONATION_CHECK_USER": "probe",
        "ATLAS_AUTH": "kerberos",
        "ATLAS_PRINCIPAL": "svc@EXAMPLE.TEST",
        "ATLAS_KEYTAB": str(keytab),
    }
    config = core_config(identity_mode="impersonation")
    monkeypatch.setattr(main_module, "ping_atlas", lambda s, t: None)
    monkeypatch.setattr(main_module, "impersonation_problem", lambda s: "")
    code, lines = _check(capsys, config, strict=True, env=env)
    assert "atlas doAs: honoured" in lines
    assert not any("doAs" in line for line in lines if line.startswith("PROBLEM"))
    monkeypatch.setattr(main_module, "impersonation_problem", lambda s: "not served")
    code, lines = _check(capsys, config, strict=True, env=env)
    assert "atlas doAs: NOT HONOURED" in lines and "PROBLEM: not served" in lines and code == 2
    monkeypatch.setattr(
        main_module,
        "ping_atlas",
        lambda s, t: (_ for _ in ()).throw(NotReady("atlas_unreachable", "down")),
    )
    _, lines = _check(capsys, config, strict=True, env=env)
    assert not any(line.startswith("atlas doAs") for line in lines)
    # Not asked without --strict, nor in another mode.
    _, lines = _check(capsys, config, env=env)
    assert not any(line.startswith("atlas doAs") for line in lines)
    _, lines = _check(capsys, strict=True)
    assert not any(line.startswith("atlas doAs") for line in lines)


def test_the_environment_is_read_when_none_is_given(capsys, monkeypatch):
    """env=None: os.environ."""
    for name, value in SERVICE_ENV.items():
        monkeypatch.setenv(name, value)
    assert check_config(core_config()) == 0
    assert "atlas: Trino catalogs mapped to clusters: hive" in capsys.readouterr().out


def test_the_dropped_tracer_provider_is_warned_of(capsys, monkeypatch):
    """OTEL_DROPPED: a warning line."""
    monkeypatch.setattr(main_module, "OTEL_DROPPED", True)
    _, lines = _check(capsys)
    assert any(line.startswith("WARNING:") and "OTEL" in line for line in lines)


class _Said(Extension):
    name = "said"

    def check_lines(self):
        return ["said: one line"]

    def audiences(self):
        return ["https://mcp.example"]


class _EP:
    def __init__(self, name, obj):
        self.name, self._obj = name, obj

    def load(self):
        return self._obj


def test_extensions_are_loaded_and_say_their_lines(capsys, monkeypatch):
    """An extension's lines and audiences are printed; an unknown one is a problem."""
    monkeypatch.setattr(
        extensions, "_entry_points", lambda: [_EP("said", lambda config, env: _Said())]
    )
    code, lines = _check(capsys, core_config(extensions="said"))
    assert code == 0, lines
    assert "said: one line" in lines and "extensions: said" in lines
    assert _line(lines, "audiences accepted: ") == "audiences accepted: https://mcp.example"
    code, lines = _check(capsys, core_config(extensions="ghost"))
    assert code == 2 and any("unknown extension 'ghost'" in line for line in lines)
