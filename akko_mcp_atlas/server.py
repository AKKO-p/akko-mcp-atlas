"""Server assembly.

`build_server` creates the MCPServer instance, the Atlas client and the identity of the
calls, registers the built-in tools, then applies any extra tool registrars a product
wants to add. Registrars add tools; extensions add the rest, never in place of the core.

A registrar is ``(mcp, client)`` or ``(mcp, client, tools)``: ``client`` is the
`AtlasClient`, ``tools`` the `AtlasTools` (``tools.identity.credentials()`` gives the
credentials of the current call). Either way, every tool it adds through ``mcp.tool()`` or
``mcp.add_tool()`` is audited like a built-in one and runs through the same gate. A tool
added with ``mcp.tool()`` or ``mcp.add_tool()`` keeps the SDK's default and may pass
``structured_output=False``.

Extensions (see `akko_mcp_atlas.extensions`) are applied here too: the audit they wrap and
their tool registrars, which run before the plugins'.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence, Tuple

from . import __version__, spans
from .atlas.account import AccountGuard
from .atlas.client import AtlasClient
from .atlas.identity import CallIdentity
from .atlas.settings import AtlasSettings, read_settings
from .audit import (
    TRACE_FROM_CLIENT,
    TRACE_FROM_EDGE,
    edge_trace,
    mcp_client_label,
    parse_traceparent,
    reset_current_mcp_client,
    reset_current_rpc,
    reset_current_trace,
    set_current_mcp_client,
    set_current_rpc,
    set_current_trace,
    tool_label,
)
from .config import BUILTIN_TOOLS, JWT, Config, names_of
from .execution import CallGate
from .extensions import Extension
from .token_exchange import TokenExchange
from .tooling import (
    CANCELLED,
    INVALID_ARGUMENTS,
    UNKNOWN_TOOL,
    Registrar,
    audited,
    expect_tool_call,
    refusal_event,
    stop_expecting,
    tool_call_reached,
)
from .tools import AtlasTools, register_tools

log = logging.getLogger(__name__)

# A tool registrar receives (mcp, client) or (mcp, client, tools) and adds its tools.
ToolRegistrar = Callable[..., None]


def _default_mcp_factory(
    name: str,
    instructions: str | None = None,
):  # pragma: no cover - production factory (real MCPServer), proven by running it
    # Lazy import: the SDK server is only needed for real assembly, which keeps
    # build_server testable through an injected mcp_factory.
    from mcp.server.mcpserver import MCPServer

    return MCPServer(name, instructions=instructions, version=__version__)


# How an agent reads the catalogue in few calls, each line with the tool it speaks of.
_GUIDANCE = (
    (
        "list_catalog_tables",
        "To list the tables of a schema, call list_catalog_tables once with schema alone: it "
        "answers all of them, Hive and Iceberg, with their comments, owners and classifications, "
        "so do not open each table.",
    ),
    (
        "describe_catalog_tables",
        "To read the columns of several tables, give them all to one describe_catalog_tables "
        "call, as schema.table.",
    ),
    ("get_entities", "To read several entities, give their GUIDs to one get_entities call."),
    (
        "search_entities",
        "search_entities looks for words, in names and descriptions; its database argument lists "
        "what one database holds. It also filters by owner, label, date of change, and what has "
        "no description or no owner.",
    ),
    (
        "get_catalog_overview",
        "To know how many tables or classified entities the catalogue holds, call "
        "get_catalog_overview: never count them page by page.",
    ),
)
_GUIDANCE_END = (
    "When an answer has next_offset, ask for the next page with it. When an answer is empty or "
    "has a hint, follow the hint once; never send the same call again."
)


def guidance_for(config: Config) -> str:
    """How to read the catalogue in few calls, of the tools ``config`` exposes only; empty when
    it exposes none of those the guidance speaks of."""
    exposed = config.exposed_tools()
    lines = [line for tool, line in _GUIDANCE if tool in exposed]
    return " ".join([*lines, _GUIDANCE_END]) if lines else ""


def instructions_for(config: Config, settings: Optional[AtlasSettings] = None) -> str:
    """What the server tells every MCP host at initialization: the warnings of its
    configuration (see ``Config.warnings``, without the name of the service account) and of
    its Atlas connection
    (``AtlasSettings.warnings``), how to read the catalogue in few calls (``guidance_for``), and
    the built-in tools it exposes when the administrator chose fewer than all of them."""
    parts = []
    warnings = [
        *config.warnings(for_hosts=True),
        *(settings.warnings() if settings is not None else []),
    ]
    if warnings:
        parts.append(
            "WARNING, set by the administrator of this server: " + "; ".join(warnings) + "."
        )
    guidance = guidance_for(config)
    if guidance:
        parts.append(guidance)
    if config.tools_restricted():
        parts.append(
            "The administrator of this server exposes these tools only: "
            + ", ".join(config.exposed_tools())
            + "."
        )
    return " ".join(parts)


class _AuditedServer:
    """The MCP server as a tool plugin sees it: every tool it adds is audited, runs through
    the same gate, and is due within the same time budget as a built-in one. The SDK's
    default for structured output is kept; a plugin may pass ``structured_output=False`` to
    send its answers once, as text."""

    def __init__(
        self,
        mcp: Any,
        audit: Any,
        budget_seconds: float,
        max_names: int,
        identity_mode: str = "",
        gate: Any = None,
    ) -> None:
        self._mcp, self._audit, self._budget = mcp, audit, budget_seconds
        self._max_names, self._identity_mode = max_names, identity_mode
        self._gate = gate
        self.names: list[str] = []  # the tools a plugin or an extension added

    def tool(self, *args: Any, **kwargs: Any) -> Callable[[Callable], Callable]:
        """The server's ``tool`` decorator, with the audit wrapped around the function."""
        register = self._mcp.tool(*args, **kwargs)
        name = kwargs.get("name") or (args[0] if args else None)

        def deco(fn: Callable) -> Callable:
            self.names.append(name or fn.__name__)
            return register(
                audited(
                    self._audit,
                    fn,
                    name=name,
                    budget_seconds=self._budget,
                    max_names=self._max_names,
                    identity_mode=self._identity_mode,
                    gate=self._gate,
                )
            )

        return deco

    def add_tool(self, fn: Callable, *args: Any, **kwargs: Any) -> Any:
        """The server's ``add_tool``, with the audit wrapped around the function."""
        name = kwargs.get("name") or (args[0] if args else None)
        self.names.append(name or fn.__name__)
        wrapped = audited(
            self._audit,
            fn,
            name=name,
            budget_seconds=self._budget,
            max_names=self._max_names,
            identity_mode=self._identity_mode,
            gate=self._gate,
        )
        return self._mcp.add_tool(wrapped, *args, **kwargs)

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._mcp, attr)


