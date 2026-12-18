"""Who Atlas sees for a call: the verified caller (exchanged token or doAs), or the
configured account; never the server's account by default for an unverified call."""

import asyncio
import threading

import httpx
import pytest

from akko_mcp_atlas.atlas.client import Credentials
from akko_mcp_atlas.atlas.errors import AtlasUnavailable
from akko_mcp_atlas.atlas.identity import USER_NAME, CallIdentity
from akko_mcp_atlas.atlas.settings import read_settings
from akko_mcp_atlas.audit import bind_call, reset_call
from akko_mcp_atlas.auth import Principal
from akko_mcp_atlas.identity import (
    reset_current_bearer,
    reset_current_principal,
    set_current_bearer,
    set_current_principal,
)
from tests.atlas.fake_spnego import install
from tests.tool_doubles import settings

HTTPS = "https://atlas.example:21443"


class Exchange:
    """A token exchange that records the tokens it exchanged and the thread it ran on."""

    def __init__(self, refuse: bool = False) -> None:
        self.asked: list[str] = []
        self.threads: list[str] = []
        self.refuse = refuse

    def token_for(self, subject_token: str) -> str:
        self.asked.append(subject_token)
        self.threads.append(threading.current_thread().name)
        if self.refuse:
            raise PermissionError("the identity provider refused the exchange")
        return f"atlas-token-for-{subject_token}"


def run_as(identity: CallIdentity, subject=None, bearer=None):
    """``identity.credentials()`` in a call of ``subject`` holding ``bearer``; returns the
    credentials (or the error) and the call's audit record."""

    async def inner():
        call, token = bind_call("get_entity")
        p = set_current_principal(Principal(subject=subject) if subject is not None else None)
        b = set_current_bearer(bearer)
        try:
            try:
                return await identity.credentials(), call
            except Exception as exc:  # noqa: BLE001 - the test looks at the error
                return exc, call
        finally:
            reset_current_bearer(b)
            reset_current_principal(p)
            reset_call(token)

    return asyncio.run(inner())


@pytest.fixture
def impersonation(monkeypatch, tmp_path):
    """Settings of the impersonation mode, with a stand-in for pyspnego."""
    install(monkeypatch)
    keytab = tmp_path / "svc.keytab"
    keytab.write_bytes(b"k")
    return read_settings(
        {
            "ATLAS_URL": HTTPS,
            "ATLAS_IDENTITY_MODE": "impersonation",
            "ATLAS_IMPERSONATION_CHECK_USER": "probe",
            "ATLAS_AUTH": "kerberos",
            "ATLAS_PRINCIPAL": "svc@EXAMPLE.TEST",
            "ATLAS_KEYTAB": str(keytab),
        }
    )


def test_jwt_needs_the_token_exchange():
    """The jwt mode never falls back to another identity when it has no exchange."""
    with pytest.raises(ValueError, match="needs the token exchange"):
        CallIdentity(read_settings({"ATLAS_URL": HTTPS}))


def test_jwt_exchanges_the_callers_token_off_the_event_loop():
    """Atlas gets the exchanged token, never the caller's own; the exchange, which may wait
    on the identity provider, runs on a thread; the audit names the caller."""
    exchange = Exchange()
    identity = CallIdentity(read_settings({"ATLAS_URL": HTTPS}), exchange)  # type: ignore[arg-type]
    assert identity.mode == "jwt"
    credentials, call = run_as(identity, "alice", "caller-jwt")
    assert credentials == Credentials(user="alice", bearer="atlas-token-for-caller-jwt")
    assert exchange.asked == ["caller-jwt"]
    assert exchange.threads and exchange.threads[0] != threading.main_thread().name
    assert call.atlas_user == "alice"
    assert "atlas-token-for" not in repr(credentials)


@pytest.mark.parametrize(("subject", "bearer"), [(None, None), ("alice", None), (None, "jwt")])
def test_jwt_without_a_verified_caller_is_refused(subject, bearer):
    """No verified token and subject: refused, nothing exchanged, nobody audited."""
    exchange = Exchange()
    identity = CallIdentity(read_settings({"ATLAS_URL": HTTPS}), exchange)  # type: ignore[arg-type]
    error, call = run_as(identity, subject, bearer)
    assert isinstance(error, PermissionError) and "no verified token" in str(error)
    assert exchange.asked == [] and call.atlas_user == ""


def test_jwt_refused_exchange_is_refused():
    """The identity provider's refusal is the call's refusal."""
    identity = CallIdentity(read_settings({"ATLAS_URL": HTTPS}), Exchange(refuse=True))  # type: ignore[arg-type]
    error, call = run_as(identity, "alice", "caller-jwt")
    assert isinstance(error, PermissionError) and call.atlas_user == ""


def test_impersonation_names_the_verified_subject_in_doas(impersonation):
    """doAs is the verified subject, never anything else; the audit names it."""
    identity = CallIdentity(impersonation)
    assert identity.mode == "impersonation"
    credentials, call = run_as(identity, "bob@EXAMPLE.TEST", "ignored")
    assert credentials == Credentials(user="bob@EXAMPLE.TEST", do_as="bob@EXAMPLE.TEST")
    assert credentials.bearer == ""
    assert call.atlas_user == "bob@EXAMPLE.TEST"


def test_impersonation_without_a_verified_caller_is_refused(impersonation):
    """No caller: refused rather than served as the server's Kerberos account."""
    for subject in (None, ""):
        error, call = run_as(CallIdentity(impersonation), subject)
        assert isinstance(error, PermissionError) and call.atlas_user == ""


@pytest.mark.parametrize("subject", ["bob&doAs=admin", "bob smith", "x" * 257, "bob/admin"])
def test_impersonation_refuses_a_name_atlas_does_not_take(impersonation, subject):
    """A subject that could alter the query or the proxy-user rule never reaches doAs."""
    error, call = run_as(CallIdentity(impersonation), subject)
    assert isinstance(error, PermissionError) and "MCP_JWT_USER_CLAIM" in str(error)
    assert subject not in str(error) and call.atlas_user == ""
    assert USER_NAME.fullmatch("a.b_c-d@R")


def test_service_reads_as_the_configured_account_whoever_calls():
    """The service mode: the one account, audited as such."""
    identity = CallIdentity(settings())
    assert identity.mode == "service"
    credentials, call = run_as(identity, "alice", "jwt")
    assert credentials == Credentials(user="svc")
    assert call.atlas_user == "svc"
    credentials, call = run_as(identity)
    assert credentials == Credentials(user="svc")


def test_outside_a_call_nothing_is_audited():
    """Credentials outside a tool call are still given; ``note`` does nothing."""
    assert asyncio.run(CallIdentity(settings()).credentials()) == Credentials(user="svc")


class _Unreachable:
    """A token exchange whose identity provider fails with ``exc``."""

    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    def token_for(self, subject_token: str) -> str:
        raise self.exc


@pytest.mark.parametrize(
    "exc, words",
    [
        (httpx.ConnectError("https://idp.internal refused"), "could not be reached"),
        (httpx.ReadTimeout("no answer"), "did not answer"),
    ],
)
def test_an_identity_provider_out_of_reach_is_unavailable(exc, words):
    """A transport failure of the exchange is AtlasUnavailable, without the provider's
    address: the agent may try again later, as for any outage."""
    identity = CallIdentity(read_settings({"ATLAS_URL": HTTPS}), _Unreachable(exc))  # type: ignore[arg-type]
    out, _ = run_as(identity, subject="alice", bearer="caller-jwt")
    assert isinstance(out, AtlasUnavailable) and words in str(out)
    assert "idp.internal" not in str(out)
