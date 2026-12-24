"""Doubles shared by the tests: an MCP server that captures tools, the core's configuration,
a request of a verified caller, and the tools over the fake Atlas.

It is not a test module: the tests of the tools, the server and the core use it.
"""

import asyncio
import functools
import inspect

from mcp.types import CallToolResult

from akko_mcp_atlas.atlas.client import AtlasClient
from akko_mcp_atlas.atlas.identity import CallIdentity
from akko_mcp_atlas.atlas.settings import read_settings
from akko_mcp_atlas.audit import InMemoryAudit, reset_current_request_id, set_current_request_id
from akko_mcp_atlas.auth import Principal
from akko_mcp_atlas.config import DEFAULT_TOOLSETS, TOOLSETS, Config
from akko_mcp_atlas.identity import reset_current_principal, set_current_principal
from akko_mcp_atlas.tooling import Registrar, _error_of
from akko_mcp_atlas.tools import AtlasTools, register_tools
from tests.atlas_double import FakeAtlas

# A service account over https, and the Trino catalog hive mapped to the cluster cm.
SERVICE_ENV = {
    "ATLAS_URL": "https://atlas.example:21443",
    "ATLAS_IDENTITY_MODE": "service",
    "ATLAS_USER": "svc",
    "ATLAS_PASSWORD": "pw",
    "ATLAS_CLUSTERS": '{"hive": "cm"}',
}


class ErrorText(str):
    """The text of an MCP tool error (``isError: true``) a tool answered: the JSON the agent
    reads, and ``is_error``."""

    is_error = True


def answered(out):
    """What the agent reads of a tool's answer ``out``: the text of an MCP tool error, as an
    `ErrorText`, else the answer itself. An ``{"error": …}`` answered without ``isError``
    fails the test: every error of a tool is an MCP tool error."""
    if isinstance(out, CallToolResult) and out.is_error:
        assert out.structured_content is None, "an error is text only"
        (block,) = out.content
        return ErrorText(block.text)
    assert _error_of(out) is None, f"an error answered without isError: {out!r}"
    return out


def called(fn):
    """A registered tool, a coroutine function, as a function a test calls: each call
    awaited in an event loop of its own, as the SDK awaits it, in a copy of the test's
    context (its caller, its request id), and its answer as the agent reads it (`answered`).
    Anything else is returned as it is."""
    if not inspect.iscoroutinefunction(fn):
        return fn

    @functools.wraps(fn)
    def call(*args, **kwargs):
        return answered(asyncio.run(fn(*args, **kwargs)))

    call.awaitable = fn
    return call


class FakeMCP:
    """Captures the functions decorated with @mcp.tool() so tests can call them directly."""

    def __init__(self):
        self.tools = {}
        self.annotations = {}
        self.docs = {}

    def tool(self, annotations=None, **kw):
        def deco(fn):
            self.tools[fn.__name__] = called(fn)
            self.annotations[fn.__name__] = annotations
            self.docs[fn.__name__] = fn.__doc__
            return fn

        return deco

    def remove_tool(self, name):
        for held in (self.tools, self.annotations, self.docs):
            del held[name]


def default_tools() -> list[str]:
    """The tools a server exposes when nothing is chosen, in order."""
    return [tool for group in DEFAULT_TOOLSETS for tool in TOOLSETS[group]]


def core_config(**over) -> Config:
    """The core's configuration of the tests, without any extension, with ``over``."""
    base = dict(
        identity_mode="service",
        call_timeout_seconds=0.0,
        atlas_user="svc",
        read_only=True,
        auth_enabled=False,
        server_name="t",
        health_port=3001,
        jwks_url="",
        oidc_issuer="",
        oidc_audience="",
        transport="streamable-http",
        mcp_port=3000,
        auth_required=False,
    )
    base.update(over)
    return Config(**base)


def settings(**env):
    """The settings of the service account of the tests, with ``env`` on top (a value None
    removes a setting)."""
    merged = {**SERVICE_ENV, **env}
    return read_settings({k: v for k, v in merged.items() if v is not None})


def in_request(fn, subject="alice_admin"):
    """``fn()`` inside a request of ``subject``, request id req-1."""
    t1 = set_current_principal(Principal(subject=subject, token_id="jti-9"))
    t3 = set_current_request_id("req-1")
    try:
        return fn()
    finally:
        reset_current_request_id(t3)
        reset_current_principal(t1)


def atlas_tools(fake=None, *, env=None, exchange=None, gate=None, **config):
    """The built-in tools over ``fake`` (a `FakeAtlas` by default), registered on a
    `FakeMCP` with an in-memory audit: ``(mcp, audit, fake, tools)``."""
    fake = fake if fake is not None else FakeAtlas()
    connection = settings(**(env or {}))
    cfg = core_config(identity_mode=connection.identity_mode, **config)
    client = AtlasClient(connection, transport=fake)
    tools = AtlasTools(client, CallIdentity(connection, exchange), cfg)
    mcp, audit = FakeMCP(), InMemoryAudit()
    register_tools(
        Registrar(
            mcp,
            audit=audit,
            call_timeout_seconds=cfg.call_timeout_seconds,
            audit_max_names=cfg.audit_max_names,
            identity_mode=cfg.identity_mode,
            gate=gate,
        ),
        tools,
    )
    return mcp, audit, fake, tools
