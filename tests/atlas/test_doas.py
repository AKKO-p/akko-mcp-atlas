"""The impersonation check: the server starts only when Atlas serves its doAs as the user it
names, so that no Knox in between turns every caller into the server's account unseen. A
silent Atlas does not stop the start: no call acts as its caller until Atlas has answered."""

import asyncio
import dataclasses
import logging

import httpx
import pytest

from akko_mcp_atlas.atlas.client import AtlasClient, Credentials
from akko_mcp_atlas.atlas.doas import (
    REFUSED,
    REFUSED_MESSAGE,
    UNCHECKED,
    UNCHECKED_MESSAGE,
    DoAsGate,
    ImpersonationNotHonoured,
    ImpersonationUnchecked,
    check_impersonation,
    impersonation_problem,
    short_name,
)
from akko_mcp_atlas.atlas.errors import AtlasUnavailable
from akko_mcp_atlas.atlas.settings import read_settings
from akko_mcp_atlas.health import NotReady
from tests.atlas.fake_spnego import install
from tests.atlas.test_spnego import KERBEROS, PREAUTH_FAILED, PRINCIPAL, Krb5Error, negotiating
from tests.atlas_double import FakeAtlas, error
from tests.tool_doubles import settings

SESSION = "/api/atlas/admin/session"


def _check(answer, principal="mcp-atlas/host@REALM"):
    """Run the check of user ``probe`` against an Atlas that answers ``answer``; the request
    sent, and the error raised or None."""
    fake = FakeAtlas({"/admin/session": answer})
    client = AtlasClient(settings(), transport=fake)

    async def run():
        try:
            await check_impersonation(client, "probe", principal)
        except (ImpersonationNotHonoured, ImpersonationUnchecked) as exc:
            return exc
        finally:
            await client.aclose()
        return None

    return fake.requests, asyncio.run(run())


def test_atlas_that_serves_the_doas_as_its_user_passes():
    def honoured(request):
        return httpx.Response(200, json={"userName": request.url.params["doAs"], "groups": []})

    (request,), failed = _check(honoured)
    assert failed is None
    assert request.url.path == SESSION and request.url.params["doAs"] == "probe"


def test_a_realm_or_a_case_in_atlas_s_answer_is_the_same_user():
    _, failed = _check(httpx.Response(200, json={"userName": "PROBE@REALM"}))
    assert failed is None


def test_atlas_that_serves_the_server_s_account_does_not_start_the_server():
    """What a Knox topology does: Atlas sees Knox's request, and never the server's doAs."""
    _, failed = _check(httpx.Response(200, json={"userName": "mcp-atlas", "_csrfToken": "t"}))
    text = str(failed)
    assert "as the server's own account" in text and "point ATLAS_URL at Atlas itself" in text
    assert "mcp-atlas" not in text and "probe" not in text and "_csrf" not in text


def test_atlas_that_serves_another_user_does_not_start_the_server():
    _, failed = _check(httpx.Response(200, json={"userName": "knox"}))
    assert "as another user" in str(failed) and "knox" not in str(failed)
    _, failed = _check(httpx.Response(200, json={"userName": "knox"}), principal="")
    assert "as another user" in str(failed)


@pytest.mark.parametrize(
    ("answer", "says"),
    [
        (httpx.Response(403), "check the proxy-user rule"),
        (error(403, "ATLAS-403-00-001"), "check the proxy-user rule"),
        (
            error(404, "ATLAS-404-00-005"),
            "answered the impersonation check with an error (AtlasNotFound)",
        ),
        (httpx.Response(200, json={"groups": []}), "without a user"),
        (httpx.Response(200, json=["odd"]), "without a user"),
        (httpx.Response(200, json={"userName": " "}), "without a user"),
    ],
)
def test_a_refusal_or_an_answer_without_a_user_does_not_start_the_server(answer, says):
    _, failed = _check(answer)
    assert isinstance(failed, ImpersonationNotHonoured) and says in str(failed)


def test_short_names():
    assert short_name("mcp-atlas/host.example@EXAMPLE.ORG") == "mcp-atlas"
    assert short_name(" Bob@REALM ") == "bob"


def test_the_check_runs_in_the_impersonation_mode_only(monkeypatch, tmp_path):
    """Through a Kerberos negotiation, as the server would at start; nothing in other modes."""
    install(monkeypatch)
    keytab = tmp_path / "k"
    keytab.write_bytes(b"k")
    env = {
        **KERBEROS,
        "ATLAS_KEYTAB": str(keytab),
        "ATLAS_IDENTITY_MODE": "impersonation",
        "ATLAS_IMPERSONATION_CHECK_USER": "probe",
    }

    def session(request):
        return httpx.Response(200, json={"userName": request.url.params.get("doAs", "svc")})

    honoured = negotiating(FakeAtlas({"/admin/session": session}))
    assert impersonation_problem(read_settings(env), httpx.MockTransport(honoured)) == ""
    assert honoured.seen[-1].url.params["doAs"] == "probe"
    assert honoured.auths[-1].startswith("Negotiate ")
    replaced = negotiating(FakeAtlas({"/admin/session": {"userName": "knox"}}))
    assert "as another user" in impersonation_problem(
        read_settings(env), httpx.MockTransport(replaced)
    )
    nothing = httpx.MockTransport(lambda request: pytest.fail("no request in another mode"))
    assert impersonation_problem(settings(), nothing) == ""


