"""Server configuration, read from the environment.

Nothing product-specific is hardcoded: the defaults are neutral, and a deployment injects
its own values through the environment. The settings of the Atlas connection itself
(addresses, authentication, certificates) are read and checked by
`akko_mcp_atlas.atlas.settings`; this class holds the server's own, and the bounds of the
tools.
"""

from __future__ import annotations

import ipaddress
import math
import os
import re
from dataclasses import dataclass
from typing import Optional

from .audit import DEFAULT_AUDIT_MAX_NAMES, DEFAULT_REFUSALS_PER_MINUTE

# The built-in tools by group (MCP_TOOLSETS), in the order the server registers them. Every
# one of them reads; none writes.
TOOLSETS: dict[str, tuple[str, ...]] = {
    "search": ("search_entities", "search_dsl", "get_catalog_overview"),
    "entity": (
        "get_entity",
        "get_entities",
        "get_entity_by_name",
        "list_catalog_tables",
        "describe_catalog_table",
        "describe_catalog_tables",
        "get_entity_classifications",
        "get_entity_audit",
    ),
    "lineage": ("get_lineage",),
    "glossary": ("list_glossaries", "get_glossary", "get_term"),
    "types": ("list_types", "get_type"),
    "relationship": ("get_relationship",),
    "admin": ("get_server_info",),
}
BUILTIN_TOOLS: tuple[str, ...] = tuple(name for group in TOOLSETS.values() for name in group)
# The groups exposed when MCP_TOOLSETS is unset. No tool answers the GUID of a relationship, so
# get_relationship serves only an agent that has one from elsewhere.
DEFAULT_TOOLSETS: tuple[str, ...] = tuple(group for group in TOOLSETS if group != "relationship")

# How the server reaches Atlas for a caller (ATLAS_IDENTITY_MODE).
JWT, IMPERSONATION, SERVICE = "jwt", "impersonation", "service"
IDENTITY_MODES = (JWT, IMPERSONATION, SERVICE)


def names_of(value: str) -> list[str]:
    """A comma-separated list, each name stripped, the empty ones dropped."""
    return [name.strip() for name in value.split(",") if name.strip()]


# The formats of the server's log lines (MCP_LOG_FORMAT).
LOG_FORMATS = ("text", "json")
# The levels of the server's technical log (MCP_LOG_LEVEL) and of the MCP SDK's loggers.
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
# MCP_OTEL: whether the server sends OpenTelemetry spans, its own only (see otel.py).
OTEL_MODES = ("off", "on")


def proxy_networks(value: str) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    """The networks ``MCP_TRUSTED_PROXIES`` lists, comma-separated (CIDR, or one address);
    raises ValueError on one that is neither."""
    networks = []
    for item in value.split(","):
        item = item.strip()
        if not item:
            continue
        try:
            networks.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            raise ValueError(
                f"MCP_TRUSTED_PROXIES: {item!r} is not an address nor a network (CIDR)"
            ) from None
    return tuple(networks)


JWT_ALGORITHMS = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512")


def parse_jwt_algorithms(text: str) -> list[str]:
    """The algorithms named in ``MCP_JWT_ALGORITHMS``, comma-separated, upper-cased, in
    order, once each; raises ValueError on none or on one outside ``JWT_ALGORITHMS``."""
    names: list[str] = []
    for raw in text.split(","):
        name = raw.strip().upper()
        if not name or name in names:
            continue
        if name not in JWT_ALGORITHMS:
            raise ValueError(
                f"MCP_JWT_ALGORITHMS: {raw.strip()!r} is not accepted; public-key "
                f"algorithms only: {', '.join(JWT_ALGORITHMS)}"
            )
        names.append(name)
    if not names:
        raise ValueError("MCP_JWT_ALGORITHMS is empty: name one algorithm at least, RS256 for one")
    return names


# The issuer's JWKS: read within a short timeout, kept for a lifetime, and read again at
# most once per interval, a failed read included, whatever the tokens name.
DEFAULT_JWKS_TIMEOUT_SECONDS = 5.0
DEFAULT_JWKS_CACHE_SECONDS = 300.0
DEFAULT_JWKS_MIN_REFRESH_SECONDS = 30.0

# The only values a boolean setting takes, case and surrounding spaces aside.
BOOLEAN_VALUES = ("true", "false")
# Values a true/false/path setting refuses: they look like a boolean but are none of the two.
_BOOLEAN_LOOKALIKES = frozenset({"1", "0", "yes", "no", "y", "n", "on", "off", "t", "f"})


def read_flag(name: str, raw: Optional[str], default: bool, invalid: list[str]) -> bool:
    """The boolean setting ``name`` from its ``raw`` text: ``true`` or ``false``, case and
    surrounding spaces aside, ``default`` when unset (None). Any other value is added to
    ``invalid`` as a problem naming the variable, the value and the values allowed, and the
    setting reads as ``default``; the server then refuses to start."""
    if raw is None:
        return default
    value = raw.strip().lower()
    if value not in BOOLEAN_VALUES:
        invalid.append(f"{name}={raw!r} is not a boolean: set true or false (case does not matter)")
        return default
    return value == "true"


