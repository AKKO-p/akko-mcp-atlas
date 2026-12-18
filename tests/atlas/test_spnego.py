"""Kerberos (SPNEGO) from a keytab, against a stand-in for pyspnego and a fake Atlas.

Ported from the Atlas provider of akko-mcp-trino to `AtlasClient` with ``ATLAS_AUTH=kerberos``.
A call's deadline is the cancellation of its task (``asyncio.wait_for`` here, the call gate
in the server).
"""

import asyncio
import base64
import logging
import sys
import time

import httpx
import pytest

from akko_mcp_atlas.atlas.client import AtlasClient, Credentials
from akko_mcp_atlas.atlas.errors import AtlasRefused, AtlasUnavailable, KerberosRefused
from akko_mcp_atlas.atlas.settings import read_settings
from akko_mcp_atlas.atlas.spnego import (
    KDC_UNREACHABLE,
    NegotiationError,
    SpnegoAuth,
    _codes,
    load_spnego,
)
from tests.atlas.fake_spnego import install
from tests.atlas_double import FakeAtlas

ATLAS = "https://atlas-a:21443"
OTHER = "https://atlas-b:21443"
PATH = "/v2/types/typedefs/headers"
# Set for each test to a file of its own (see ``keytab_file``): it must exist at start.
KEYTAB = "service-keytab/atlas-reader.keytab"
PRINCIPAL = "svc-reader@EXAMPLE.TEST"
KERBEROS = {
    "ATLAS_URL": ATLAS,
    "ATLAS_IDENTITY_MODE": "service",
    "ATLAS_AUTH": "kerberos",
    "ATLAS_PRINCIPAL": PRINCIPAL,
    "ATLAS_KEYTAB": KEYTAB,
}
CHALLENGE = {"www-authenticate": "Negotiate"}


class Krb5Error(Exception):
    """As ``krb5.Krb5Error`` carries it: a message and an MIT Kerberos code."""

    def __init__(self, message: str, err_code: int) -> None:
        super().__init__(message)
        self.err_code = err_code


class SpnegoError(Exception):
    """As ``spnego.exceptions.SpnegoError`` wraps a GSSAPI error, whose minor code is
    unsigned."""

    def __init__(self, base_error: Exception) -> None:
        super().__init__("Getting GSSAPI credential")
        self.base_error = base_error


class GSSError(Exception):
    def __init__(self, min_code: int) -> None:
        super().__init__("Cannot contact any KDC")
        self.min_code = min_code


PREAUTH_FAILED = -1765328360  # KRB5KDC_ERR_PREAUTH_FAILED
PRINCIPAL_UNKNOWN = -1765328378  # KRB5KDC_ERR_C_PRINCIPAL_UNKNOWN
# From krb5.h of MIT Kerberos.
KDC_UNREACH = -1765328228  # KRB5_KDC_UNREACH
REALM_UNKNOWN = -1765328230  # KRB5_REALM_UNKNOWN
REALM_CANT_RESOLVE = -1765328164  # KRB5_REALM_CANT_RESOLVE
SERVICE_UNKNOWN = -1765328229  # KRB5_SERVICE_UNKNOWN: the KDC answered


class Counted(httpx.AsyncByteStream):
    """A body that counts the bytes it sent and whether it was closed."""

    def __init__(self, payload: bytes) -> None:
        self.payload = payload
        self.sent = 0
        self.closed = False

    async def __aiter__(self):
        self.sent += len(self.payload)
        yield self.payload

    async def aclose(self) -> None:
        self.closed = True


@pytest.fixture(autouse=True)
def keytab_file(tmp_path, monkeypatch):
    """A keytab of the test's own: the settings check at start that it can be read."""
    path = tmp_path / "service-keytab" / "atlas-reader.keytab"
    path.parent.mkdir()
    path.write_bytes(b"\x05\x02 not a real keytab")
    monkeypatch.setattr(sys.modules[__name__], "KEYTAB", str(path))
    monkeypatch.setitem(KERBEROS, "ATLAS_KEYTAB", str(path))
    return path


