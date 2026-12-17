"""Run the server: ``akko-mcp-atlas`` or ``python -m akko_mcp_atlas``.

``--version`` prints the version; ``--check`` reads the configuration, builds
the guards and reports the effective settings without secrets, then exits
(2 when something would refuse to start). Both never open a port.

Reads the configuration from the environment, builds the Atlas client and the
tools, mounts the identity guard on the served transport, and serves the
health endpoints on a second port so a liveness probe never depends on Atlas.

Everything here is glue over pieces that carry their own tests; the one
decision that matters — the guard on the served transport — lives in
``akko_mcp_atlas.app`` and is tested there.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time
from collections.abc import Callable
from typing import Any, Mapping, Optional

import uvicorn
from uvicorn.config import STARTUP_FAILURE

from . import OTEL_DROPPED, __version__, spans
from .app import adds_tools, build_asgi_app, run_stdio, transports_supported
from .atlas.doas import DoAsGate, ImpersonationUnchecked, impersonation_problem
from .atlas.settings import AtlasSettings, read_settings
from .audit import AUDIT_VERSION, MAX_LINE_BYTES, LoggingAudit
from .auth import accepted_audiences, build_auth
from .config import IMPERSONATION, JWT, Config, parse_jwt_algorithms, proxy_networks
from .execution import CallGate
from .extensions import Extension, extension_names, load_extensions
from .health import LoopWatch, build_health_app, ping_atlas
from .http_limits import body_limit
from .lifecycle import STOP_ERROR, STOP_SIGNAL, atlas_fields, start_fields, stop_reason
from .log_writer import AuditGuard, LineWriter
from .logs import configure_logging, uvicorn_log_config
from .metrics import Metrics
from .otel import DROPPED_NOTICE
from .plugins import tool_registrars
from .server import build_server
from .shutdown import (
    CANCEL_SECONDS,
    Drain,
    Handling,
    StdioStop,
    force_exit,
    http_config,
    reserve_port,
    serve,
)
from .token_exchange import TokenExchange


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse the command line; ``--version`` prints and exits."""
    parser = argparse.ArgumentParser(
        prog="akko-mcp-atlas",
        description="Read-only MCP server for Apache Atlas: each request is sent as the verified "
        "caller.",
    )
    parser.add_argument("--version", action="version", version=f"akko-mcp-atlas {__version__}")
    parser.add_argument(
        "--check",
        action="store_true",
        help="validate the configuration, print the effective settings without secrets, exit",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="with --check: exit 2 also when Atlas does not answer as an active server",
    )
    return parser.parse_args(argv)


def _audiences(extensions: list[Extension]) -> list[str]:
    return [a for ext in extensions for a in ext.audiences()]


def _limit(seconds: float) -> str:
    return f"within {seconds:g} s" if seconds > 0 else "without a time limit"


def _algorithms(config: Config) -> list[str]:
    """The token algorithms the server applies, or the raw setting when it is a problem."""
    try:
        return parse_jwt_algorithms(config.jwt_algorithms)
    except ValueError:
        return [config.jwt_algorithms]


def _client_address_line(config: Config) -> str:
    """Where the audit reads the client's address: the networks of ``MCP_TRUSTED_PROXIES``,
    as parsed (a value that does not parse is a problem of its own), or the peer."""
    try:
        networks = proxy_networks(config.trusted_proxies)
    except ValueError:
        return "an invalid MCP_TRUSTED_PROXIES"
    if not networks:
        return "the peer (no trusted proxy)"
    return "X-Forwarded-For behind " + ",".join(str(net) for net in networks)


def _atlas_reachable(settings: AtlasSettings, timeout: float) -> str:
    """``reachable``, or ``UNREACHABLE: <code>`` when Atlas does not answer as an active
    server within ``timeout`` (``ping_atlas``)."""
    from .health import readiness_code

    try:
        ping_atlas(settings, timeout)
    except Exception as exc:  # noqa: BLE001 - any failure is reported, never raised
        code = readiness_code(exc)
        if code == "atlas_auth_failed":
            return (
                f"UNREACHABLE: {code} (Atlas refused the server's account: check ATLAS_USER "
                "and its password, or the Knox token)"
            )
        return f"UNREACHABLE: {code}"
    return "reachable"


