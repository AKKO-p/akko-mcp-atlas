"""MCP_LOG_LEVEL and MCP_SDK_LOG_LEVEL: the audit is written whatever the level, its write
failures are counted, and no level writes a query, a token or a value read."""

from __future__ import annotations

import io
import json
import logging
import socket
import threading
import time

import jwt as pyjwt
import pytest
import uvicorn
from cryptography.hazmat.primitives.asymmetric import rsa

from akko_mcp_atlas import logs
from akko_mcp_atlas.app import build_asgi_app
from akko_mcp_atlas.audit import AuditEvent, InMemoryAudit, LoggingAudit
from akko_mcp_atlas.auth import JwksJwtAuth
from akko_mcp_atlas.config import LOG_LEVELS
from akko_mcp_atlas.metrics import Metrics
from akko_mcp_atlas.server import build_server
from tests.atlas_double import TABLE_GUID, FakeAtlas, table_entity
from tests.tool_doubles import SERVICE_ENV, core_config, settings

_NAMES = ("", "mcp", "mcp.audit", *logs.QUIET_LIBRARIES)


@pytest.fixture
def restored():
    """Every logger the tests touch, as it was."""
    saved = {}
    for name in _NAMES:
        log = logging.getLogger(name)
        saved[name] = (list(log.handlers), log.level, log.propagate)
    yield
    for name, (handlers, level, propagate) in saved.items():
        log = logging.getLogger(name)
        for handler in list(log.handlers):
            log.removeHandler(handler)
        for handler in handlers:
            log.addHandler(handler)
        log.setLevel(level)
        log.propagate = propagate


def _event() -> AuditEvent:
    return AuditEvent(request_id="r", tool="get_entity", subject="alice", ok=True)


@pytest.mark.parametrize("level", LOG_LEVELS)
def test_the_audit_is_written_whatever_the_level(restored, capsys, level):
    logs.configure_logging("json", getattr(logging, level))
    LoggingAudit().record(_event())
    logging.getLogger("akko_mcp_atlas.anything").info("technical-info-line")
    err = capsys.readouterr().err
    audit = [json.loads(line) for line in err.splitlines() if '"mcp.audit"' in line]
    assert len(audit) == 1 and audit[0]["event"] == "tool_call"
    assert ("technical-info-line" in err) == (level in ("DEBUG", "INFO"))


def test_the_audit_does_not_reach_the_root_handler_twice(restored, capsys):
    logs.configure_logging("text", logging.DEBUG)
    LoggingAudit().record(_event())
    assert capsys.readouterr().err.count("mcp.audit") == 1


def test_the_sdk_loggers_follow_their_own_level_not_the_audits(restored):
    logs.configure_logging("text", logging.DEBUG, sdk_level=logging.WARNING)
    assert logging.getLogger("mcp.server.lowlevel").getEffectiveLevel() == logging.WARNING
    assert logging.getLogger("mcp.audit").getEffectiveLevel() == logging.INFO
    logs.configure_logging("text", logging.INFO, sdk_level=logging.DEBUG)
    assert logging.getLogger("mcp.server.lowlevel").getEffectiveLevel() == logging.DEBUG


@pytest.mark.parametrize("name", logs.QUIET_LIBRARIES)
def test_the_libraries_that_write_requests_stay_at_warning_even_in_debug(restored, name):
    logs.configure_logging("text", logging.DEBUG)
    assert logging.getLogger(name).getEffectiveLevel() == logging.WARNING
    logs.configure_logging("text", logging.ERROR)
    assert logging.getLogger(name).getEffectiveLevel() == logging.ERROR


def test_a_line_the_audit_fails_to_write_is_counted(restored, monkeypatch):
    metrics = Metrics()
    broken = io.StringIO()
    broken.close()  # writing to it raises
    monkeypatch.setattr(logging, "raiseExceptions", False)
    logs.configure_logging(
        "json", logging.INFO, on_audit_failure=metrics.audit_write_failures.inc, stream=broken
    )
    LoggingAudit().record(_event())
    assert metrics.registry.get_sample_value("mcp_atlas_audit_write_failures_total") == 1


def test_a_line_not_written_without_a_counter_is_only_reported(monkeypatch):
    broken = io.StringIO()
    broken.close()
    monkeypatch.setattr(logging, "raiseExceptions", False)
    handler = logs.AuditHandler(broken)
    handler.handle(logging.makeLogRecord({"msg": "line"}))  # no counter: nothing raises


