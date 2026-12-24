"""The server's configuration: neutral defaults, every setting read from its variable, and
every value no server can serve a problem that refuses the start."""

import ipaddress
import math
import os

import pytest

from akko_mcp_atlas.config import (
    DEFAULT_SHUTDOWN_TIMEOUT_SECONDS,
    JWT_ALGORITHMS,
    TOOLSETS,
    Config,
    _seconds_or_none,
    _secret,
    claim_names,
    names_of,
    parse_jwt_algorithms,
    proxy_networks,
    read_flag,
)
from tests.tool_doubles import default_tools


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    """No MCP_ or ATLAS_ variable of the machine leaks into a test."""
    for name in list(os.environ):
        if name.startswith(("MCP_", "ATLAS_")):
            monkeypatch.delenv(name)


def _problems(**over):
    return Config(**over).problems()


# Helpers.


def test_names_of_strips_and_drops_the_empty_ones():
    """A comma-separated list."""
    assert names_of(" a, ,b ,") == ["a", "b"]
    assert names_of("") == []


def test_proxy_networks_reads_addresses_and_networks():
    """CIDR or one address, blanks ignored; anything else is refused by name."""
    assert proxy_networks("") == ()
    assert proxy_networks(" 10.0.0.0/8, ,::1 ") == (
        ipaddress.ip_network("10.0.0.0/8"),
        ipaddress.ip_network("::1"),
    )
    assert proxy_networks("10.1.2.3/8") == (ipaddress.ip_network("10.0.0.0/8"),)
    with pytest.raises(ValueError, match="MCP_TRUSTED_PROXIES: 'nope' is not an address"):
        proxy_networks("10.0.0.1,nope")


def test_jwt_algorithms_are_public_key_ones_upper_cased_once_each():
    """Order kept, duplicates and blanks dropped; HS256 or none refused."""
    assert parse_jwt_algorithms("rs256, ES384,RS256,,") == ["RS256", "ES384"]
    assert parse_jwt_algorithms(",".join(JWT_ALGORITHMS)) == list(JWT_ALGORITHMS)
    with pytest.raises(ValueError, match="'HS256' is not accepted"):
        parse_jwt_algorithms("RS256,HS256")
    with pytest.raises(ValueError, match="MCP_JWT_ALGORITHMS is empty"):
        parse_jwt_algorithms(" , ")


def test_a_flag_is_true_or_false_and_anything_else_a_problem():
    """Case and spaces aside; unset is the default; a look-alike is a problem naming it."""
    invalid = []
    assert read_flag("X", None, True, invalid) is True
    assert read_flag("X", " TRUE ", False, invalid) is True
    assert read_flag("X", "False", True, invalid) is False
    assert read_flag("X", "yes", False, invalid) is False
    assert invalid == ["X='yes' is not a boolean: set true or false (case does not matter)"]


def test_claim_names_are_each_once_in_order():
    """Blanks dropped, duplicates once."""
    assert claim_names("azp, client_id,azp,") == ("azp", "client_id")


def test_seconds_or_none():
    """Unset or blank: None; else a float."""
    assert _seconds_or_none(None) is None and _seconds_or_none("  ") is None
    assert _seconds_or_none("2.5") == 2.5


# Defaults.


def test_the_defaults_read_as_the_verified_caller_and_are_a_valid_configuration():
    """jwt mode, a token required, read only, the default tools; no problem, no warning."""
    config = Config()
    assert config.identity_mode == "jwt" and config.auth_required and config.read_only
    assert config.exposed_tools() == default_tools() and not config.tools_restricted()
    assert config.problems() == [] and config.warnings() == []
    assert config.client_claims() == ("azp", "client_id")
    assert config.scope_claims() == ("scope",)


def test_the_shutdown_timeout_is_its_setting_else_the_call_budget_else_the_default():
    """Three sources, in order."""
    assert Config(shutdown_timeout_seconds=7.0).shutdown_timeout() == 7.0
    assert Config(call_timeout_seconds=12.0).shutdown_timeout() == 12.0
    assert Config(call_timeout_seconds=0.0).shutdown_timeout() == DEFAULT_SHUTDOWN_TIMEOUT_SECONDS


def test_the_groups_of_toolsets_are_the_tools_in_order():
    """An unknown group adds nothing to the tools exposed."""
    assert Config(toolsets="admin,nope").exposed_tools() == list(TOOLSETS["admin"])