def streamed(response: httpx.Response) -> httpx.Response:
    """``response`` as the network gives it: its body not read yet."""
    try:
        content = response.content
    except httpx.ResponseNotRead:  # already streamed, as `FakeAtlas` answers
        return response
    return httpx.Response(
        response.status_code, headers=response.headers, stream=httpx.ByteStream(content)
    )


def transport(handler) -> httpx.MockTransport:
    if asyncio.iscoroutinefunction(handler):

        async def wrapped(request):
            return streamed(await handler(request))

        return httpx.MockTransport(wrapped)
    return httpx.MockTransport(lambda request: streamed(handler(request)))


def build(handler, **env: str) -> AtlasClient:
    return AtlasClient(read_settings({**KERBEROS, **env}), transport=transport(handler))


def calls(client: AtlasClient, count: int = 1, deadline: float = 5.0, credentials=None) -> list:
    """``count`` calls in turn, each cut at ``deadline`` seconds; the client closed after."""

    async def run():
        results = []
        try:
            for _ in range(count):
                results.append(await _one(client, deadline, credentials))
        finally:
            await client.aclose()
        return results

    return asyncio.run(run())


async def _one(client: AtlasClient, deadline: float, credentials=None) -> object:
    try:
        return await asyncio.wait_for(
            client.get(PATH, credentials=credentials or Credentials()), deadline
        )
    except Exception as exc:  # noqa: BLE001 - the test looks at the error
        return exc


def negotiating(atlas: FakeAtlas, *, session: bool = False):
    """An Atlas that asks for Negotiate, accepts a token, and with ``session`` opens one."""
    seen: list[httpx.Request] = []
    auths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        authorization = request.headers.get("authorization", "")
        auths.append(authorization)
        has_session = "ATLASSESSIONID=s1" in request.headers.get("cookie", "")
        if not authorization.startswith("Negotiate ") and not has_session:
            return httpx.Response(401, headers=CHALLENGE)
        response = atlas.handle_request(request)
        if session and not has_session:
            response.headers["set-cookie"] = "ATLASSESSIONID=s1; Path=/; HttpOnly"
        return response

    handler.seen = seen  # type: ignore[attr-defined]
    handler.auths = auths  # type: ignore[attr-defined]
    return handler


def token(number: int) -> str:
    return "Negotiate " + base64.b64encode(f"token-{number}".encode()).decode()


# ---------------------------------------------------------------- start


def test_kerberos_without_pyspnego_refuses_to_start(monkeypatch):
    """Without the extra, Kerberos never starts, and the message names no secret."""
    monkeypatch.setitem(sys.modules, "spnego", None)  # the kerberos extra is not installed
    with pytest.raises(ValueError, match=r"needs the Kerberos bindings") as raised:
        read_settings(KERBEROS)
    assert KEYTAB not in str(raised.value) and PRINCIPAL not in str(raised.value)
    # Without a principal or a keytab, it refuses to start too, extra or not.
    install(monkeypatch)
    for name in ("ATLAS_PRINCIPAL", "ATLAS_KEYTAB"):
        with pytest.raises(ValueError, match=name):
            read_settings({k: v for k, v in KERBEROS.items() if k != name})


def test_kerberos_without_bindings_names_the_extra(monkeypatch):
    """The message says which extra to install."""
    monkeypatch.setitem(sys.modules, "spnego", None)
    with pytest.raises(ValueError) as raised:
        read_settings(KERBEROS)
    assert str(raised.value) == (
        "ATLAS_AUTH=kerberos needs the Kerberos bindings: install akko-mcp-atlas[kerberos]"
    )


@pytest.mark.parametrize("binding", ["gssapi", "krb5"])
def test_kerberos_without_its_bindings_refuses_to_start(monkeypatch, binding):
    """pyspnego installed alone imports, but cannot speak Kerberos without its bindings."""
    install(monkeypatch)
    monkeypatch.setitem(sys.modules, binding, None)
    with pytest.raises(ValueError, match=r"needs the Kerberos bindings"):
        read_settings(KERBEROS)