# The bounds of the tools. A page of a search, and the most a caller may ask for.
DEFAULT_SEARCH_LIMIT = 25
DEFAULT_SEARCH_MAX_LIMIT = 100
MAX_SEARCH_MAX_LIMIT = 1000
# Atlas pages a search by offset: past this offset a search is refused, so that an agent in a
# loop does not page through the whole catalogue.
DEFAULT_SEARCH_MAX_OFFSET = 10000
# The longest DSL query and the longest text of a basic search an agent may send.
DEFAULT_DSL_MAX_CHARS = 2000
DEFAULT_QUERY_MAX_CHARS = 500
MIN_QUERY_CHARS = 16
# The lineage: the depth an agent may ask for, and the entities an answer keeps at most.
DEFAULT_LINEAGE_DEPTH = 3
DEFAULT_LINEAGE_MAX_DEPTH = 6
MAX_LINEAGE_MAX_DEPTH = 20
DEFAULT_LINEAGE_MAX_ENTITIES = 200
# The related entities an answer lists for one relationship attribute (columns of a table,
# terms of a glossary...); the others are counted.
DEFAULT_MAX_RELATIONS = 200
# The events of an entity's audit one call reads at most.
DEFAULT_AUDIT_EVENTS = 25
DEFAULT_AUDIT_EVENTS_MAX = 100
# The characters of one text Atlas holds (a description, a definition) an answer keeps.
DEFAULT_TEXT_CHARS = 2000
# The most JSON bytes one answer holds; past it lists are cut, and the answer says so.
DEFAULT_MAX_RESULT_BYTES = 262144
MIN_MAX_RESULT_BYTES = 4096
# Several instances and a clean stop (see shutdown.py).
DEFAULT_STATELESS_HTTP = True
DEFAULT_SHUTDOWN_DELAY_SECONDS = 5.0
DEFAULT_SHUTDOWN_TIMEOUT_SECONDS = 120.0
# The time a client has to send a request, its headers then its whole body; 0 sets none.
DEFAULT_REQUEST_HEADER_SECONDS = 30.0
DEFAULT_REQUEST_BODY_SECONDS = 30.0
# The tool calls one process runs at once; past them a call is refused ``busy`` at once.
DEFAULT_MAX_CONCURRENT_CALLS = 32
MAX_MAX_CONCURRENT_CALLS = 1024
# One caller (an agent that fans out its calls) cannot take every slot of a pod: 4 at once.
DEFAULT_MAX_CONCURRENT_CALLS_PER_CALLER = 4
# The most clock drift a token's times are forgiven: more keeps an expired token good.
MAX_JWT_LEEWAY_SECONDS = 300
# The readiness probe: how long it waits for Atlas, and how long its answer is kept.
DEFAULT_READY_TIMEOUT_SECONDS = 3.0
DEFAULT_READY_CACHE_SECONDS = 5.0
DEFAULT_READY_KEEP_SECONDS = 60.0
# The rate limits of tool calls, per process, per caller and per client application.
DEFAULT_RATE_LIMIT_CALLER_PER_MINUTE = 600
DEFAULT_RATE_LIMIT_CALLER_BURST = 60
DEFAULT_RATE_LIMIT_CLIENT_PER_MINUTE = 0
DEFAULT_RATE_LIMIT_CLIENT_BURST = 600
MAX_RATE_LIMIT_BURST = 1000000
# The most names a list of the audit record may be set to keep (``MCP_AUDIT_MAX_NAMES``).
MAX_AUDIT_MAX_NAMES = 100000

# What a claim the server reads may be called: a top-level claim, never a path.
_CLAIM_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_:./#-]*")


def claim_names(value: str) -> tuple[str, ...]:
    """The claim names a comma-separated setting lists, each once, in order."""
    return tuple(dict.fromkeys(n.strip() for n in value.split(",") if n.strip()))


def _seconds_or_none(text: Optional[str]) -> Optional[float]:
    """A number of seconds from the environment; None when unset or empty."""
    return float(text) if text is not None and text.strip() else None