# Problems.


def test_read_only_false_is_refused():
    """No write tool exists to open."""
    assert any("MCP_READ_ONLY=false" in p for p in _problems(read_only=False))


def test_identity_problems():
    """An unknown mode; a mode of the caller without verification; a token required that
    nothing can verify."""
    assert any("ATLAS_IDENTITY_MODE='x'" in p for p in _problems(identity_mode="x"))
    found = _problems(identity_mode="impersonation", auth_enabled=False, auth_required=False)
    assert any("reads Atlas as the verified caller" in p for p in found)
    found = _problems(identity_mode="service", auth_enabled=False)
    assert found == [
        "MCP_AUTH_REQUIRED=true but MCP_AUTH_ENABLED=false: no token can be verified and every "
        "request would be refused; enable MCP_AUTH_ENABLED, or set MCP_AUTH_REQUIRED=false to "
        "serve without verifying callers"
    ]
    assert _problems(identity_mode="service", auth_enabled=False, auth_required=False) == []


@pytest.mark.parametrize(
    "field, name",
    [
        ("call_timeout_seconds", "MCP_CALL_TIMEOUT_SECONDS"),
        ("jwks_cache_seconds", "MCP_JWKS_CACHE_SECONDS"),
        ("ready_cache_seconds", "MCP_READY_CACHE_SECONDS"),
        ("ready_keep_seconds", "MCP_READY_KEEP_SECONDS"),
        ("shutdown_delay_seconds", "MCP_SHUTDOWN_DELAY_SECONDS"),
        ("shutdown_timeout_seconds", "MCP_SHUTDOWN_TIMEOUT_SECONDS"),
        ("request_header_seconds", "MCP_REQUEST_HEADER_SECONDS"),
        ("request_body_seconds", "MCP_REQUEST_BODY_SECONDS"),
    ],
)
def test_a_time_setting_negative_or_not_finite_is_a_problem(field, name):
    """nan escapes every comparison, so it is checked first; so is a negative."""
    for value in (-1.0, math.nan, math.inf):
        assert any(p.startswith(f"{name}=") for p in _problems(**{field: value})), value


def test_the_jwks_and_exchange_times_have_their_own_bounds():
    """A JWKS read and an exchange need time; the JWKS is read at most once a second, and
    kept at least that long."""
    assert any(
        "ATLAS_TOKEN_EXCHANGE_TIMEOUT_SECONDS: a token exchange needs" in p
        for p in _problems(token_exchange_timeout_seconds=0.0)
    )
    assert any("MCP_JWKS_TIMEOUT_SECONDS=0" in p for p in _problems(jwks_timeout_seconds=0.0))
    found = _problems(jwks_min_refresh_seconds=0.5, jwks_cache_seconds=0.1)
    assert any("MCP_JWKS_MIN_REFRESH_SECONDS=0.5" in p for p in found)
    assert any("MCP_JWKS_CACHE_SECONDS=0.1 is below" in p for p in found)


@pytest.mark.parametrize("value", ["1", "0", "YES", " no ", "on", "off", "t", "f"])
def test_a_boolean_look_alike_for_the_exchange_verification_is_a_problem(value):
    """true, false or a path; never 1 or yes."""
    assert any("ATLAS_TOKEN_EXCHANGE_VERIFY" in p for p in _problems(token_exchange_verify=value))
    assert _problems(token_exchange_verify="/etc/ca.pem") == []


@pytest.mark.parametrize(
    "field, value, name",
    [
        ("search_max_limit", 1001, "MCP_SEARCH_MAX_LIMIT"),
        ("search_limit", 101, "MCP_SEARCH_LIMIT"),
        ("search_limit", 0, "MCP_SEARCH_LIMIT"),
        ("search_max_offset", -1, "MCP_SEARCH_MAX_OFFSET"),
        ("dsl_max_chars", 15, "MCP_DSL_MAX_CHARS"),
        ("query_max_chars", 100001, "MCP_QUERY_MAX_CHARS"),
        ("lineage_max_depth", 21, "MCP_LINEAGE_MAX_DEPTH"),
        ("lineage_depth", 7, "MCP_LINEAGE_DEPTH"),
        ("lineage_max_entities", 0, "MCP_LINEAGE_MAX_ENTITIES"),
        ("max_relations", 0, "MCP_MAX_RELATIONS"),
        ("audit_events_max", 1001, "MCP_AUDIT_EVENTS_MAX"),
        ("audit_events", 101, "MCP_AUDIT_EVENTS"),
        ("text_chars", 0, "MCP_TEXT_CHARS"),
        ("max_result_bytes", 4095, "MCP_MAX_RESULT_BYTES"),
    ],
)
def test_a_bound_of_the_tools_outside_its_range_is_a_problem(field, value, name):
    """Each bound names its variable, its value and its range."""
    found = _problems(**{field: value})
    assert any(p.startswith(f"{name}={value}: expected ") for p in found), found


