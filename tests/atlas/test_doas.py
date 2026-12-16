"""The impersonation check: the server starts only when Atlas serves its doAs as the user it
names, so that no Knox in between turns every caller into the server's account unseen."""

import asyncio

import httpx
import pytest

from akko_mcp_atlas.atlas.client import AtlasClient
from akko_mcp_atlas.atlas.doas import (
    ImpersonationNotHonoured,
    check_impersonation,
    impersonation_problem,
    short_name,
)
from akko_mcp_atlas.atlas.settings import read_settings
from tests.atlas.fake_spnego import install
from tests.atlas.test_spnego import KERBEROS, negotiating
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
        except ImpersonationNotHonoured as exc:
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
        (httpx.Response(503), "did not answer the impersonation check (AtlasUnavailable)"),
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
