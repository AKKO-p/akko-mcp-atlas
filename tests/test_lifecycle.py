"""The server's start and stop on the audit (`akko_mcp_atlas.lifecycle`).

What ran and with which settings (``server_start``, ``seq`` 0), and how it ended
(``server_stop``): an auditor answers "which configuration served this call" with two lines,
without a secret in either. The real processes and their signals are in ``test_shutdown``.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import platform
import ssl

import certifi
import pytest
from mcp.server.mcpserver import MCPServer

from akko_mcp_atlas import __version__, lifecycle
from akko_mcp_atlas.atlas.settings import AtlasSettings
from akko_mcp_atlas.audit import AuditEvent, LoggingAudit
from akko_mcp_atlas.server import build_server
from tests.atlas_double import FakeAtlas
from tests.tool_doubles import core_config, settings

SECRETS = {
    "user_token": "eyJ.secret-user-token",
    "token_exchange_client_secret": "exchange-secret-9",
}


class _Lines(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[dict] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(json.loads(record.getMessage()))


def _sink(**keywords) -> tuple[LoggingAudit, _Lines]:
    log = logging.getLogger("test.lifecycle")
    log.handlers[:] = []
    log.propagate = False
    log.setLevel(logging.INFO)
    lines = _Lines()
    log.addHandler(lines)
    return LoggingAudit(log, **keywords), lines


# ---- the digest of the configuration


def test_a_secret_is_set_or_unset_in_the_canonical_form_never_its_value():
    form = lifecycle.canonical(core_config(**SECRETS))
    assert {name: form[name] for name in SECRETS} == dict.fromkeys(SECRETS, "set")
    empty = lifecycle.canonical(core_config())
    assert {name: empty[name] for name in SECRETS} == dict.fromkeys(SECRETS, "unset")
    assert not any(value in json.dumps(form, default=str) for value in SECRETS.values())


def test_the_digest_covers_the_atlas_connection_never_its_secret(tmp_path):
    """Another Atlas, another cluster map or another CA: another digest. Another password,
    or another password in the proxy's address: the same."""
    config = core_config()
    base = lifecycle.config_digest(config, settings())
    assert base != lifecycle.config_digest(config)
    ca1, ca2 = tmp_path / "ca1.pem", tmp_path / "ca2.pem"
    pem = open(certifi.where(), encoding="ascii").read()
    ca1.write_text(pem, encoding="ascii")
    ca2.write_text(pem + "\n", encoding="ascii")
    changed = [
        settings(ATLAS_URL="https://atlas-b.example:31443"),
        settings(ATLAS_CLUSTERS='{"hive": "other"}'),
        settings(ATLAS_CA_BUNDLE=str(ca1)),
        settings(ATLAS_TABLE_TYPES="hive_table"),
        settings(ATLAS_PROXY="http://proxy.example:3128"),
    ]
    digests = {lifecycle.config_digest(config, s) for s in changed}
    assert len(digests) == len(changed) and base not in digests
    assert lifecycle.config_digest(config, settings(ATLAS_CA_BUNDLE=str(ca1))) != (
        lifecycle.config_digest(config, settings(ATLAS_CA_BUNDLE=str(ca2)))
    )
    assert lifecycle.config_digest(config, settings(ATLAS_PASSWORD="other")) == base
    proxied = [
        settings(ATLAS_PROXY=f"http://u:{secret}@proxy.example:3128") for secret in ("a", "b")
    ]
    assert len({lifecycle.config_digest(config, s) for s in proxied}) == 1
    form = json.dumps(lifecycle.atlas_canonical(settings(ATLAS_PROXY="http://u:a@p.example:1")))
    assert '"pw"' not in form and "u:a" not in form and '"secret": "set"' in form


def test_the_start_line_digests_the_atlas_connection_it_is_given():
    config = core_config()
    fields = lifecycle.start_fields(config, [], lifecycle.atlas_fields(settings()), settings())
    assert fields["config_sha256"] == lifecycle.config_digest(config, settings())


def test_every_setting_of_the_core_is_in_the_canonical_form_sorted():
    form = lifecycle.canonical(core_config())
    assert list(form) == sorted(item.name for item in dataclasses.fields(core_config()))


def test_the_secret_settings_are_settings_of_the_core():
    names = {item.name for item in dataclasses.fields(core_config())}
    assert lifecycle.SECRET_SETTINGS <= names


def test_changing_a_secret_leaves_the_digest_changing_a_limit_changes_it():
    base = lifecycle.config_digest(core_config(token_exchange_client_secret="one"))
    assert lifecycle.config_digest(core_config(token_exchange_client_secret="two")) == base
    assert lifecycle.config_digest(core_config(token_exchange_client_secret="")) != base
    changed = core_config(token_exchange_client_secret="one", search_max_limit=7)
    assert lifecycle.config_digest(changed) != base
    assert len(base) == 64 and int(base, 16) >= 0


# ---- the commit of the image


def test_the_commit_is_what_the_build_wrote(tmp_path):
    path = tmp_path / "BUILD"
    path.write_text("9EEAACD0123456789abcdef0123456789abcdef0\n")
    assert lifecycle.build_commit(path) == "9eeaacd0123456789abcdef0123456789abcdef0"