class RequestBinding:
    """The SDK middleware that binds, while a message is handled, what the audit line says of
    the request (see ``bind_mcp_client``); ``metrics``, when given, count the trace contexts
    ignored as invalid.

    With ``audit``, a ``tools/call`` the SDK answers without running a tool of this server
    still leaves its line: a ``refused`` one, ``unknown_tool`` for a name outside ``tools``
    (the tools exposed, set once they are known), ``invalid_arguments`` for arguments the
    tool's input schema refuses, ``cancelled`` for a call cancelled before its tool ran. A
    call that reached its tool writes its own line, and this one writes none."""

    def __init__(self, metrics: Any = None, audit: Any = None, identity_mode: str = "") -> None:
        """Bind for ``audit``, whose refused lines name ``identity_mode``."""
        self._metrics, self._audit, self._identity_mode = metrics, audit, identity_mode
        self.tools: frozenset[str] = frozenset()

    async def __call__(self, ctx: Any, call_next: Callable[[Any], Any]) -> Any:
        """Handle one message with its request bound."""
        params = getattr(getattr(ctx, "session", None), "client_params", None)
        info = getattr(params, "client_info", None)
        token = set_current_mcp_client(
            mcp_client_label(getattr(info, "name", None), getattr(info, "version", None))
        )
        rpc = set_current_rpc(
            getattr(ctx, "protocol_version", None), getattr(ctx, "request_id", None)
        )
        trace = set_current_trace(*_trace_of(getattr(ctx, "meta", None), self._metrics))
        watched = self._audit is not None and getattr(ctx, "method", None) == "tools/call"
        expected = expect_tool_call() if watched else None
        cancelled = False
        try:
            return await call_next(ctx)
        except BaseException as exc:
            cancelled = isinstance(exc, asyncio.CancelledError)
            raise
        finally:
            if expected is not None:
                if not tool_call_reached():
                    self._refused(getattr(ctx, "params", None), cancelled)
                stop_expecting(expected)
            reset_current_trace(trace)
            reset_current_rpc(rpc)
            reset_current_mcp_client(token)

    def _refused(self, params: Any, cancelled: bool) -> None:
        """Write the line of a tools/call that ran no tool of this server, and count it."""
        name = params.get("name") if isinstance(params, Mapping) else None
        if cancelled:
            reason = CANCELLED
        elif isinstance(name, str) and name in self.tools:
            reason = INVALID_ARGUMENTS
        else:
            reason = UNKNOWN_TOOL
        if self._metrics is not None:
            self._metrics.refusals.labels(reason=reason).inc()
        try:
            self._audit.record(refusal_event(tool_label(name), reason, self._identity_mode))
        except Exception as exc:  # noqa: BLE001 - the answer stands whatever the sink does
            log.error(
                "the audit line of a refused tool call was not written: %s", type(exc).__name__
            )