def test_load_spnego_returns_the_module(monkeypatch):
    """With the bindings, the module itself is returned."""
    install(monkeypatch)
    assert load_spnego() is sys.modules["spnego"]


def test_the_keytab_must_be_readable_at_start(monkeypatch, tmp_path):
    """A missing keytab or a directory refuses the start, without naming the path."""
    install(monkeypatch)
    missing = str(tmp_path / "service-keytab" / "gone.keytab")
    for path in (missing, str(tmp_path)):  # a missing file, a directory
        with pytest.raises(ValueError, match="ATLAS_KEYTAB: the file cannot be read") as raised:
            read_settings({**KERBEROS, "ATLAS_KEYTAB": path})
        assert path not in str(raised.value) and "service-keytab" not in str(raised.value)


@pytest.mark.parametrize("spn", ["HTTP", "@atlas", "HTTP@"])
def test_the_service_name_is_checked_at_start(monkeypatch, spn):
    """A service name that is not <service>@<host> refuses the start; without Kerberos it
    is refused too, never silently ignored."""
    install(monkeypatch)
    with pytest.raises(ValueError, match="ATLAS_SPN must read"):
        read_settings({**KERBEROS, "ATLAS_SPN": spn})
    basic = {
        "ATLAS_URL": ATLAS,
        "ATLAS_IDENTITY_MODE": "service",
        "ATLAS_USER": "r",
        "ATLAS_PASSWORD": "p",
        "ATLAS_SPN": spn,
    }
    with pytest.raises(ValueError, match="need ATLAS_AUTH=kerberos"):
        read_settings(basic)


def test_the_keytab_path_is_never_printed(monkeypatch, caplog):
    """Neither the settings, the auth nor the logs name the keytab or the principal."""
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.WARNING, logger="httpx")
    install(monkeypatch)
    client = build(negotiating(FakeAtlas()))
    calls(client)
    auth = SpnegoAuth(PRINCIPAL, KEYTAB, "")
    printed = "\n".join(client.settings.describe()) + repr(client.settings) + repr(auth)
    auth.close()
    assert repr(auth) == "SpnegoAuth()"
    assert KEYTAB not in printed and "keytab" not in repr(client.settings).lower()
    assert KEYTAB not in caplog.text and PRINCIPAL not in caplog.text
    with pytest.raises(ValueError) as raised:
        read_settings({**KERBEROS, "ATLAS_SPN": "HTTP"})
    assert KEYTAB not in str(raised.value)


# ---------------------------------------------------------------- negotiation


def test_a_negotiate_challenge_is_answered_from_the_keytab(monkeypatch):
    """The request carries a token of a new context from the keytab from its first send (no
    401 round trip), for HTTP@<host of the request>, or the service ATLAS_SPN names."""
    fake = install(monkeypatch)
    handler = negotiating(FakeAtlas())

    (found,) = calls(build(handler))

    assert isinstance(found, list)
    assert handler.auths == [token(1)]
    (context,) = fake.contexts
    assert context == {
        "username": ("keytab", PRINCIPAL, KEYTAB),
        "hostname": "atlas-a",
        "service": "HTTP",
        "protocol": "negotiate",
    }

    # ATLAS_SPN names the service, for an address that is not the host's canonical name.
    fake = install(monkeypatch)
    calls(build(negotiating(FakeAtlas()), ATLAS_SPN="HTTP@atlas.example.test"))
    assert {(c["service"], c["hostname"]) for c in fake.contexts} == {
        ("HTTP", "atlas.example.test")
    }


def test_impersonation_sends_doas_with_the_challenge_and_its_answer(monkeypatch):
    """The caller's doAs goes with the request that carries the server's token."""
    install(monkeypatch)
    handler = negotiating(FakeAtlas())
    client = build(
        handler, ATLAS_IDENTITY_MODE="impersonation", ATLAS_IMPERSONATION_CHECK_USER="probe"
    )
    (found,) = calls(client, credentials=Credentials(user="bob", do_as="bob"))
    assert isinstance(found, list)
    assert [r.url.params.get_list("doAs") for r in handler.seen] == [["bob"]]
    assert handler.auths == [token(1)]