def test_the_levels_are_read_and_checked():
    assert core_config().log_level == "INFO" and core_config().sdk_log_level == "WARNING"
    assert any("MCP_LOG_LEVEL" in p for p in core_config(log_level="LOUD").problems())
    assert any("MCP_SDK_LOG_LEVEL" in p for p in core_config(sdk_log_level="x").problems())


def test_a_level_is_read_by_its_name_and_falls_back_otherwise():
    from akko_mcp_atlas.__main__ import _level

    assert _level("DEBUG", logging.INFO) == logging.DEBUG
    assert _level("LOUD", logging.WARNING) == logging.WARNING


@pytest.mark.parametrize(
    "sdk, warned", [("WARNING", False), ("INFO", True), ("DEBUG", True), ("ERROR", False)]
)
def test_check_says_the_levels_and_what_a_low_sdk_level_writes(capsys, sdk, warned):
    from akko_mcp_atlas.__main__ import check_config

    check_config(core_config(sdk_log_level=sdk, log_level="WARNING"), env=SERVICE_ENV)
    out = capsys.readouterr().out
    assert f"at warning, the MCP SDK's at {sdk.lower()}" in out
    assert ("arguments included" in out) == warned
    assert "the audit's at every level" in out


_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_ISS, _AUD = "https://idp.test/realms/t", "mcp"


class _Keys:
    def get_signing_key_from_jwt(self, token):
        return type("K", (), {"key": _KEY.public_key()})()


def _token(user: str) -> str:
    claims = {"iss": _ISS, "aud": _AUD, "exp": int(time.time()) + 600, "sub": user, "jti": "j-1"}
    return pyjwt.encode(claims, _KEY, algorithm="RS256")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _served(fake: FakeAtlas):
    """The real server over streamable HTTP, a verified caller required, reading ``fake``;
    returns its url, its audit and the uvicorn server."""
    port = _free_port()
    config = core_config(
        auth_enabled=True,
        auth_required=True,
        jwks_url="https://idp.test/jwks",
        oidc_issuer=_ISS,
        oidc_audience=_AUD,
        mcp_port=port,
    )
    audit = InMemoryAudit()
    mcp, _ = build_server(config, settings=settings(), transport=fake, audit=audit)
    provider = JwksJwtAuth(config.jwks_url, _ISS, _AUD, jwks_client=_Keys())
    app = build_asgi_app(config, mcp, auth_provider=provider, audit=audit)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    return f"http://127.0.0.1:{port}/mcp", audit, server


@pytest.mark.parametrize("level", LOG_LEVELS)
def test_no_level_writes_a_query_a_token_or_a_value_read(restored, capsys, level):
    """Real calls by the real MCP client, the logs configured as the server configures them:
    the DSL query, the description read from Atlas and the bearer token never reach stderr,
    at any level of the technical log."""
    import anyio
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared._httpx_utils import create_mcp_http_client

    query_canary, value_canary, bearer = "QUERY-CANARY-91c4", "VALUE-CANARY-5e7a", _token("alice")
    entity = table_entity()
    entity["entity"]["attributes"]["description"] = value_canary
    logs.configure_logging("json", getattr(logging, level))
    url, audit, server = _served(FakeAtlas({f"/v2/entity/guid/{TABLE_GUID}": entity}))
    headers = {"Authorization": f"Bearer {bearer}"}

    async def go():
        http = create_mcp_http_client(headers=headers)
        async with streamable_http_client(url, http_client=http) as (read, write, *_):
            async with ClientSession(read, write) as s:
                await s.initialize()
                await s.call_tool(
                    "search_dsl", {"query": f'hive_table where name = "{query_canary}"'}
                )
                reply = await s.call_tool("get_entity", {"guid": TABLE_GUID})
                assert value_canary in reply.content[0].text, "the value was read"

    try:
        anyio.run(go)
    finally:
        server.should_exit = True
    err = capsys.readouterr().err
    assert [event.tool for event in audit.events] == ["search_dsl", "get_entity"]
    assert all(event.ok for event in audit.events)
    for secret in (query_canary, value_canary, bearer, "eyJ"):
        assert secret not in err, f"{secret[:12]} in the log at {level}"


def test_a_json_line_carries_the_exception_of_its_record():
    """A technical error logged with its exception keeps the trace in its own field."""
    try:
        raise RuntimeError("the reason")
    except RuntimeError:
        import sys

        record = logging.makeLogRecord(
            {"name": "akko_mcp_atlas.x", "msg": "failed", "exc_info": sys.exc_info()}
        )
    line = json.loads(logs.JsonFormatter().format(record))
    assert (line["msg"], line["logger"]) == ("failed", "akko_mcp_atlas.x")
    assert "RuntimeError: the reason" in line["exc"]