def request_binding(metrics: Any = None) -> RequestBinding:
    """The binding of the request (`RequestBinding`) without an audit of its own."""
    return RequestBinding(metrics)


def _trace_of(meta: Any, metrics: Any) -> tuple[str, str, str]:
    """The trace context of a message: the ``traceparent`` of its ``_meta`` (``client``),
    else the header a trusted proxy set (``edge``), else none. An invalid ``traceparent`` in
    ``_meta`` is ignored and counted. ``tracestate`` and ``baggage`` are never read."""
    value = meta.get("traceparent") if isinstance(meta, Mapping) else None
    if value is not None:
        ids = parse_traceparent(value)
        if ids is not None:
            return (*ids, TRACE_FROM_CLIENT)
        if metrics is not None:
            metrics.trace_context_invalid.inc()
    edge = edge_trace()
    if edge[0]:
        return (*edge, TRACE_FROM_EDGE)
    return ("", "", "")


# The binding without metrics: the MCP client as it declared itself (``clientInfo``: at
# initialization, or in the request's ``_meta`` from the 2026-07-28 revision), its name and
# version, bounded, for the audit line; the protocol revision of the message and its JSON-RPC
# id; and the trace context the request carried. Declared, never verified: any client may
# write any name, any id and any trace.
bind_mcp_client = request_binding()


def _takes_tools(registrar: Any) -> bool:
    """True when the registrar accepts a third positional argument, the `AtlasTools`."""
    try:
        inspect.signature(registrar).bind(None, None, None)
    except (TypeError, ValueError):
        return False
    return True


def _expose(config: Config, mcp: Any, added: list[str]) -> list[str]:
    """Remove the tools the configuration leaves out (``Config.exposed_tools``, and the
    added tools ``MCP_EXCLUDE_TOOLS`` names): a tool left out is absent from tools/list,
    and a call to it is refused as one to an unknown tool. An excluded name that is no
    tool of this server, or nothing left to expose, refuses to start. Returns the tools
    exposed: the built-in ones, then the added ones, in the order they were registered."""
    exposed = set(config.exposed_tools())
    for name in BUILTIN_TOOLS:
        if name not in exposed:
            mcp.remove_tool(name)
    excluded = set(names_of(config.exclude_tools))
    for name in sorted(excluded - set(BUILTIN_TOOLS)):
        if name not in added:
            raise ValueError(
                f"MCP_EXCLUDE_TOOLS names {name!r}, which is no tool of this server; the tools "
                f"are {', '.join([*BUILTIN_TOOLS, *added])}"
            )
        mcp.remove_tool(name)
    if not exposed and not set(added) - excluded:
        raise ValueError("MCP_TOOLSETS, MCP_TOOLS and MCP_EXCLUDE_TOOLS leave no tool exposed")
    return [*config.exposed_tools(), *[name for name in added if name not in excluded]]