def check_config(
    config: Config,
    *,
    strict: bool = False,
    env: Optional[Mapping[str, str]] = None,
) -> int:
    """Print the effective configuration without secrets; 0 if it would start, 2 otherwise.

    With ``strict``, Atlas is asked whether it is ready (``GET admin/status``, then
    ``admin/version`` with the server's account), and an answer other than an active server
    that accepts the account makes it 2 too."""
    env = os.environ if env is None else env
    problems: list[str] = [*config.problems(), *spans.problems(config)]
    extensions: list[Extension] = []
    try:
        extensions = load_extensions(config, env)
    except ValueError as exc:
        problems.append(str(exc))
    settings: Optional[AtlasSettings] = None
    atlas: list[str] = []
    try:
        settings = read_settings(env)
        atlas = settings.describe()
    except ValueError as exc:
        problems.append(str(exc))
    if config.identity_mode == JWT:
        try:
            atlas.extend(TokenExchange(config).describe())
        except ValueError as exc:
            problems.append(str(exc))
    lines = [
        f"transport: {config.transport} (port {config.mcp_port}, health {config.health_port})",
        f"identity mode: {config.identity_mode}, read_only={config.read_only}",
        *atlas,
        f"auth: enabled={config.auth_enabled} required={config.auth_required} "
        f"jwks={config.jwks_url or '-'} issuer={config.oidc_issuer or '-'} "
        f"audience={config.oidc_audience or '-'} resource={config.resource_url or '-'}",
        "audiences accepted: "
        + (", ".join(accepted_audiences(config, _audiences(extensions))) or "-"),
        f"token signatures: {','.join(_algorithms(config))}; user from: {config.jwt_user_claim}; "
        f"client from: {','.join(config.client_claims())}; scopes from: "
        f"{','.join(config.scope_claims())}",
        f"user token (stdio): {'set' if config.user_token else '-'}",
        "tool call time budget: "
        + (
            f"{config.call_timeout_seconds:g} s, every Atlas request of the call included"
            if config.call_timeout_seconds > 0
            else "none"
        ),
        "instances: "
        + (
            "streamable HTTP without a session (MCP_STATELESS_HTTP): any replica answers"
            if config.stateless_http
            else "streamable HTTP with sessions kept in this process: clients of a 2025 "
            "revision need an affinity to one replica"
        )
        + f"; on SIGTERM {config.shutdown_delay_seconds:g} s of answers that close their "
        f"connection, then {config.shutdown_timeout():g} s for the calls in flight, then they "
        "are cancelled",
        f"HTTP requests: headers received {_limit(config.request_header_seconds)}, a body "
        f"of {body_limit(config, other_tools=adds_tools(config, extensions))} bytes at most "
        f"received {_limit(config.request_body_seconds)}",
        f"search: {config.search_limit} entities a page by default, {config.search_max_limit} "
        f"at most, offsets up to {config.search_max_offset}; search text up to "
        f"{config.query_max_chars} characters, DSL queries up to {config.dsl_max_chars}",
        f"lineage: depth {config.lineage_depth} by default, {config.lineage_max_depth} at most, "
        f"{config.lineage_max_entities} entities at most",
        f"answers: up to {config.max_result_bytes} bytes of JSON, {config.max_relations} "
        f"related entities a relation, {config.audit_events} audit events by default "
        f"({config.audit_events_max} at most), text cut at {config.text_chars} characters, "
        "invisible characters removed",
        f"audit: line version {AUDIT_VERSION}, numbered (instance, seq), at most "
        f"{MAX_LINE_BYTES} bytes; up to {config.audit_max_names} names a list, the rest "
        "counted; refusals audited, "
        + (
            f"{config.audit_refusals_per_minute} a minute for one reason and caller, the others "
            "counted"
            if config.audit_refusals_per_minute
            else "each of them"
        )
        + "; "
        + (
            "no call served unless its line is written (MCP_AUDIT_REQUIRED=true)"
            if config.audit_required
            else "a call is served even when its line cannot be written"
        )
        + "; log lines "
        + ("JSON (MCP_LOG_FORMAT=json)" if config.log_format == "json" else config.log_format)
        + f" at {config.log_level.lower()}, the MCP SDK's at {config.sdk_log_level.lower()}"
        + (
            " (it writes session ids, and at debug the requests, arguments included)"
            if config.sdk_log_level in ("DEBUG", "INFO")
            else ""
        )
        + ", the audit's at every level; client address from "
        + _client_address_line(config),
        "tools exposed: "
        + (", ".join(config.exposed_tools()) or "none")
        + (" (all of them)" if not config.tools_restricted() else "")
        + (f"; excluded: {config.exclude_tools}" if config.exclude_tools.strip() else ""),
        f"tool plugins: {config.tool_plugins or 'none'}",
        spans.check_line(config),
        f"extensions: {', '.join(extension_names(config.extensions)) or 'none'}",
        *[line for ext in extensions for line in ext.check_lines()],
    ]
    warnings = [*config.warnings(), *(settings.warnings() if settings is not None else [])]
    if strict and settings is not None:
        reach = _atlas_reachable(settings, config.ready_timeout_seconds)
        lines.append(f"atlas readiness: {reach}")
        if reach.startswith("UNREACHABLE:"):
            problems.append(f"Atlas is not ready: {reach.split(': ', 1)[1]}")
        elif settings.identity_mode == IMPERSONATION:
            refused = impersonation_problem(settings)
            lines.append(f"atlas doAs: {'NOT HONOURED' if refused else 'honoured'}")
            if refused:
                problems.append(refused)
    if settings is not None and settings.identity_mode != config.identity_mode:
        problems.append("ATLAS_IDENTITY_MODE is read differently by the server and the connection")
    if config.transport not in transports_supported():
        problems.append(
            f"MCP_TRANSPORT {config.transport!r} is not one of {', '.join(transports_supported())}"
        )
    if config.transport == "stdio" and config.auth_required and not config.user_token:
        problems.append("MCP_TRANSPORT=stdio with MCP_AUTH_REQUIRED=true needs MCP_USER_TOKEN")
    try:
        build_auth(config, _audiences(extensions))
    except ValueError as exc:
        problems.append(str(exc))
    try:
        tool_registrars({"MCP_TOOL_PLUGINS": config.tool_plugins})
    except ValueError as exc:
        problems.append(str(exc))
    print("\n".join(lines))
    for warning in [*warnings, *([DROPPED_NOTICE] if OTEL_DROPPED else [])]:
        print(f"WARNING: {warning}")
    for problem in problems:
        print(f"PROBLEM: {problem}")
    return 2 if problems else 0