def test_execution_problems():
    """Calls at once, per caller, the readiness timeout, the rates and bursts."""
    found = _problems(
        max_concurrent_calls=0,
        max_concurrent_calls_per_caller=-1,
        ready_timeout_seconds=0.0,
        rate_limit_caller_per_minute=-1,
        rate_limit_client_burst=0,
    )
    for start in (
        "MCP_MAX_CONCURRENT_CALLS=0",
        "MCP_MAX_CONCURRENT_CALLS_PER_CALLER=-1",
        "MCP_READY_TIMEOUT_SECONDS=0",
        "MCP_RATE_LIMIT_CALLER_PER_MINUTE=-1",
        "MCP_RATE_LIMIT_CLIENT_BURST=0",
    ):
        assert any(p.startswith(start) for p in found), start
    assert len(found) == 5


@pytest.mark.parametrize(("value", "bad"), [(-1, True), (0, False), (300, False), (301, True)])
def test_the_jwt_leeway_is_bounded_to_five_minutes(value, bad):
    """Past 300 seconds, an expired token stays good for minutes."""
    found = [p for p in _problems(jwt_leeway_seconds=value) if "MCP_JWT_LEEWAY_SECONDS" in p]
    assert bool(found) is bad
    if bad:
        assert found == [
            f"MCP_JWT_LEEWAY_SECONDS={value}: from 0 to 300 seconds; past that, an expired "
            "token stays good for minutes"
        ]


def test_log_otel_proxy_audit_and_claim_problems():
    """Each setting outside its values is a problem naming it."""
    found = _problems(
        log_format="xml",
        log_level="TRACE",
        sdk_log_level="LOUD",
        otel="maybe",
        trusted_proxies="nope",
        audit_max_names=0,
        audit_refusals_per_minute=-1,
        jwt_algorithms="HS256",
        jwt_client_claims="",
        jwt_scope_claims="a b",
        jwt_user_claim="9sub",
    )
    for start in (
        "MCP_LOG_FORMAT='xml'",
        "MCP_LOG_LEVEL='TRACE'",
        "MCP_SDK_LOG_LEVEL='LOUD'",
        "MCP_OTEL='maybe'",
        "MCP_TRUSTED_PROXIES: 'nope'",
        "MCP_AUDIT_MAX_NAMES=0",
        "MCP_AUDIT_REFUSALS_PER_MINUTE=-1",
        "MCP_JWT_ALGORITHMS: 'HS256'",
        "MCP_JWT_CLIENT_CLAIMS=''",
        "MCP_JWT_SCOPE_CLAIMS='a b'",
        "MCP_JWT_USER_CLAIM='9sub'",
    ):
        assert any(p.startswith(start) for p in found), start
    assert len(found) == 11


def test_the_problems_of_the_environment_come_first():
    """A value no setting can take, read by from_env."""
    assert Config(env_problems=("X='1' is not a boolean",)).problems()[0] == (
        "X='1' is not a boolean"
    )


# Warnings.