def build_server(
    config: Config,
    *,
    settings: Optional[AtlasSettings] = None,
    extra_tool_registrars: Iterable[ToolRegistrar] = (),
    mcp_factory: Callable[..., Any] = _default_mcp_factory,
    metrics: Any = None,
    audit: Any = None,
    extensions: Sequence[Extension] = (),
    gate: CallGate | None = None,
    tools_exposed: Callable[[list[str]], None] | None = None,
    transport: Any = None,
    exchange: Optional[TokenExchange] = None,
) -> Tuple[Any, AtlasClient]:
    """Assemble the server. ``settings`` are the Atlas connection's (`read_settings` of the
    environment when not given); ``mcp_factory`` is injectable so assembly can be tested
    without depending on an SDK version. ``metrics``, when given, count the requests sent
    to Atlas; ``audit``, when given, receives one record per tool call, a plugin's included,
    through whatever the extensions wrap around it. A setting no server can serve refuses to
    start (``Config.problems``, ``read_settings``), and so does an identity mode that cannot
    serve its settings. The warnings of the configuration (``Config.warnings`` and the
    connection's) go to every host in the instructions of the initialization:
    ``mcp_factory`` then receives them as ``instructions``. Every tool call, a plugin's
    included, runs through ``gate``, by default the one the configuration sets
    (``CallGate.from_config``). ``tools_exposed``, when given, receives the names of the
    tools the server exposes once they are known. ``transport`` replaces the network of the
    Atlas client (tests); ``exchange``, the token exchange of the ``jwt`` mode (by default,
    the one ``ATLAS_TOKEN_EXCHANGE_*`` configure)."""
    problems = [*config.problems(), *spans.problems(config)]
    if problems:
        raise ValueError("; ".join(problems))
    if settings is None:
        settings = read_settings(os.environ)
    if settings.identity_mode != config.identity_mode:
        raise ValueError(
            f"the Atlas connection is read for ATLAS_IDENTITY_MODE={settings.identity_mode}, "
            f"the server for {config.identity_mode}"
        )
    if config.identity_mode == JWT and exchange is None:
        exchange = TokenExchange(
            config, observe=metrics.token_exchanged if metrics is not None else None
        )
    if exchange is not None:
        exchange.describe()  # a setting the exchange cannot work with refuses to start
    instructions = instructions_for(config, settings)
    mcp = (
        mcp_factory(config.server_name, instructions=instructions)
        if instructions
        else mcp_factory(config.server_name)
    )
    exts = tuple(extensions)
    if gate is None:
        gate = CallGate.from_config(config, metrics)
    observe = metrics.atlas_request if metrics is not None else None
    failover = metrics.failed_over if metrics is not None else None
    guard = AccountGuard(
        settings.secret_stamp,
        trial_seconds=settings.timeout_seconds,
        observe=metrics.account_held.set if metrics is not None else None,
    )
    client = AtlasClient(
        settings, transport=transport, observe=observe, failover=failover, guard=guard
    )
    identity = CallIdentity(settings, exchange)
    if audit is not None:
        for ext in exts:
            audit = ext.wrap_audit(audit)
    # The MCP SDK's spans carry the message of an unexpected exception: never sent. With
    # MCP_OTEL=on, the server's own span wraps each request, inside the binding it reads.
    spans.drop_sdk_spans(mcp)
    middleware = getattr(mcp, "middleware", None)
    binding = RequestBinding(metrics, audit, config.identity_mode)
    if isinstance(middleware, list):
        middleware.append(binding)
        if config.otel == "on":
            middleware.append(spans.server_spans(config.identity_mode, config.transport))
    tools = AtlasTools(client, identity, config)
    register_tools(
        Registrar(
            mcp,
            audit=audit,
            call_timeout_seconds=config.call_timeout_seconds,
            audit_max_names=config.audit_max_names,
            identity_mode=config.identity_mode,
            gate=gate,
        ),
        tools,
    )
    plugin_view = _AuditedServer(
        mcp,
        audit,
        config.call_timeout_seconds,
        config.audit_max_names,
        config.identity_mode,
        gate,
    )
    registrars = [r for ext in exts for r in ext.tool_registrars()]
    for registrar in [*registrars, *extra_tool_registrars]:
        if _takes_tools(registrar):
            registrar(plugin_view, client, tools)
        else:
            registrar(plugin_view, client)
    exposed = _expose(config, mcp, plugin_view.names)
    binding.tools = frozenset(exposed)
    if tools_exposed is not None:
        tools_exposed(exposed)
    return mcp, client