def _level(name: str, default: int) -> int:
    """The logging level named ``name`` (one of `LOG_LEVELS`, checked at start), else
    ``default``."""
    level = logging.getLevelName(name)
    return level if isinstance(level, int) else default


def main() -> None:  # pragma: no cover - process glue, proven by running it
    """Read the configuration, assemble the server and serve on the configured transport."""
    args = parse_args()
    if args.check:
        sys.exit(check_config(Config.from_env(), strict=args.strict))
    config = Config.from_env()
    metrics = Metrics()
    writer = LineWriter(
        sys.stderr,
        on_dropped=metrics.audit_lines_dropped.inc,
        on_failure=metrics.audit_write_failures.inc,
    )
    metrics.audit_stalled.set_function(writer.stalled)
    configure_logging(
        "json" if config.log_format == "json" else "text",
        _level(config.log_level, logging.INFO),
        sdk_level=_level(config.sdk_log_level, logging.WARNING),
        writer=writer,
    )
    log = logging.getLogger(__name__)
    if OTEL_DROPPED:
        log.warning(DROPPED_NOTICE)

    extensions = load_extensions(config, os.environ)
    settings = read_settings(os.environ)
    # In the impersonation mode, Atlas must serve the server's doAs as the user it names, or
    # every caller would read Atlas as another account: the server does not start when Atlas
    # answers otherwise. A silent Atlas (a restart, an outage) does not stop it: it starts not
    # ready, and no call acts as its caller until Atlas has served the check (DoAsGate).
    doas = DoAsGate(settings)
    try:
        refused = doas.check()
    except ImpersonationUnchecked as exc:
        refused = ""
        log.warning("%s: the server starts not ready and asks again before it serves", exc)
    if refused:
        log.error("the server does not start: %s", refused)
        sys.exit(STARTUP_FAILURE)
    audit = LoggingAudit(
        transport=config.transport,
        metrics=metrics,
        refusals_per_minute=config.audit_refusals_per_minute,
    )
    if not spans.problems(config):  # a problem stops build_server below, which says it
        spans.start(config)

    closing: list[bool] = []

    def close_client() -> None:
        # One close only: a stop may come by several of these paths, even during a close.
        if closing:
            return
        closing.append(True)
        client.close()

    # One gate for every tool call: its cancel_all is what a stop over HTTP calls.
    guard = AuditGuard(writer) if config.audit_required else None
    gate = CallGate.from_config(config, metrics, guard)
    exposed: list[str] = []
    mcp, client = build_server(
        config,
        gate=gate,
        extra_tool_registrars=tool_registrars({"MCP_TOOL_PLUGINS": config.tool_plugins}),
        metrics=metrics,
        audit=audit,
        extensions=extensions,
        tools_exposed=exposed.extend,
        settings=settings,
    )
    client.doas_ready = None if doas.passed() else doas.ensure
    # The Atlas client is closed once the server stops. Over HTTP, uvicorn shuts the app
    # down on SIGTERM, then lets the signal end the process: the close is in the app's
    # shutdown, and so is the server_stop line. Over stdio, SIGTERM and Ctrl+C cancel the
    # calls in flight and write the server_stop line, then the signal ends the process.
    handling = Handling()
    mcp.middleware.append(handling)
    if config.transport == "stdio":

        def end() -> bool:
            deadline = time.monotonic() + CANCEL_SECONDS
            gate.cancel_all(wait=CANCEL_SECONDS)
            handling.settle(deadline)  # the audit lines of the calls cancelled, before the last
            audit.stop(STOP_SIGNAL)
            if closing:
                return False
            close_client()
            # The spans not sent yet, for a moment only: their collector may not answer.
            sending = threading.Thread(target=spans.stop, daemon=True)
            sending.start()
            sending.join(CANCEL_SECONDS)
            writer.close()  # the process ends without another chance to write
            return True

        StdioStop(end).install()

    # Over HTTP, the app shuts down after a signal, or after a start that failed (a port in
    # use): the drain tells which.
    drain = Drain()

    def on_shutdown() -> None:
        audit.stop(STOP_SIGNAL if drain.signalled else STOP_ERROR)
        close_client()
        writer.close()  # uvicorn lets the signal end the process once the app is down

    def last_words() -> None:
        audit.stop(STOP_SIGNAL)
        writer.close()

    metrics.known_tools(exposed)
    metrics.built(__version__, config.identity_mode, config.transport)
    audit.start(start_fields(config, exposed, atlas_fields(settings), settings))
    ended: BaseException | None = None
    try:
        auth_provider = build_auth(config, _audiences(extensions), metrics.jwks_fetched)
        for warning in config.warnings():
            log.warning(warning)
        _serve(
            config,
            mcp,
            settings,
            client,
            auth_provider,
            extensions,
            metrics,
            audit,
            on_shutdown,
            gate,
            drain,
            writer,
            last_words,
            handling,
            doas,
        )
    except BaseException as exc:
        ended = exc
        raise
    finally:
        audit.stop(stop_reason(config.transport, ended))
        close_client()
        spans.stop()
        writer.close()