@pytest.mark.parametrize(
    "content", ["not a commit", "a" * 65, "abc; rm -rf /", b"\xff\xfe".decode("latin-1")]
)
def test_anything_but_a_commit_is_no_commit(tmp_path, content):
    path = tmp_path / "BUILD"
    path.write_text(content, encoding="latin-1")
    assert lifecycle.build_commit(path) == ""


def test_outside_an_image_there_is_no_commit(tmp_path):
    assert lifecycle.build_commit(tmp_path / "absent") == ""
    assert not lifecycle.BUILD_FILE.exists(), "the repository never holds a BUILD file"


# ---- the start line


def test_the_start_says_what_ran_and_with_which_settings_never_a_secret():
    config = core_config(**SECRETS, extensions="token-policy, atlas-tags")
    atlas = lifecycle.atlas_fields(settings())
    fields = lifecycle.start_fields(config, ["search_entities", "get_entity"], atlas)
    assert fields["version"] == __version__ and fields["python"] == platform.python_version()
    assert fields["mcp_sdk"] and fields["atlas_client"] and fields["build"] == ""
    assert fields["extensions"] == ["token-policy", "atlas-tags"]
    assert fields["tools"] == ["search_entities", "get_entity"]
    assert fields["atlas"] == {
        "addresses": 1,
        "https": True,
        "auth": "basic",
        "tls_verify": "system",
        "trino_catalogs": ["hive"],
        "table_types": list(settings().table_types),
        "max_response_bytes": settings().max_response_bytes,
    }
    assert fields["limits"]["search_max_limit"] == config.search_max_limit
    assert fields["config_sha256"] == lifecycle.config_digest(config)
    assert (fields["identity_mode"], fields["otel"]) == ("service", "off")
    text = json.dumps(fields)
    assert not any(value in text for value in SECRETS.values())
    assert "atlas.example" not in text and '"pw"' not in text and "svc" not in text


def test_the_start_says_how_atlass_certificate_is_checked_never_where():
    """A CA bundle of its own is said ``ca``, never its path; a server without the Atlas
    fields says none."""
    own = AtlasSettings(urls=("http://a:21000",), verify=ssl.create_default_context())
    fields = lifecycle.atlas_fields(own)
    assert (fields["tls_verify"], fields["https"]) == ("ca", False)
    assert lifecycle.start_fields(core_config(), [])["atlas"] == {}


def test_the_start_counts_the_trusted_proxies():
    fields = lifecycle.start_fields(core_config(trusted_proxies="10.0.0.0/8, 192.168.1.1"), [])
    assert fields["trusted_proxies"] == 2
    assert (
        lifecycle.start_fields(core_config(trusted_proxies="nonsense"), [])["trusted_proxies"] == 0
    )


def test_a_package_absent_has_no_version(monkeypatch):
    def absent(name):
        raise lifecycle.PackageNotFoundError(name)

    monkeypatch.setattr(lifecycle, "version", absent)
    fields = lifecycle.start_fields(core_config(), [])
    assert (fields["mcp_sdk"], fields["atlas_client"]) == ("", "")


def test_the_server_says_the_tools_it_exposes():
    seen: list[str] = []
    build_server(
        core_config(exclude_tools="get_entity_audit"),
        settings=settings(),
        transport=FakeAtlas(),
        mcp_factory=lambda name, instructions=None: MCPServer(name, instructions=instructions),
        tools_exposed=seen.extend,
    )
    assert "get_entity_audit" not in seen and "get_entity" in seen
    assert seen == [t for t in core_config().exposed_tools() if t != "get_entity_audit"]


# ---- why a server stopped


@pytest.mark.parametrize(
    ("transport", "exc", "reason"),
    [
        ("stdio", None, "stdin_closed"),
        ("streamable-http", None, "signal"),
        ("sse", KeyboardInterrupt(), "signal"),
        ("stdio", SystemExit(0), "signal"),
        ("streamable-http", OSError("address in use"), "error"),
    ],
)
def test_why_a_server_stopped(transport, exc, reason):
    assert lifecycle.stop_reason(transport, exc) == reason


# ---- the two lines on the audit


def test_the_start_is_line_0_and_the_stop_follows_the_last_line():
    audit, out = _sink(transport="stdio")
    audit.start(lifecycle.start_fields(core_config(), ["get_entity"]))
    audit.record(AuditEvent(request_id="r1", tool="get_entity", subject="a", ok=True))
    audit.record(AuditEvent(request_id="r2", tool="get_entity", subject="a", ok=False))
    audit.stop("stdin_closed")
    start, _, _, stop = out.lines
    assert (start["event"], start["seq"], stop["event"], stop["seq"]) == (
        "server_start",
        0,
        "server_stop",
        3,
    )
    assert (stop["reason"], stop["calls"], stop["last_seq"]) == ("stdin_closed", 2, 2)
    assert stop["uptime_s"] >= 0 and start["instance"] == stop["instance"]


def test_a_refusal_is_a_line_not_a_call():
    audit, out = _sink(transport="streamable-http")
    audit.record(_Refused())
    audit.stop("signal")
    assert (out.lines[-1]["calls"], out.lines[-1]["last_seq"]) == (0, 1)


def test_a_server_stops_once_whichever_path_comes_first():
    audit, out = _sink(transport="streamable-http")
    audit.stop("signal")
    audit.stop("error")
    assert [line["reason"] for line in out.lines] == ["signal"]


class _Refused:
    def as_dict(self):
        return {"ts": "2026-12-09T00:00:00.000Z", "event": "refused", "request_id": "x"}