def test_what_a_configuration_leaves_open_is_warned_of():
    """The service account, no verification, no token required, keys over http, an
    unverified token endpoint, no time budget."""
    found = Config(
        identity_mode="service",
        atlas_user="svc",
        auth_enabled=False,
        call_timeout_seconds=0.0,
    ).warnings()
    assert found[0].startswith(
        "ATLAS_IDENTITY_MODE=service: every request reads Atlas as the account 'svc'"
    )
    assert found[1].startswith("MCP_AUTH_ENABLED=false")
    assert found[2] == "MCP_CALL_TIMEOUT_SECONDS=0: a tool call has no time budget"
    found = Config(
        auth_required=False, jwks_url="http://idp/keys", token_exchange_verify=" FALSE "
    ).warnings()
    assert found[0].startswith("MCP_AUTH_REQUIRED=false")
    assert found[1].startswith("MCP_JWKS_URL=http://idp/keys")
    assert found[2].startswith("ATLAS_TOKEN_EXCHANGE_VERIFY=false")
    assert Config(jwks_url="HTTPS://idp/keys").warnings() == []
    assert Config(identity_mode="impersonation", token_exchange_verify="false").warnings() == []
    assert (
        Config(
            auth_enabled=False, auth_required=False, jwks_url="http://x", identity_mode="service"
        )
        .warnings()[1]
        .startswith("MCP_AUTH_ENABLED=false")
    )


# from_env


def test_from_env_reads_the_defaults_when_nothing_is_set():
    """Every default, and the server name given."""
    config = Config.from_env(server_name="mine")
    assert config == Config(server_name="mine")