def _serve(  # pragma: no cover - process glue, proven by running it
    config: Config,
    mcp: Any,
    settings: AtlasSettings,
    client: Any,
    auth_provider: Any,
    extensions: list[Extension],
    metrics: Metrics,
    audit: LoggingAudit,
    on_shutdown: Callable[[], None],
    gate: CallGate,
    drain: Drain,
    writer: LineWriter,
    last_words: Callable[[], None],
    handling: Handling,
    doas: DoAsGate,
) -> None:
    """Serve on the configured transport until the server stops; over HTTP, a stop cancels
    the Atlas requests of the calls still running through ``gate``; ``last_words`` is what a
    forced exit still writes, and ``handling`` the messages under way."""
    log = logging.getLogger(__name__)
    log_config = uvicorn_log_config(config.log_format, writer)
    watch = LoopWatch()

    def pulse() -> None:
        watch.beat()
        audit.tick()

    def stopped() -> None:
        watch.end()
        on_shutdown()

    log.info(
        "tools exposed: %s%s",
        ",".join(config.exposed_tools()),
        f" and the plugins' tools ({config.tool_plugins})" if config.tool_plugins.strip() else "",
    )
    if config.transport == "stdio":
        log.info(
            "serving transport=stdio auth=%s strict=%s identity=%s",
            auth_provider is not None,
            config.auth_required,
            config.identity_mode,
        )
        run_stdio(
            config,
            mcp,
            auth_provider=auth_provider,
            extensions=extensions,
            audit=audit,
        )
        return

    try:
        health_socket = reserve_port(config.health_port)
    except OSError as exc:
        log.error(
            "the health port cannot be opened, so the server does not start: "
            "MCP_HEALTH_PORT=%d: %s",
            config.health_port,
            exc.strerror or exc,
        )
        stopped()
        sys.exit(STARTUP_FAILURE)  # as for the MCP port

    on_header_timeout = metrics.refusals.labels(reason="request_header_timeout").inc
    health = http_config(
        build_health_app(
            doas.ping(lambda timeout: ping_atlas(settings, timeout, guard=client.guard)),
            client=client,
            metrics=metrics,
            timeout=config.ready_timeout_seconds,
            cache_seconds=config.ready_cache_seconds,
            keep_seconds=config.ready_keep_seconds,
            watch=watch,
            audit_blocked=gate.guard.blocked if gate.guard is not None else None,
        ),
        header_seconds=config.request_header_seconds,
        on_header_timeout=on_header_timeout,
        log_level="warning",
        log_config=log_config,
    )
    threading.Thread(
        target=lambda: uvicorn.Server(health).run(sockets=[health_socket]), daemon=True
    ).start()

    app = build_asgi_app(
        config,
        mcp,
        auth_provider=auth_provider,
        extensions=extensions,
        on_shutdown=stopped,
        audit=audit,
        metrics=metrics,
        on_stop=lambda: gate.cancel_all(wait=CANCEL_SECONDS),
        pulse=pulse,
    )
    log.info(
        "serving transport=%s port=%d auth=%s strict=%s identity=%s extensions=%s",
        config.transport,
        config.mcp_port,
        auth_provider is not None,
        config.auth_required,
        config.identity_mode,
        ",".join(extension_names(config.extensions)) or "none",
    )
    serve(
        app,
        host="0.0.0.0",
        port=config.mcp_port,
        drain=drain,
        delay=config.shutdown_delay_seconds,
        timeout=config.shutdown_timeout(),
        header_seconds=config.request_header_seconds,
        on_header_timeout=on_header_timeout,
        force=lambda sig: force_exit(sig, gate.cancel_all, last_words),
        handling=handling if config.transport == "sse" else None,
        log_config=log_config,
    )


if __name__ == "__main__":  # pragma: no cover
    main()