def test_each_negotiation_builds_a_new_context(monkeypatch):
    """Without a session, each request negotiates again, each time from the keytab: an
    expired ticket is renewed, never kept in a context of the client's own."""
    fake = install(monkeypatch)
    calls(build(negotiating(FakeAtlas())), count=2)
    assert len(fake.contexts) == 2


def test_a_session_cookie_is_never_kept(monkeypatch):
    """An Atlas session names one user: the client never sends it back, so every request
    Atlas challenges is negotiated anew."""
    fake = install(monkeypatch)
    handler = negotiating(FakeAtlas(), session=True)
    first, second = calls(build(handler), count=2)
    assert isinstance(first, list) and first == second
    assert len(fake.contexts) == 2
    assert all("cookie" not in r.headers for r in handler.seen)


def test_a_passive_redirect_negotiates_again_with_the_active_server(monkeypatch):
    """A redirect to another address is a new request: negotiated for its own host, as the
    first one was for its own."""
    fake = install(monkeypatch)
    active = negotiating(FakeAtlas())

    def passive_then_active(request: httpx.Request) -> httpx.Response:
        if request.url.host == "atlas-a":
            target = request.url.copy_with(host="atlas-b")
            return httpx.Response(303, headers={"location": str(target)})
        return active(request)

    (found,) = calls(build(passive_then_active, ATLAS_URL=f"{ATLAS},{OTHER}"))
    assert isinstance(found, list)
    assert [c["hostname"] for c in fake.contexts] == ["atlas-a", "atlas-b"]