def test_a_keytab_the_kdc_refuses_points_at_the_keytab_not_at_the_proxy_rule(monkeypatch, tmp_path):
    """A refused negotiation never reaches Atlas: the server does not start, and its reason
    names the principal's settings, never the proxy-user rule, the principal or the keytab."""
    fake = install(monkeypatch)
    fake.fail = Krb5Error(f"Preauthentication failed for {PRINCIPAL}", PREAUTH_FAILED)
    keytab = tmp_path / "k"
    keytab.write_bytes(b"k")
    env = {
        **KERBEROS,
        "ATLAS_KEYTAB": str(keytab),
        "ATLAS_IDENTITY_MODE": "impersonation",
        "ATLAS_IMPERSONATION_CHECK_USER": "probe",
    }
    never = httpx.MockTransport(lambda request: pytest.fail("nothing reaches Atlas"))
    problem = impersonation_problem(read_settings(env), never)
    assert "the KDC refused the server's own Kerberos account" in problem
    assert "ATLAS_KEYTAB" in problem and "not the proxy-user rule" in problem
    assert PRINCIPAL not in problem and str(keytab) not in problem


def test_a_silent_atlas_leaves_the_check_undecided():
    _, failed = _check(httpx.Response(503))
    assert isinstance(failed, ImpersonationUnchecked)
    assert "did not answer the impersonation check (AtlasUnavailable)" in str(failed)


def _impersonating():
    return dataclasses.replace(
        settings(), identity_mode="impersonation", check_user="probe", principal="svc"
    )


class _Atlas(FakeAtlas):
    """Silent (503) until ``answer`` is set, then answers ``admin/session`` with it."""

    def __init__(self):
        super().__init__({"/admin/session": self._session})
        self.answer = None

    def _session(self, request):
        if self.answer is None:
            return httpx.Response(503)
        return httpx.Response(200, json={"userName": self.answer})


def test_the_gate_asks_a_silent_atlas_again_and_keeps_its_first_answer():
    atlas = _Atlas()
    gate = DoAsGate(_impersonating(), atlas)
    assert not gate.passed()
    with pytest.raises(ImpersonationUnchecked):
        gate.check()
    atlas.answer = "probe"
    assert gate.check() == "" and gate.passed()
    asked = len(atlas.requests)
    assert gate.check() == "" and len(atlas.requests) == asked  # never asked again


def test_the_gate_keeps_a_refusal():
    atlas = _Atlas()
    atlas.answer = "knox"
    gate = DoAsGate(_impersonating(), atlas)
    assert "as another user" in gate.check()
    asked = len(atlas.requests)
    assert "as another user" in gate.check() and len(atlas.requests) == asked
    assert not gate.passed()


def test_the_gate_passes_at_once_out_of_the_impersonation_mode():
    nothing = httpx.MockTransport(lambda request: pytest.fail("nothing is asked"))
    gate = DoAsGate(settings(), nothing)
    assert gate.passed() and gate.check() == ""
    asyncio.run(gate.ensure())
    assert impersonation_problem(_impersonating(), FakeAtlas({"/admin/session": (503, {})}))


def test_a_call_as_its_caller_waits_for_atlas_to_answer_the_check(caplog):
    atlas = _Atlas()
    gate = DoAsGate(_impersonating(), atlas)
    with pytest.raises(AtlasUnavailable, match="not yet served"):
        asyncio.run(gate.ensure())
    assert str(UNCHECKED_MESSAGE).startswith("atlas has not yet served")
    atlas.answer = "probe"
    with caplog.at_level(logging.WARNING):
        asyncio.run(gate.ensure())
    assert gate.passed() and "the server serves" in caplog.text
    asked = len(atlas.requests)
    asyncio.run(gate.ensure())
    assert len(atlas.requests) == asked


def test_a_call_as_its_caller_is_refused_once_atlas_refused_the_check(caplog):
    atlas = _Atlas()
    atlas.answer = "knox"
    gate = DoAsGate(_impersonating(), atlas)
    with caplog.at_level(logging.ERROR):
        for _ in range(2):
            with pytest.raises(AtlasUnavailable) as raised:
                asyncio.run(gate.ensure())
            assert str(raised.value) == REFUSED_MESSAGE
    assert caplog.text.count("does not honour the server's doAs") == 1
    assert len(atlas.requests) == 1


def test_the_readiness_probe_holds_the_server_until_the_check_passes():
    atlas = _Atlas()
    gate = DoAsGate(_impersonating(), atlas)
    pings = []
    probe = gate.ping(pings.append)
    with pytest.raises(NotReady) as raised:
        probe(1.0)
    assert raised.value.code == UNCHECKED
    atlas.answer = "probe"
    probe(1.0)
    asked = len(atlas.requests)
    probe(1.0)
    assert len(atlas.requests) == asked and pings == [1.0, 1.0, 1.0]

    def down(timeout):
        raise NotReady("atlas_unreachable", "down")

    with pytest.raises(NotReady, match="down"):
        DoAsGate(_impersonating(), atlas).ping(down)(1.0)


def test_the_readiness_probe_says_a_refusal():
    atlas = _Atlas()
    atlas.answer = "knox"
    probe = DoAsGate(_impersonating(), atlas).ping(lambda timeout: None)
    for _ in range(2):
        with pytest.raises(NotReady) as raised:
            probe(1.0)
        assert raised.value.code == REFUSED
    assert len(atlas.requests) == 1


def test_the_client_awaits_the_gate_before_a_request_as_a_caller_only():
    fake = FakeAtlas({"/x": {"ok": True}})
    client = AtlasClient(settings(), transport=fake)
    awaited = []

    async def ready():
        awaited.append(True)
        raise AtlasUnavailable("held")

    client.doas_ready = ready

    async def run():
        try:
            assert await client.get("/x", credentials=Credentials(user="svc")) == {"ok": True}
            with pytest.raises(AtlasUnavailable, match="held"):
                await client.get("/x", credentials=Credentials(user="bob", do_as="bob"))
        finally:
            await client.aclose()

    asyncio.run(run())
    assert awaited == [True] and len(fake.requests) == 1