def test_from_env_reads_every_setting(monkeypatch):
    """Each variable, trimmed or folded as its setting wants."""
    values = {
        "MCP_AUTH_ENABLED": "false",
        "MCP_SERVER_NAME": "named",
        "MCP_HEALTH_PORT": "4001",
        "MCP_JWKS_URL": "https://idp/keys",
        "MCP_OIDC_ISSUER": "https://idp",
        "MCP_OIDC_AUDIENCE": "mcp",
        "MCP_TRANSPORT": "stdio",
        "MCP_PORT": "4000",
        "MCP_AUTH_REQUIRED": "False",
        "MCP_ALLOWED_HOSTS": "a.example",
        "MCP_USER_TOKEN": "tok",
        "ATLAS_IDENTITY_MODE": " SERVICE ",
        "ATLAS_USER": " svc ",
        "MCP_READ_ONLY": "TRUE",
        "MCP_CALL_TIMEOUT_SECONDS": "9",
        "MCP_STATELESS_HTTP": "false",
        "MCP_SHUTDOWN_DELAY_SECONDS": "1",
        "MCP_SHUTDOWN_TIMEOUT_SECONDS": "2",
        "MCP_REQUEST_HEADER_SECONDS": "3",
        "MCP_REQUEST_BODY_SECONDS": "4",
        "MCP_TOOL_PLUGINS": "p",
        "MCP_TOOLSETS": "admin",
        "MCP_TOOLS": "get_type",
        "MCP_EXCLUDE_TOOLS": "x",
        "MCP_EXTENSIONS": "e",
        "MCP_JWT_LEEWAY_SECONDS": "5",
        "MCP_JWKS_TIMEOUT_SECONDS": "6",
        "MCP_JWKS_CACHE_SECONDS": "70",
        "MCP_JWKS_MIN_REFRESH_SECONDS": "8",
        "MCP_JWT_ALGORITHMS": "ES256",
        "MCP_JWT_USER_CLAIM": " ",
        "MCP_JWT_CLIENT_CLAIMS": "azp",
        "MCP_JWT_SCOPE_CLAIMS": "scp",
        "MCP_RESOURCE_URL": "https://mcp",
        "ATLAS_TOKEN_EXCHANGE_URL": "https://idp/token",
        "ATLAS_TOKEN_EXCHANGE_CLIENT_ID": "cid",
        "ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET": "sec",
        "ATLAS_TOKEN_EXCHANGE_AUDIENCE": "atlas",
        "ATLAS_TOKEN_EXCHANGE_SCOPE": "read",
        "ATLAS_TOKEN_EXCHANGE_VERIFY": "/ca.pem",
        "ATLAS_TOKEN_EXCHANGE_TIMEOUT_SECONDS": "11",
        "MCP_SEARCH_LIMIT": "12",
        "MCP_SEARCH_MAX_LIMIT": "13",
        "MCP_SEARCH_MAX_OFFSET": "14",
        "MCP_DSL_MAX_CHARS": "150",
        "MCP_QUERY_MAX_CHARS": "160",
        "MCP_LINEAGE_DEPTH": "2",
        "MCP_LINEAGE_MAX_DEPTH": "4",
        "MCP_LINEAGE_MAX_ENTITIES": "17",
        "MCP_MAX_RELATIONS": "18",
        "MCP_AUDIT_EVENTS": "19",
        "MCP_AUDIT_EVENTS_MAX": "20",
        "MCP_TEXT_CHARS": "21",
        "MCP_MAX_RESULT_BYTES": "5000",
        "MCP_AUDIT_MAX_NAMES": "23",
        "MCP_AUDIT_REFUSALS_PER_MINUTE": "24",
        "MCP_AUDIT_REQUIRED": "true",
        "MCP_LOG_FORMAT": " JSON ",
        "MCP_LOG_LEVEL": " debug ",
        "MCP_SDK_LOG_LEVEL": "error",
        "MCP_OTEL": " ON ",
        "MCP_TRUSTED_PROXIES": "10.0.0.0/8",
        "MCP_MAX_CONCURRENT_CALLS": "25",
        "MCP_MAX_CONCURRENT_CALLS_PER_CALLER": "26",
        "MCP_READY_TIMEOUT_SECONDS": "27",
        "MCP_READY_CACHE_SECONDS": "28",
        "MCP_READY_KEEP_SECONDS": "29",
        "MCP_RATE_LIMIT_CALLER_PER_MINUTE": "30",
        "MCP_RATE_LIMIT_CALLER_BURST": "31",
        "MCP_RATE_LIMIT_CLIENT_PER_MINUTE": "32",
        "MCP_RATE_LIMIT_CLIENT_BURST": "33",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    config = Config.from_env()
    assert config == Config(
        auth_enabled=False,
        server_name="named",
        health_port=4001,
        jwks_url="https://idp/keys",
        oidc_issuer="https://idp",
        oidc_audience="mcp",
        transport="stdio",
        mcp_port=4000,
        auth_required=False,
        allowed_hosts="a.example",
        user_token="tok",
        identity_mode="service",
        atlas_user="svc",
        read_only=True,
        call_timeout_seconds=9.0,
        stateless_http=False,
        shutdown_delay_seconds=1.0,
        shutdown_timeout_seconds=2.0,
        request_header_seconds=3.0,
        request_body_seconds=4.0,
        tool_plugins="p",
        toolsets="admin",
        tools="get_type",
        exclude_tools="x",
        extensions="e",
        jwt_leeway_seconds=5,
        jwks_timeout_seconds=6.0,
        jwks_cache_seconds=70.0,
        jwks_min_refresh_seconds=8.0,
        jwt_algorithms="ES256",
        jwt_user_claim="sub",
        jwt_client_claims="azp",
        jwt_scope_claims="scp",
        resource_url="https://mcp",
        token_exchange_url="https://idp/token",
        token_exchange_client_id="cid",
        token_exchange_client_secret="sec",
        token_exchange_audience="atlas",
        token_exchange_scope="read",
        token_exchange_verify="/ca.pem",
        token_exchange_timeout_seconds=11.0,
        search_limit=12,
        search_max_limit=13,
        search_max_offset=14,
        dsl_max_chars=150,
        query_max_chars=160,
        lineage_depth=2,
        lineage_max_depth=4,
        lineage_max_entities=17,
        max_relations=18,
        audit_events=19,
        audit_events_max=20,
        text_chars=21,
        max_result_bytes=5000,
        audit_max_names=23,
        audit_refusals_per_minute=24,
        audit_required=True,
        log_format="json",
        log_level="DEBUG",
        sdk_log_level="ERROR",
        otel="on",
        trusted_proxies="10.0.0.0/8",
        max_concurrent_calls=25,
        max_concurrent_calls_per_caller=26,
        ready_timeout_seconds=27.0,
        ready_cache_seconds=28.0,
        ready_keep_seconds=29.0,
        rate_limit_caller_per_minute=30,
        rate_limit_caller_burst=31,
        rate_limit_client_per_minute=32,
        rate_limit_client_burst=33,
    )


def test_the_kerberos_account_is_named_by_its_principal(monkeypatch):
    """ATLAS_AUTH=kerberos: the audit names ATLAS_PRINCIPAL, not ATLAS_USER."""
    monkeypatch.setenv("ATLAS_AUTH", " Kerberos ")
    monkeypatch.setenv("ATLAS_PRINCIPAL", " atlas-mcp@EXAMPLE ")
    monkeypatch.setenv("ATLAS_USER", "ignored")
    assert Config.from_env().atlas_user == "atlas-mcp@EXAMPLE"


def test_a_flag_that_is_no_boolean_is_a_problem_of_the_start(monkeypatch):
    """Strict flags: 1, yes or on are refused, the flag read as its default meanwhile."""
    monkeypatch.setenv("MCP_READ_ONLY", "0")
    monkeypatch.setenv("MCP_AUTH_REQUIRED", "yes")
    config = Config.from_env()
    assert config.read_only is True and config.auth_required is True
    assert config.env_problems == (
        "MCP_AUTH_REQUIRED='yes' is not a boolean: set true or false (case does not matter)",
        "MCP_READ_ONLY='0' is not a boolean: set true or false (case does not matter)",
    )
    assert config.problems()[:2] == list(config.env_problems)


def test_a_blank_number_reads_as_its_default(monkeypatch):
    """An empty or blank variable is unset."""
    monkeypatch.setenv("MCP_PORT", "  ")
    monkeypatch.setenv("MCP_SHUTDOWN_TIMEOUT_SECONDS", "")
    config = Config.from_env()
    assert config.mcp_port == 3000 and config.shutdown_timeout_seconds is None


def test_the_exchange_secret_may_come_from_a_file(monkeypatch, tmp_path):
    """<name>_FILE wins, stripped; a file that cannot be read names the setting only."""
    path = tmp_path / "secret"
    path.write_text(" s3cret \n", encoding="utf-8")
    monkeypatch.setenv("ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET", "plain")
    monkeypatch.setenv("ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET_FILE", str(path))
    assert Config.from_env().token_exchange_client_secret == "s3cret"
    monkeypatch.setenv("ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET_FILE", str(tmp_path / "missing"))
    config = Config.from_env()  # a problem, never an exception: --check says it
    assert config.token_exchange_client_secret == ""
    assert any(
        p.startswith("ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET_FILE: cannot read the file (FileNotFound")
        for p in config.problems()
    )
    bad = tmp_path / "bad"
    bad.write_bytes(b"\xff\xfe\xfa")
    with pytest.raises(ValueError, match=r"\(UnicodeDecodeError\)"):
        _secret({"S_FILE": str(bad)}, "S")
    assert _secret({"S": "v", "S_FILE": " "}, "S") == "v"


def test_the_tool_settings_name_what_exists():
    """An unknown group, an unknown tool, and nothing exposed without a plugin."""
    found = _problems(toolsets="nope,admin", tools="drop,get_type")
    assert found[0].startswith("MCP_TOOLSETS names 'nope', which is no group of tools")
    assert found[1].startswith("MCP_TOOLS names 'drop', which is no tool of this server")
    assert len(found) == 2, "admin and get_type are exposed"
    assert _problems(toolsets="nope")[1].startswith(
        "MCP_TOOLSETS, MCP_TOOLS and MCP_EXCLUDE_TOOLS leave no tool"
    )
    assert _problems(toolsets="", tool_plugins="p") == []


def test_a_knox_token_names_the_audit_account_knox_token(monkeypatch):
    """The service warning and the audit say the same account: a Knox token stands for
    ``knox-token``, never an empty name; Kerberos keeps its principal."""
    monkeypatch.setenv("ATLAS_IDENTITY_MODE", "service")
    monkeypatch.setenv("ATLAS_KNOX_TOKEN_FILE", "/run/knox")
    monkeypatch.delenv("ATLAS_AUTH", raising=False)
    assert Config.from_env().atlas_user == "knox-token"
    monkeypatch.setenv("ATLAS_AUTH", "kerberos")
    monkeypatch.setenv("ATLAS_PRINCIPAL", "atlas@EX")
    assert Config.from_env().atlas_user == "atlas@EX"


def test_a_number_that_is_none_is_a_problem_not_an_exception(monkeypatch):
    """--check lists every value it cannot read, at once, instead of a traceback."""
    monkeypatch.setenv("MCP_CALL_TIMEOUT_SECONDS", "soon")
    monkeypatch.setenv("MCP_PORT", "http")
    config = Config.from_env()
    assert config.call_timeout_seconds == 60.0 and config.mcp_port == 3000
    problems = config.problems()
    assert "MCP_CALL_TIMEOUT_SECONDS='soon' is not a number" in problems
    assert "MCP_PORT='http' is not an integer" in problems