@dataclass(frozen=True)
class Config:
    """Every setting of the server, with neutral defaults; built from the environment by
    ``from_env``."""

    auth_enabled: bool = True
    server_name: str = "atlas-mcp"
    health_port: int = 3001
    jwks_url: str = ""
    oidc_issuer: str = ""
    oidc_audience: str = ""
    transport: str = "streamable-http"
    mcp_port: int = 3000
    auth_required: bool = True
    # Host header filter (the SDK's DNS rebinding protection); empty serves any Host.
    allowed_hosts: str = ""
    # stdio only: the user's access token, verified like a bearer header would be.
    user_token: str = ""
    # How the server reaches Atlas for a caller: `jwt` (the default, a token for Atlas
    # obtained by token exchange), `impersonation` (the server's Kerberos account and
    # doAs=<caller>), or `service`, only when named (one account, whoever calls).
    identity_mode: str = JWT
    # The Atlas account the service mode uses, as the audit names it (ATLAS_USER, or the
    # Kerberos principal); the server's own account in the impersonation mode.
    atlas_user: str = ""
    # Every tool reads: there is no write tool to open. Kept so that `false` refuses to start
    # until the writes of a later release exist.
    read_only: bool = True
    # Time budget of one tool call, every Atlas request of the call included; 0 sets none.
    call_timeout_seconds: float = 60.0
    stateless_http: bool = DEFAULT_STATELESS_HTTP
    shutdown_delay_seconds: float = DEFAULT_SHUTDOWN_DELAY_SECONDS
    shutdown_timeout_seconds: Optional[float] = None
    request_header_seconds: float = DEFAULT_REQUEST_HEADER_SECONDS
    request_body_seconds: float = DEFAULT_REQUEST_BODY_SECONDS
    # Tools another package adds (entry point group `akko_mcp_atlas.tools`).
    tool_plugins: str = ""
    # The built-in tools exposed: the groups of MCP_TOOLSETS (None: DEFAULT_TOOLSETS), plus
    # MCP_TOOLS, minus MCP_EXCLUDE_TOOLS.
    toolsets: Optional[str] = None
    tools: str = ""
    exclude_tools: str = ""
    # Extensions another package adds (entry point group `akko_mcp_atlas.extensions`).
    extensions: str = ""
    jwt_leeway_seconds: int = 30
    jwks_timeout_seconds: float = DEFAULT_JWKS_TIMEOUT_SECONDS
    jwks_cache_seconds: float = DEFAULT_JWKS_CACHE_SECONDS
    jwks_min_refresh_seconds: float = DEFAULT_JWKS_MIN_REFRESH_SECONDS
    jwt_algorithms: str = "RS256"
    # The claim of a caller's token that names the user, as Atlas and Ranger know them.
    jwt_user_claim: str = "sub"
    jwt_client_claims: str = "azp,client_id"
    jwt_scope_claims: str = "scope"
    # This server's canonical URI (RFC 8707, RFC 9728).
    resource_url: str = ""
    # `jwt` mode: the OAuth 2.0 Token Exchange (RFC 8693) that turns the caller's token,
    # issued for this server, into a token for Atlas (Knox's JWT provider).
    token_exchange_url: str = ""
    token_exchange_client_id: str = ""
    token_exchange_client_secret: str = ""
    # The file the secret was read from (ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET_FILE): read again
    # when it is rotated.
    token_exchange_client_secret_file: str = ""
    token_exchange_audience: str = ""
    token_exchange_scope: str = ""
    token_exchange_verify: str = "true"
    token_exchange_timeout_seconds: float = 10.0
    # The bounds of the tools.
    search_limit: int = DEFAULT_SEARCH_LIMIT
    search_max_limit: int = DEFAULT_SEARCH_MAX_LIMIT
    search_max_offset: int = DEFAULT_SEARCH_MAX_OFFSET
    dsl_max_chars: int = DEFAULT_DSL_MAX_CHARS
    query_max_chars: int = DEFAULT_QUERY_MAX_CHARS
    lineage_depth: int = DEFAULT_LINEAGE_DEPTH
    lineage_max_depth: int = DEFAULT_LINEAGE_MAX_DEPTH
    lineage_max_entities: int = DEFAULT_LINEAGE_MAX_ENTITIES
    max_relations: int = DEFAULT_MAX_RELATIONS
    audit_events: int = DEFAULT_AUDIT_EVENTS
    audit_events_max: int = DEFAULT_AUDIT_EVENTS_MAX
    text_chars: int = DEFAULT_TEXT_CHARS
    max_result_bytes: int = DEFAULT_MAX_RESULT_BYTES
    audit_max_names: int = DEFAULT_AUDIT_MAX_NAMES
    audit_refusals_per_minute: int = DEFAULT_REFUSALS_PER_MINUTE
    audit_required: bool = False
    log_format: str = "text"
    log_level: str = "INFO"
    sdk_log_level: str = "WARNING"
    otel: str = "off"
    trusted_proxies: str = ""
    max_concurrent_calls: int = DEFAULT_MAX_CONCURRENT_CALLS
    max_concurrent_calls_per_caller: int = DEFAULT_MAX_CONCURRENT_CALLS_PER_CALLER
    ready_timeout_seconds: float = DEFAULT_READY_TIMEOUT_SECONDS
    ready_cache_seconds: float = DEFAULT_READY_CACHE_SECONDS
    ready_keep_seconds: float = DEFAULT_READY_KEEP_SECONDS
    rate_limit_caller_per_minute: int = DEFAULT_RATE_LIMIT_CALLER_PER_MINUTE
    rate_limit_caller_burst: int = DEFAULT_RATE_LIMIT_CALLER_BURST
    rate_limit_client_per_minute: int = DEFAULT_RATE_LIMIT_CLIENT_PER_MINUTE
    rate_limit_client_burst: int = DEFAULT_RATE_LIMIT_CLIENT_BURST
    # Values from the environment no setting can take, each a problem: the server refuses to
    # start.
    env_problems: tuple[str, ...] = ()

    def client_claims(self) -> tuple[str, ...]:
        """The claims that name a token's client, in order (``MCP_JWT_CLIENT_CLAIMS``)."""
        return claim_names(self.jwt_client_claims)

    def scope_claims(self) -> tuple[str, ...]:
        """The claims that hold a token's scopes, in order (``MCP_JWT_SCOPE_CLAIMS``)."""
        return claim_names(self.jwt_scope_claims)

    def shutdown_timeout(self) -> float:
        """The seconds the calls in flight have to end after SIGTERM:
        ``MCP_SHUTDOWN_TIMEOUT_SECONDS``, else the call budget, else
        ``DEFAULT_SHUTDOWN_TIMEOUT_SECONDS`` when there is none."""
        if self.shutdown_timeout_seconds is not None:
            return self.shutdown_timeout_seconds
        if self.call_timeout_seconds > 0:
            return self.call_timeout_seconds
        return DEFAULT_SHUTDOWN_TIMEOUT_SECONDS

    def exposed_tools(self) -> list[str]:
        """The built-in tools this server exposes, in the order it registers them: the groups
        of ``MCP_TOOLSETS`` (``DEFAULT_TOOLSETS`` when it is unset), the tools ``MCP_TOOLS``
        adds, less those ``MCP_EXCLUDE_TOOLS`` names."""
        groups = list(DEFAULT_TOOLSETS) if self.toolsets is None else names_of(self.toolsets)
        chosen = {tool for group in groups for tool in TOOLSETS.get(group, ())}
        chosen |= set(names_of(self.tools))
        chosen -= set(names_of(self.exclude_tools))
        return [tool for tool in BUILTIN_TOOLS if tool in chosen]

    def tools_restricted(self) -> bool:
        """Whether one of the tools exposed by default is not."""
        default = {tool for group in DEFAULT_TOOLSETS for tool in TOOLSETS[group]}
        return not default <= set(self.exposed_tools())

    def _tool_problems(self) -> list[str]:
        found = []
        for group in names_of(self.toolsets or ""):
            if group not in TOOLSETS:
                found.append(
                    f"MCP_TOOLSETS names {group!r}, which is no group of tools; the groups are "
                    f"{', '.join(TOOLSETS)}"
                )
        for tool in names_of(self.tools):
            if tool not in BUILTIN_TOOLS:
                found.append(
                    f"MCP_TOOLS names {tool!r}, which is no tool of this server; the tools are "
                    f"{', '.join(BUILTIN_TOOLS)}"
                )
        adds_tools = names_of(self.tool_plugins) or names_of(self.extensions)
        if not self.exposed_tools() and not adds_tools:
            found.append(
                "MCP_TOOLSETS, MCP_TOOLS and MCP_EXCLUDE_TOOLS leave no tool exposed: name a "
                f"group ({', '.join(TOOLSETS)}) or a tool"
            )
        return found

    def problems(self) -> list[str]:
        """Settings no server can serve: the server refuses to start, ``--check`` says why."""
        found = [*self.env_problems, *self._tool_problems()]
        found.extend(self._identity_problems())
        found.extend(self._security_problems())
        found.extend(self._bound_problems())
        found.extend(self._execution_problems())
        if self.log_format not in LOG_FORMATS:
            found.append(
                f"MCP_LOG_FORMAT={self.log_format!r}: expected one of {', '.join(LOG_FORMATS)}"
            )
        for setting, level in (
            ("MCP_LOG_LEVEL", self.log_level),
            ("MCP_SDK_LOG_LEVEL", self.sdk_log_level),
        ):
            if level not in LOG_LEVELS:
                found.append(f"{setting}={level!r}: expected one of {', '.join(LOG_LEVELS)}")
        if self.otel not in OTEL_MODES:
            found.append(f"MCP_OTEL={self.otel!r}: expected one of {', '.join(OTEL_MODES)}")
        try:
            proxy_networks(self.trusted_proxies)
        except ValueError as exc:
            found.append(str(exc))
        if not 1 <= self.audit_max_names <= MAX_AUDIT_MAX_NAMES:
            found.append(
                f"MCP_AUDIT_MAX_NAMES={self.audit_max_names}: an audit line keeps 1 to "
                f"{MAX_AUDIT_MAX_NAMES} names a list"
            )
        if self.audit_refusals_per_minute < 0:
            found.append(
                f"MCP_AUDIT_REFUSALS_PER_MINUTE={self.audit_refusals_per_minute}: the refused "
                "lines of one reason written a minute, 0 (every one) or more"
            )
        try:
            parse_jwt_algorithms(self.jwt_algorithms)
        except ValueError as exc:
            found.append(str(exc))
        for setting, claims in (
            ("MCP_JWT_CLIENT_CLAIMS", self.jwt_client_claims),
            ("MCP_JWT_SCOPE_CLAIMS", self.jwt_scope_claims),
        ):
            names = claim_names(claims)
            if not names or not all(_CLAIM_NAME.fullmatch(n) for n in names):
                found.append(
                    f"{setting}={claims!r}: name one claim at least, comma-separated, each a "
                    "top-level claim of letters, digits and _ : . / # -"
                )
        if not _CLAIM_NAME.fullmatch(self.jwt_user_claim):
            found.append(
                f"MCP_JWT_USER_CLAIM={self.jwt_user_claim!r}: a claim name is a top-level claim, "
                "letters, digits and _ : . / # - (sub, upn, preferred_username)"
            )
        return found

    def _identity_problems(self) -> list[str]:
        found = []
        if self.identity_mode not in IDENTITY_MODES:
            found.append(
                f"ATLAS_IDENTITY_MODE={self.identity_mode!r}: expected one of "
                f"{', '.join(IDENTITY_MODES)}"
            )
        elif self.identity_mode != SERVICE and not self.auth_enabled:
            found.append(
                f"ATLAS_IDENTITY_MODE={self.identity_mode} reads Atlas as the verified caller, "
                "and MCP_AUTH_ENABLED=false verifies none: enable MCP_AUTH_ENABLED, or name "
                "ATLAS_IDENTITY_MODE=service to read Atlas as one account whoever calls"
            )
        if self.auth_required and not self.auth_enabled:
            found.append(
                "MCP_AUTH_REQUIRED=true but MCP_AUTH_ENABLED=false: no token can be verified "
                "and every request would be refused; enable MCP_AUTH_ENABLED, or set "
                "MCP_AUTH_REQUIRED=false to serve without verifying callers"
            )
        if not self.read_only:
            found.append(
                "MCP_READ_ONLY=false: this release has no write tool to open; leave it true"
            )
        return found

    def _security_problems(self) -> list[str]:
        """The JWKS bounds, every time setting finite and within its bounds, and the TLS
        setting free of boolean look-alikes."""
        found = []
        for name, value in (
            ("MCP_CALL_TIMEOUT_SECONDS", self.call_timeout_seconds),
            ("MCP_JWKS_TIMEOUT_SECONDS", self.jwks_timeout_seconds),
            ("MCP_JWKS_CACHE_SECONDS", self.jwks_cache_seconds),
            ("MCP_JWKS_MIN_REFRESH_SECONDS", self.jwks_min_refresh_seconds),
            ("MCP_READY_TIMEOUT_SECONDS", self.ready_timeout_seconds),
            ("MCP_READY_CACHE_SECONDS", self.ready_cache_seconds),
            ("MCP_READY_KEEP_SECONDS", self.ready_keep_seconds),
            ("MCP_SHUTDOWN_DELAY_SECONDS", self.shutdown_delay_seconds),
            ("MCP_SHUTDOWN_TIMEOUT_SECONDS", self.shutdown_timeout()),
            ("MCP_REQUEST_HEADER_SECONDS", self.request_header_seconds),
            ("MCP_REQUEST_BODY_SECONDS", self.request_body_seconds),
            ("ATLAS_TOKEN_EXCHANGE_TIMEOUT_SECONDS", self.token_exchange_timeout_seconds),
        ):
            # nan passes every comparison as false, so it would escape every bound below.
            if not math.isfinite(value) or value < 0:
                found.append(f"{name}={value}: a number of seconds, finite, 0 or more")
        if not self.token_exchange_timeout_seconds > 0:
            found.append(
                "ATLAS_TOKEN_EXCHANGE_TIMEOUT_SECONDS: a token exchange needs more than 0 seconds"
            )
        if not 0 <= self.jwt_leeway_seconds <= MAX_JWT_LEEWAY_SECONDS:
            found.append(
                f"MCP_JWT_LEEWAY_SECONDS={self.jwt_leeway_seconds}: from 0 to "
                f"{MAX_JWT_LEEWAY_SECONDS} seconds; past that, an expired token stays good for "
                "minutes"
            )
        if not self.jwks_timeout_seconds > 0:
            found.append(
                f"MCP_JWKS_TIMEOUT_SECONDS={self.jwks_timeout_seconds:g}: "
                "a read of the JWKS needs more than 0 seconds"
            )
        if not self.jwks_min_refresh_seconds >= 1:
            found.append(
                f"MCP_JWKS_MIN_REFRESH_SECONDS={self.jwks_min_refresh_seconds:g}: the JWKS is "
                "read again at most once a second, or every token naming an unknown key "
                "would cause a read; set 1 or more"
            )
        if not self.jwks_cache_seconds >= self.jwks_min_refresh_seconds:
            found.append(
                f"MCP_JWKS_CACHE_SECONDS={self.jwks_cache_seconds:g} is below "
                f"MCP_JWKS_MIN_REFRESH_SECONDS={self.jwks_min_refresh_seconds:g}: the keys "
                "cannot be read again sooner than that; set it to that or more"
            )
        if self.token_exchange_verify.strip().lower() in _BOOLEAN_LOOKALIKES:
            found.append(
                f"ATLAS_TOKEN_EXCHANGE_VERIFY={self.token_exchange_verify!r}: set true, false "
                "or the path of a CA bundle (case does not matter)"
            )
        return found

    def _bound_problems(self) -> list[str]:
        """The bounds of the tools, each within its range."""
        found = []
        for name, value, low, high in (
            ("MCP_SEARCH_MAX_LIMIT", self.search_max_limit, 1, MAX_SEARCH_MAX_LIMIT),
            ("MCP_SEARCH_LIMIT", self.search_limit, 1, self.search_max_limit),
            ("MCP_SEARCH_MAX_OFFSET", self.search_max_offset, 0, 10**9),
            ("MCP_DSL_MAX_CHARS", self.dsl_max_chars, MIN_QUERY_CHARS, 100000),
            ("MCP_QUERY_MAX_CHARS", self.query_max_chars, MIN_QUERY_CHARS, 100000),
            ("MCP_LINEAGE_MAX_DEPTH", self.lineage_max_depth, 1, MAX_LINEAGE_MAX_DEPTH),
            ("MCP_LINEAGE_DEPTH", self.lineage_depth, 1, self.lineage_max_depth),
            ("MCP_LINEAGE_MAX_ENTITIES", self.lineage_max_entities, 1, 100000),
            ("MCP_MAX_RELATIONS", self.max_relations, 1, 100000),
            ("MCP_AUDIT_EVENTS_MAX", self.audit_events_max, 1, 1000),
            ("MCP_AUDIT_EVENTS", self.audit_events, 1, self.audit_events_max),
            ("MCP_TEXT_CHARS", self.text_chars, 1, 1000000),
            ("MCP_MAX_RESULT_BYTES", self.max_result_bytes, MIN_MAX_RESULT_BYTES, 64 * 2**20),
        ):
            if not low <= value <= high:
                found.append(f"{name}={value}: expected {low} to {high}")
        return found

    def _execution_problems(self) -> list[str]:
        """The calls at once, the readiness probe and the rate limits, each within its bounds."""
        found = []
        if not 1 <= self.max_concurrent_calls <= MAX_MAX_CONCURRENT_CALLS:
            found.append(
                f"MCP_MAX_CONCURRENT_CALLS={self.max_concurrent_calls}: the server runs 1 to "
                f"{MAX_MAX_CONCURRENT_CALLS} tool calls at once"
            )
        if not 0 <= self.max_concurrent_calls_per_caller <= MAX_MAX_CONCURRENT_CALLS:
            found.append(
                f"MCP_MAX_CONCURRENT_CALLS_PER_CALLER={self.max_concurrent_calls_per_caller}: "
                f"one caller runs at most 1 to {MAX_MAX_CONCURRENT_CALLS} tool calls at once, "
                "or 0 for no limit of its own"
            )
        if not self.ready_timeout_seconds > 0:
            found.append(
                f"MCP_READY_TIMEOUT_SECONDS={self.ready_timeout_seconds:g}: "
                "the readiness probe needs more than 0 seconds"
            )
        for scope, per_minute, burst in (
            ("CALLER", self.rate_limit_caller_per_minute, self.rate_limit_caller_burst),
            ("CLIENT", self.rate_limit_client_per_minute, self.rate_limit_client_burst),
        ):
            if per_minute < 0:
                found.append(
                    f"MCP_RATE_LIMIT_{scope}_PER_MINUTE={per_minute}: "
                    "a rate is 0 (no limit) or more calls a minute"
                )
            if not 1 <= burst <= MAX_RATE_LIMIT_BURST:
                found.append(
                    f"MCP_RATE_LIMIT_{scope}_BURST={burst}: a burst is 1 to "
                    f"{MAX_RATE_LIMIT_BURST} calls"
                )
        return found

    def warnings(self, *, for_hosts: bool = False) -> list[str]:
        """What this configuration leaves open, said at start, in ``--check`` and to every
        MCP host in the initialization's instructions; empty for the default modes. With
        ``for_hosts``, the account of the ``service`` mode is not named: an MCP host, and the
        model it feeds, need to know that one account reads for everyone, not which."""
        found = []
        if self.identity_mode == SERVICE:
            account = "one service account" if for_hosts else f"the account {self.atlas_user!r}"
            found.append(
                f"ATLAS_IDENTITY_MODE=service: every request reads Atlas as {account}, "
                "whoever calls; Atlas and Ranger cannot tell callers apart"
            )
        if not self.auth_enabled:
            found.append(
                "MCP_AUTH_ENABLED=false: no caller is verified; anyone who reaches this "
                "server reads Atlas"
            )
        elif not self.auth_required:
            found.append("MCP_AUTH_REQUIRED=false: a request without a valid token is served too")
        if self.auth_enabled and self.jwks_url and not self.jwks_url.lower().startswith("https://"):
            found.append(
                f"MCP_JWKS_URL={self.jwks_url}: the keys that verify tokens are read over plain "
                "http, so anyone on the path could substitute them and mint accepted tokens; "
                "set an https MCP_JWKS_URL"
            )
        if self.identity_mode == JWT and self.token_exchange_verify.strip().lower() == "false":
            found.append(
                "ATLAS_TOKEN_EXCHANGE_VERIFY=false: the token endpoint's certificate is not "
                "verified, so the server cannot know whom it sends its client secret and the "
                "callers' tokens to; set true, or the path of a CA bundle"
            )
        if self.call_timeout_seconds == 0:
            found.append("MCP_CALL_TIMEOUT_SECONDS=0: a tool call has no time budget")
        return found

    @staticmethod
    def from_env(*, server_name: str = "atlas-mcp") -> "Config":
        """Read every setting from the environment; a value that cannot be read (a number
        that is none, a secret file that cannot be read) is a problem (``problems``), never an
        exception, so that ``--check`` says all of them at once."""
        env = os.environ
        invalid: list[str] = []  # filled while the arguments are read, passed last

        def number(name: str, default: float) -> float:
            text = env.get(name, "").strip()
            try:
                return float(text or default)
            except ValueError:
                invalid.append(f"{name}={text!r} is not a number")
                return default

        def integer(name: str, default: int) -> int:
            text = env.get(name, "").strip()
            try:
                return int(text or default)
            except ValueError:
                invalid.append(f"{name}={text!r} is not an integer")
                return default

        def secret(name: str) -> str:
            try:
                return _secret(env, name)
            except ValueError as exc:
                invalid.append(str(exc))
                return ""

        def flag(name: str, default: bool) -> bool:
            return read_flag(name, env.get(name), default, invalid)

        auth = env.get("ATLAS_AUTH", "basic").strip().lower()
        service_user = env.get("ATLAS_PRINCIPAL" if auth == "kerberos" else "ATLAS_USER", "")
        if auth != "kerberos" and any(
            env.get(name, "").strip() for name in ("ATLAS_KNOX_TOKEN", "ATLAS_KNOX_TOKEN_FILE")
        ):
            service_user = "knox-token"  # the account a Knox token stands for, as the audit says
        return Config(
            auth_enabled=flag("MCP_AUTH_ENABLED", True),
            server_name=env.get("MCP_SERVER_NAME", server_name),
            health_port=integer("MCP_HEALTH_PORT", 3001),
            jwks_url=env.get("MCP_JWKS_URL", ""),
            oidc_issuer=env.get("MCP_OIDC_ISSUER", ""),
            oidc_audience=env.get("MCP_OIDC_AUDIENCE", ""),
            transport=env.get("MCP_TRANSPORT", "streamable-http"),
            mcp_port=integer("MCP_PORT", 3000),
            auth_required=flag("MCP_AUTH_REQUIRED", True),
            allowed_hosts=env.get("MCP_ALLOWED_HOSTS", ""),
            user_token=env.get("MCP_USER_TOKEN", ""),
            identity_mode=env.get("ATLAS_IDENTITY_MODE", JWT).strip().lower(),
            atlas_user=service_user.strip(),
            read_only=flag("MCP_READ_ONLY", True),
            call_timeout_seconds=number("MCP_CALL_TIMEOUT_SECONDS", 60.0),
            stateless_http=flag("MCP_STATELESS_HTTP", DEFAULT_STATELESS_HTTP),
            shutdown_delay_seconds=number(
                "MCP_SHUTDOWN_DELAY_SECONDS", DEFAULT_SHUTDOWN_DELAY_SECONDS
            ),
            shutdown_timeout_seconds=_seconds_or_none(env.get("MCP_SHUTDOWN_TIMEOUT_SECONDS")),
            request_header_seconds=number(
                "MCP_REQUEST_HEADER_SECONDS", DEFAULT_REQUEST_HEADER_SECONDS
            ),
            request_body_seconds=number("MCP_REQUEST_BODY_SECONDS", DEFAULT_REQUEST_BODY_SECONDS),
            tool_plugins=env.get("MCP_TOOL_PLUGINS", ""),
            toolsets=env.get("MCP_TOOLSETS"),
            tools=env.get("MCP_TOOLS", ""),
            exclude_tools=env.get("MCP_EXCLUDE_TOOLS", ""),
            extensions=env.get("MCP_EXTENSIONS", ""),
            jwt_leeway_seconds=integer("MCP_JWT_LEEWAY_SECONDS", 30),
            jwks_timeout_seconds=number("MCP_JWKS_TIMEOUT_SECONDS", DEFAULT_JWKS_TIMEOUT_SECONDS),
            jwks_cache_seconds=number("MCP_JWKS_CACHE_SECONDS", DEFAULT_JWKS_CACHE_SECONDS),
            jwks_min_refresh_seconds=number(
                "MCP_JWKS_MIN_REFRESH_SECONDS", DEFAULT_JWKS_MIN_REFRESH_SECONDS
            ),
            jwt_algorithms=env.get("MCP_JWT_ALGORITHMS", "RS256"),
            jwt_user_claim=env.get("MCP_JWT_USER_CLAIM", "sub").strip() or "sub",
            jwt_client_claims=env.get("MCP_JWT_CLIENT_CLAIMS", "azp,client_id"),
            jwt_scope_claims=env.get("MCP_JWT_SCOPE_CLAIMS", "scope"),
            resource_url=env.get("MCP_RESOURCE_URL", ""),
            token_exchange_url=env.get("ATLAS_TOKEN_EXCHANGE_URL", ""),
            token_exchange_client_id=env.get("ATLAS_TOKEN_EXCHANGE_CLIENT_ID", ""),
            token_exchange_client_secret=secret("ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET"),
            token_exchange_client_secret_file=env.get(
                "ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET_FILE", ""
            ).strip(),
            token_exchange_audience=env.get("ATLAS_TOKEN_EXCHANGE_AUDIENCE", ""),
            token_exchange_scope=env.get("ATLAS_TOKEN_EXCHANGE_SCOPE", ""),
            token_exchange_verify=env.get("ATLAS_TOKEN_EXCHANGE_VERIFY", "true"),
            token_exchange_timeout_seconds=number("ATLAS_TOKEN_EXCHANGE_TIMEOUT_SECONDS", 10.0),
            search_limit=integer("MCP_SEARCH_LIMIT", DEFAULT_SEARCH_LIMIT),
            search_max_limit=integer("MCP_SEARCH_MAX_LIMIT", DEFAULT_SEARCH_MAX_LIMIT),
            search_max_offset=integer("MCP_SEARCH_MAX_OFFSET", DEFAULT_SEARCH_MAX_OFFSET),
            dsl_max_chars=integer("MCP_DSL_MAX_CHARS", DEFAULT_DSL_MAX_CHARS),
            query_max_chars=integer("MCP_QUERY_MAX_CHARS", DEFAULT_QUERY_MAX_CHARS),
            lineage_depth=integer("MCP_LINEAGE_DEPTH", DEFAULT_LINEAGE_DEPTH),
            lineage_max_depth=integer("MCP_LINEAGE_MAX_DEPTH", DEFAULT_LINEAGE_MAX_DEPTH),
            lineage_max_entities=integer("MCP_LINEAGE_MAX_ENTITIES", DEFAULT_LINEAGE_MAX_ENTITIES),
            max_relations=integer("MCP_MAX_RELATIONS", DEFAULT_MAX_RELATIONS),
            audit_events=integer("MCP_AUDIT_EVENTS", DEFAULT_AUDIT_EVENTS),
            audit_events_max=integer("MCP_AUDIT_EVENTS_MAX", DEFAULT_AUDIT_EVENTS_MAX),
            text_chars=integer("MCP_TEXT_CHARS", DEFAULT_TEXT_CHARS),
            max_result_bytes=integer("MCP_MAX_RESULT_BYTES", DEFAULT_MAX_RESULT_BYTES),
            audit_max_names=integer("MCP_AUDIT_MAX_NAMES", DEFAULT_AUDIT_MAX_NAMES),
            audit_refusals_per_minute=integer(
                "MCP_AUDIT_REFUSALS_PER_MINUTE", DEFAULT_REFUSALS_PER_MINUTE
            ),
            audit_required=flag("MCP_AUDIT_REQUIRED", False),
            log_format=env.get("MCP_LOG_FORMAT", "text").strip().lower(),
            log_level=env.get("MCP_LOG_LEVEL", "INFO").strip().upper(),
            sdk_log_level=env.get("MCP_SDK_LOG_LEVEL", "WARNING").strip().upper(),
            otel=env.get("MCP_OTEL", "off").strip().lower(),
            trusted_proxies=env.get("MCP_TRUSTED_PROXIES", ""),
            max_concurrent_calls=integer("MCP_MAX_CONCURRENT_CALLS", DEFAULT_MAX_CONCURRENT_CALLS),
            max_concurrent_calls_per_caller=integer(
                "MCP_MAX_CONCURRENT_CALLS_PER_CALLER", DEFAULT_MAX_CONCURRENT_CALLS_PER_CALLER
            ),
            ready_timeout_seconds=number(
                "MCP_READY_TIMEOUT_SECONDS", DEFAULT_READY_TIMEOUT_SECONDS
            ),
            ready_cache_seconds=number("MCP_READY_CACHE_SECONDS", DEFAULT_READY_CACHE_SECONDS),
            ready_keep_seconds=number("MCP_READY_KEEP_SECONDS", DEFAULT_READY_KEEP_SECONDS),
            rate_limit_caller_per_minute=integer(
                "MCP_RATE_LIMIT_CALLER_PER_MINUTE", DEFAULT_RATE_LIMIT_CALLER_PER_MINUTE
            ),
            rate_limit_caller_burst=integer(
                "MCP_RATE_LIMIT_CALLER_BURST", DEFAULT_RATE_LIMIT_CALLER_BURST
            ),
            rate_limit_client_per_minute=integer(
                "MCP_RATE_LIMIT_CLIENT_PER_MINUTE", DEFAULT_RATE_LIMIT_CLIENT_PER_MINUTE
            ),
            rate_limit_client_burst=integer(
                "MCP_RATE_LIMIT_CLIENT_BURST", DEFAULT_RATE_LIMIT_CLIENT_BURST
            ),
            env_problems=tuple(invalid),
        )


def _secret(env: os._Environ[str] | dict[str, str], name: str) -> str:
    """The secret ``name``: the content of the file ``<name>_FILE`` names when it is set,
    stripped, else the variable itself. A file that cannot be read raises ValueError naming
    the setting and the kind of failure, never the content."""
    path = env.get(f"{name}_FILE", "").strip()
    if not path:
        return env.get(name, "")
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read().strip()
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"{name}_FILE: cannot read the file ({type(exc).__name__})") from None