def test_a_rejected_token_or_another_challenge_is_refused(monkeypatch):
    """A token Atlas rejects is not followed by another; a challenge that is not Negotiate
    is not answered."""
    fake = install(monkeypatch)
    seen = []

    def rejects(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(401, headers=CHALLENGE)

    (error,) = calls(build(rejects))
    assert isinstance(error, AtlasRefused)
    assert len(seen) == 1 and len(fake.contexts) == 1  # one token sent, never another

    def basic_only(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, headers={"www-authenticate": 'Basic realm="atlas"'})

    fake = install(monkeypatch)
    (error,) = calls(build(basic_only))
    assert isinstance(error, AtlasRefused) and len(fake.contexts) == 1  # never another


def challenge_counting(seen: list[str]):
    def challenge(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        return httpx.Response(401, headers=CHALLENGE)

    return challenge


@pytest.mark.parametrize(
    "failure",
    [
        Krb5Error(f"Preauthentication failed for {PRINCIPAL}", PREAUTH_FAILED),
        Krb5Error(f"Client {PRINCIPAL} not found in Kerberos database", PRINCIPAL_UNKNOWN),
        OSError(f"No such file or directory: {KEYTAB}"),  # the keytab cannot be used
        Krb5Error("Server not found in Kerberos database", SERVICE_UNKNOWN),
    ],
)
def test_a_negotiation_the_kdc_refuses_is_a_refused_account(monkeypatch, caplog, failure):
    """A refused negotiation is a refusal, at once, on no other address (the same
    credentials would fail there, and a loop of attempts would lock the account); nothing
    is logged and nothing names the principal or the keytab."""
    caplog.set_level(logging.INFO)
    caplog.set_level(logging.WARNING, logger="httpx")
    fake = install(monkeypatch)
    fake.fail = failure
    seen: list[str] = []

    (error,) = calls(build(challenge_counting(seen), ATLAS_URL=f"{ATLAS},{OTHER}"))

    assert isinstance(error, KerberosRefused) and isinstance(error, AtlasRefused)
    assert seen == []  # the token is made before the request: nothing was sent
    assert not caplog.records
    text = repr(error) + repr(error.__cause__) + repr(error.__context__)
    assert KEYTAB not in text and PRINCIPAL not in text


@pytest.mark.parametrize(
    "failure",
    [
        Krb5Error("Cannot contact any KDC for realm", KDC_UNREACH),
        Krb5Error("Cannot find KDC for realm", REALM_UNKNOWN),
        Krb5Error("Cannot resolve network address for KDC in realm", REALM_CANT_RESOLVE),
        SpnegoError(GSSError(KDC_UNREACH & 0xFFFFFFFF)),
        SpnegoError(GSSError(REALM_UNKNOWN & 0xFFFFFFFF)),
    ],
)
def test_a_kdc_that_cannot_be_reached_is_an_outage(monkeypatch, caplog, failure):
    """Only a KDC that cannot be found or reached is an outage; no other address is tried."""
    caplog.set_level(logging.INFO)
    caplog.set_level(logging.WARNING, logger="httpx")
    fake = install(monkeypatch)
    fake.fail = failure
    seen: list[str] = []

    (error,) = calls(build(challenge_counting(seen), ATLAS_URL=f"{ATLAS},{OTHER}"))

    assert isinstance(error, AtlasUnavailable)
    assert seen == []  # the token is made before the request: nothing was sent
    assert [r.getMessage() for r in caplog.records] == ["atlas unreachable"]


def test_the_codes_of_an_error_are_bounded_and_loop_free():
    """The causes are walked once each, no deeper than a few, so a cyclic or endless chain
    never hangs the client; a code past the bound is not read."""
    loop = Krb5Error("loop", PREAUTH_FAILED)
    loop.__cause__ = loop
    assert _codes(loop) == {PREAUTH_FAILED & 0xFFFFFFFF}
    deepest: BaseException = Krb5Error("deep", KDC_UNREACH)
    for _ in range(12):
        wrapper = RuntimeError("wrap")
        wrapper.__cause__ = deepest
        deepest = wrapper
    assert not _codes(deepest) & KDC_UNREACHABLE
    assert _codes(ValueError("no code")) == set()
    assert NegotiationError(True).unreachable and str(NegotiationError(False)) == (
        "the kerberos negotiation failed"
    )


def test_the_service_name_is_the_same_for_every_address(monkeypatch):
    """Set, ATLAS_SPN names one host for every address; unset, each address names its own."""
    fake = install(monkeypatch)
    active = negotiating(FakeAtlas())

    def first_down(request: httpx.Request) -> httpx.Response:
        if request.url.host == "atlas-a":
            raise httpx.ConnectError("down", request=request)
        return active(request)

    env = {"ATLAS_URL": f"{ATLAS},{OTHER}"}
    calls(build(first_down, ATLAS_SPN="HTTP@atlas.example.test", **env))
    calls(build(first_down, **env))
    # Each address tried is negotiated for: the one down too, before it was found down.
    assert [c["hostname"] for c in fake.contexts] == [
        "atlas.example.test",
        "atlas.example.test",
        "atlas-a",
        "atlas-b",
    ]


def test_a_challenge_body_is_never_read(monkeypatch):
    """A challenge to the token sent is a refusal, closed unread, however large or oddly
    coded its body."""
    install(monkeypatch)
    bodies: list[Counted] = []
    # Four times the cap in plain bytes, and a stacked coding no client should decode.
    payloads = {"identity": b" " * (4 * 1_048_576), "gzip, gzip": b"\x1f\x8b not gzip"}

    for coding, payload in payloads.items():

        def handler(request: httpx.Request, coding=coding, payload=payload) -> httpx.Response:
            bodies.append(Counted(payload))
            headers = {**CHALLENGE, "content-encoding": coding}
            return httpx.Response(401, headers=headers, stream=bodies[-1])

        (found,) = calls(build(handler, ATLAS_MAX_RESPONSE_BYTES="1048576"))
        assert isinstance(found, AtlasRefused), coding
    assert len(bodies) == 2
    assert all(body.sent == 0 and body.closed for body in bodies), [b.sent for b in bodies]


def test_an_address_hung_after_a_fast_negotiation_is_left(monkeypatch, caplog):
    """An address that did not answer the authenticated request in time is named once and
    left for the next calls; the request is not sent again (Atlas may still run it)."""
    caplog.set_level(logging.WARNING, logger="httpx")
    install(monkeypatch)  # a fast KDC
    handler = negotiating(FakeAtlas())

    def hung(request: httpx.Request) -> httpx.Response:
        authorization = request.headers.get("authorization", "")
        if authorization.startswith("Negotiate ") and request.url.host == "atlas-a":
            raise httpx.ReadTimeout("hung", request=request)
        return handler(request)

    client = build(hung, ATLAS_URL=f"{ATLAS},{OTHER}")
    first, second = calls(client, count=2)
    assert isinstance(first, AtlasUnavailable) and isinstance(second, list)
    assert "atlas address 1 of 2 in ATLAS_URL did not answer in time" in caplog.text
    # The hung request is not recorded; the next call goes to b.
    assert [r.url.host for r in handler.seen] == ["atlas-b"]


# ---------------------------------------------------------------- a slow or hung KDC


async def _beside(client: AtlasClient, deadline_seconds: float, count: int = 1):
    """``count`` calls at once on the loop, and a task beside them that ticks every 20 ms;
    returns the calls' results, how long they took and the longest gap between two ticks."""
    gaps: list[float] = []
    done = asyncio.Event()

    async def tick() -> None:
        last = time.monotonic()
        while not done.is_set():
            await asyncio.sleep(0.02)
            now = time.monotonic()
            gaps.append(now - last)
            last = now

    ticker = asyncio.create_task(tick())
    start = time.monotonic()
    try:
        results = await asyncio.gather(*(_one(client, deadline_seconds) for _ in range(count)))
        elapsed = time.monotonic() - start
    finally:
        done.set()
        await ticker
        await client.aclose()
    return results, elapsed, max(gaps)


def slow_kdc(monkeypatch, seconds: float, late: Exception | None = None):
    fake = install(monkeypatch)
    fake.step_seconds = seconds
    fake.late = late
    return fake


def test_a_slow_kdc_holds_neither_the_loop_nor_the_call_past_its_deadline(monkeypatch, caplog):
    """The negotiation runs on a thread of the client's own: the deadline cuts it, and the
    loop serves the other tasks meanwhile."""
    caplog.set_level(logging.INFO)
    caplog.set_level(logging.WARNING, logger="httpx")
    fake = slow_kdc(monkeypatch, 3.0)
    client = build(negotiating(FakeAtlas()))
    try:
        (error,), elapsed, gap = asyncio.run(_beside(client, 1.0))
    finally:
        fake.release.set()
    assert elapsed < 1.0 + 0.5, f"the call took {elapsed:.2f} s"
    assert gap < 0.5, f"the loop stalled {gap:.2f} s"
    assert isinstance(error, TimeoutError)
    assert len(fake.contexts) == 1
    assert fake.threads and all(name.startswith("atlas-kerberos") for name in fake.threads)


def test_a_kdc_found_unreachable_after_the_deadline_leaves_nothing_behind(monkeypatch, caplog):
    """A negotiation that fails after its call was cut is dropped with the call: no log,
    no exception left unretrieved."""
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.WARNING, logger="httpx")
    unreachable = Krb5Error("Cannot contact any KDC for realm", KDC_UNREACH)
    fake = slow_kdc(monkeypatch, 0.6, late=unreachable)
    client = build(negotiating(FakeAtlas()))

    async def run():
        results = await _beside(client, 0.2)
        await asyncio.sleep(0.8)  # the negotiation ends, and fails, after the call
        return results

    (error,), elapsed, _ = asyncio.run(run())
    assert elapsed < 0.2 + 0.5, f"the call took {elapsed:.2f} s"
    assert isinstance(error, TimeoutError)
    assert "atlas unreachable" not in caplog.text
    assert "exception was never retrieved" not in caplog.text
    assert PRINCIPAL not in caplog.text and KEYTAB not in caplog.text
    assert not client._kerberos._stale  # type: ignore[union-attr]
    # Within the deadline, the same failure is an outage, as before.
    fake = slow_kdc(monkeypatch, 0.05, late=unreachable)
    (error,) = calls(build(negotiating(FakeAtlas())))
    assert isinstance(error, AtlasUnavailable) and len(fake.contexts) == 1


def test_negotiations_at_once_are_bounded_by_the_concurrent_requests(monkeypatch):
    """With one request at a time, one negotiation runs; the others wait and are dropped at
    their deadline, never stacking up on the KDC."""
    fake = slow_kdc(monkeypatch, 3.0)
    client = build(negotiating(FakeAtlas()), ATLAS_MAX_CONCURRENT_REQUESTS="1")
    try:
        results, elapsed, gap = asyncio.run(_beside(client, 0.5, count=3))
    finally:
        fake.release.set()
    assert elapsed < 0.5 + 0.5, f"the calls took {elapsed:.2f} s"
    assert gap < 0.5, f"the loop stalled {gap:.2f} s"
    assert all(isinstance(r, (TimeoutError, AtlasUnavailable)) for r in results), results
    assert len(fake.contexts) == 1


def _until(condition, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > end:
            return False
        time.sleep(0.01)
    return True


def test_a_full_pool_of_stale_negotiations_is_unreachable_at_once(monkeypatch, caplog):
    """When every thread holds a negotiation whose call is gone (a hung KDC), the next call
    does not wait: unavailable at once; once the KDC answers, the threads are free again."""
    caplog.set_level(logging.WARNING, logger="httpx")
    fake = slow_kdc(monkeypatch, 10.0)  # a hung KDC: no step answers until released
    client = build(negotiating(FakeAtlas()), ATLAS_MAX_CONCURRENT_REQUESTS="2")

    async def run():
        try:
            cut = [await _one(client, 0.3) for _ in range(2)]
            start = time.monotonic()
            at_once = await _one(client, 2.0)
            elapsed = time.monotonic() - start
            contexts = len(fake.contexts)
            # The KDC answers again: the threads it held are free, and no longer counted.
            fake.release.set()
            freed = await asyncio.to_thread(
                _until,
                lambda: not client._kerberos._stale,  # type: ignore[union-attr]
                3.0,
            )
            fake.step_seconds = 0.0
            after = await _one(client, 3.0)
            return cut, at_once, elapsed, contexts, freed, after
        finally:
            fake.release.set()
            await client.aclose()

    cut, at_once, elapsed, contexts, freed, after = asyncio.run(run())
    assert all(isinstance(r, TimeoutError) for r in cut)
    assert isinstance(at_once, AtlasUnavailable)
    assert elapsed < 0.2, f"the call took {elapsed:.2f} s"
    assert contexts == 2
    assert freed, "the threads stay counted"
    assert isinstance(after, list) and len(fake.contexts) == 3
    assert PRINCIPAL not in caplog.text and KEYTAB not in caplog.text


def test_a_slow_but_live_kdc_is_not_an_outage(monkeypatch):
    """One thread held by a cut negotiation, one free: the next call waits for the KDC and
    reads Atlas."""
    fake = slow_kdc(monkeypatch, 10.0)
    fake.delays[2] = 0.3  # the first negotiation hangs; the second answers, slowly
    client = build(negotiating(FakeAtlas()), ATLAS_MAX_CONCURRENT_REQUESTS="2")

    async def run():
        try:
            first = await _one(client, 0.2)
            start = time.monotonic()
            second = await _one(client, 3.0)
            return first, second, time.monotonic() - start
        finally:
            fake.release.set()
            await client.aclose()

    first, second, elapsed = asyncio.run(run())
    assert isinstance(first, TimeoutError)
    # The KDC's 0.3 s, less a tick of a coarse monotonic clock (16 ms on Windows).
    assert isinstance(second, list) and elapsed >= 0.3 - 0.02
    assert len(fake.contexts) == 2


def test_a_pool_full_of_live_negotiations_queues_the_next_one(monkeypatch):
    """A slow KDC that answers: the third call waits its turn and reads Atlas."""
    fake = slow_kdc(monkeypatch, 0.3)
    client = build(negotiating(FakeAtlas()), ATLAS_MAX_CONCURRENT_REQUESTS="2")
    try:
        results, _, _ = asyncio.run(_beside(client, 3.0, count=3))
    finally:
        fake.release.set()
    assert all(isinstance(r, list) for r in results), results
    assert len(fake.contexts) == 3


def test_a_negotiation_not_started_when_its_call_is_cut_never_starts(monkeypatch):
    """A negotiation that waits for a thread when its call is cut is dropped, not run."""
    fake = slow_kdc(monkeypatch, 10.0)
    auth = SpnegoAuth(PRINCIPAL, KEYTAB, "", workers=1)
    request = httpx.Request("GET", f"{ATLAS}/api/atlas/x")

    async def run():
        running = asyncio.create_task(auth.answer(request))
        await asyncio.sleep(0.05)  # it holds the only thread
        queued = asyncio.create_task(auth.answer(request))
        await asyncio.sleep(0.05)
        queued.cancel()
        running.cancel()
        for task in (queued, running):
            with pytest.raises(asyncio.CancelledError):
                await task
        return set(auth._stale)

    try:
        stale = asyncio.run(run())
    finally:
        fake.release.set()
        auth.close()
    assert len(stale) == 1  # the one under way only
    assert len(fake.contexts) == 1


def test_close_drops_the_negotiations_and_their_threads(monkeypatch):
    """Closing the client at the end of the process ends the Kerberos pool."""
    install(monkeypatch)
    client = build(negotiating(FakeAtlas()))
    client.close()
    with pytest.raises(RuntimeError):
        client._kerberos._pool.submit(print)  # type: ignore[union-attr]
    asyncio.run(client.aclose())


# ---------------------------------------------------------------- plain httpx clients


def test_a_synchronous_client_negotiates_too(monkeypatch):
    """As an httpx.Auth, only a Negotiate challenge is answered; a service name without a
    host falls back to the request's host."""
    fake = install(monkeypatch)
    auths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        auths.append(request.headers.get("authorization", ""))
        if not auths[-1] and request.url.path != "/open":
            return httpx.Response(401, headers={"www-authenticate": "Negotiate abc"})
        return httpx.Response(200, json={})

    auth = SpnegoAuth(PRINCIPAL, KEYTAB, "HTTP")
    try:
        with httpx.Client(transport=httpx.MockTransport(handler), auth=auth) as client:
            assert client.get(f"{ATLAS}/api/atlas/admin/version").status_code == 200
            assert client.get(f"{ATLAS}/open").status_code == 200  # no challenge, no token
    finally:
        auth.close()
    assert auths == ["", token(1), ""]
    assert [(c["service"], c["hostname"]) for c in fake.contexts] == [("HTTP", "atlas-a")]


def test_an_asynchronous_httpx_client_negotiates_too(monkeypatch):
    """The asynchronous flow negotiates on the pool, inside ``aside()``."""
    install(monkeypatch)
    auths: list[str] = []
    asides: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        auths.append(request.headers.get("authorization", ""))
        if not auths[-1] and request.url.path != "/open":
            return httpx.Response(401, headers=CHALLENGE)
        return httpx.Response(200, json={})

    class Aside:
        def __enter__(self):
            asides.append("in")

        def __exit__(self, *exc):
            asides.append("out")

    auth = SpnegoAuth(PRINCIPAL, KEYTAB, "", aside=Aside)

    async def run() -> list[int]:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport, auth=auth) as client:
            first = await client.get(f"{ATLAS}/api/atlas/admin/version")
            second = await client.get(f"{ATLAS}/open")  # no challenge, no token
            return [first.status_code, second.status_code]

    try:
        assert asyncio.run(run()) == [200, 200]
    finally:
        auth.close()
    assert auths == ["", token(1), ""]
    assert asides == ["in", "out"]
